"""Stable sample interleaving for MP4s produced by our Windows helper only.

Media Foundation may group the exact same encoded samples into different chunks.
Handle only its simple, unfragmented H.264/AAC layout. Original slide media,
sample bytes, timestamps, sample descriptions and key frame tables are untouched.
"""
from __future__ import annotations

import hashlib
import io
import struct
from dataclasses import dataclass


class _Unsupported(Exception):
    pass


def _require(ok):
    if not ok:
        raise _Unsupported


def _int(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def _boxes(data, start, end, permitted):
    # Helpers use 32-bit boxes, no movie fragments, indexes, offsets in
    # auxiliary streams or encryption. Leave other output formats as-is.
    items = {}
    while start < end:
        _require(start + 8 <= end)
        n, kind = struct.unpack_from(">I4s", data, start)
        _require(kind in permitted and 8 <= n <= end - start)
        _require(kind not in items or (kind == b"trak" and len(items[kind]) < 2))
        items.setdefault(kind, []).append(start)
        start += n
    return items


def _inside(data, box, names):
    return _boxes(data, box + 8, box + _int(data, box), names)


def _rows(data, box, size):
    count = _int(data, box + 12)
    _require(0 < count <= 400000 and _int(data, box) == 16 + size * count)
    return struct.iter_unpack(">" + "I" * (size // 4), memoryview(data)[box+16:box+16+size*count])


def _table(kind, rows):
    return struct.pack(">I4sII", 16 + sum(map(len, rows)), kind, 0, len(rows)) + b"".join(rows)


@dataclass
class _Track:
    parents: tuple
    mapping: int
    offsets: int
    blocks: list
    digest: bytes


def _track(data, root, check):
    mdia = _inside(data, root, (b"tkhd", b"mdia"))[b"mdia"][0]
    parts = _inside(data, mdia, (b"mdhd", b"hdlr", b"minf"))
    head, info = parts[b"mdhd"][0], parts[b"minf"][0]
    _require(data[head+8] == 0 and _int(data, head) >= 32)
    scale = _int(data, head + 20)
    _require(scale > 0)
    table = _inside(data, info, (b"vmhd", b"smhd", b"dinf", b"stbl"))[b"stbl"][0]
    children = _inside(data, table, (b"stsd", b"stts", b"ctts", b"stsc", b"stsz", b"stco", b"stss"))
    boxes = {key: val[0] for key, val in children.items()}
    desc = boxes[b"stsd"]
    _require(_int(data, desc+12) == 1 and data[desc+20:desc+24] in (b"avc1", b"mp4a"))
    sizes = boxes[b"stsz"]
    constant, count = struct.unpack_from(">II", data, sizes+12)
    _require(0 < count <= 400000 and _int(data, sizes) == 20 + (0 if constant else 4 * count))
    chunks = boxes[b"stco"]
    mapping = boxes[b"stsc"]
    groups = _rows(data, mapping, 12)
    first, per, description = next(groups)
    _require(first == 1 and description == 1)
    following = next(groups, None)
    clock = _rows(data, boxes[b"stts"], 8)
    left = t = sample = 0
    slot = -1
    blocks = []
    view = memoryview(data)
    fingerprint = hashlib.sha256()
    previous = 0
    for number, (at,) in enumerate(_rows(data, chunks, 4), 1):
        if following is not None and number == following[0]:
            _, per, description = following
            _require(description == 1)
            following = next(groups, None)
        _require(0 < per <= count - sample and at >= previous)
        start = at
        for _ in range(per):
            if sample % 4096 == 0:
                check()
            if left == 0:
                left, delta = next(clock)
                _require(left > 0)
            size = constant or _int(data, sizes+20+4*sample)
            _require(0 < size <= len(data) - at)
            # Half-second decode-time windows. A sample remains whole, even
            # if it spans the boundary. Presentation timing stays in stts/ctts.
            when = t * 2 // scale
            if when != slot:
                slot = when
                blocks.append([slot, 0, []])
                _require(len(blocks) <= 40000)
            block = blocks[-1]
            ranges = block[2]
            if ranges and ranges[-1][1] == at:
                ranges[-1][1] += size
            else:
                ranges.append([at, at+size])
            at += size
            block[1] += 1
            t += delta
            left -= 1
            sample += 1
        fingerprint.update(view[start:at])
        previous = at
    _require(following is None and sample == count and left == 0 and next(clock, None) is None)
    return _Track((root, mdia, info, table), mapping, chunks, blocks, fingerprint.digest())


def _description(data, check):
    top = _boxes(data, 0, len(data), (b"ftyp", b"uuid", b"mdat", b"moov"))
    moov = top[b"moov"][0]
    mdat = top[b"mdat"][0]
    _require(mdat + _int(data, mdat) == moov and moov + _int(data, moov) == len(data))
    traks = _inside(data, moov, (b"mvhd", b"trak", b"udta"))[b"trak"]
    _require(len(traks) == 2)
    tracks = [_track(data, tr, check) for tr in traks]
    ranges = sorted(pair for tr in tracks for _, _, parts in tr.blocks for pair in parts)
    first = ranges[0][0]
    _require(first in (mdat+8, mdat+16))
    prev = first
    for start, end in ranges:
        _require(start == prev)
        prev = end
    _require(prev == moov)
    return moov, first, tracks


def _rewrite(data, moov, first, tracks):
    out = io.BytesIO()
    view = memoryview(data)
    out.write(view[:first])
    offsets = [[], []]
    for _, index, parts in sorted((t, i, spans) for i, tr in enumerate(tracks) for t, _, spans in tr.blocks):
        offsets[index].append(struct.pack(">I", out.tell()))
        for a, b in parts:
            out.write(view[a:b])
    _require(out.tell() == moov)
    updates = {}
    total = 0
    for i, tr in enumerate(tracks):
        mapping = []
        last = 0
        for n, (_, samples, _) in enumerate(tr.blocks, 1):
            if samples != last:
                mapping.append(struct.pack(">III", n, samples, 1))
                last = samples
        diff = 0
        for pos, new in ((tr.mapping, _table(b"stsc", mapping)), (tr.offsets, _table(b"stco", offsets[i]))):
            size = _int(data, pos)
            updates[pos] = (size, new)
            diff += len(new) - size
        for pos in tr.parents:
            updates[pos] = (4, struct.pack(">I", _int(data, pos)+diff))
        total += diff
    updates[moov] = (4, struct.pack(">I", _int(data, moov)+total))
    cursor = moov
    for pos, (n, value) in sorted(updates.items()):
        out.write(view[cursor:pos])
        out.write(value)
        cursor = pos+n
    out.write(view[cursor:])
    return out.getvalue()


def stable_playback_copy(data, check):
    """Keep an unsupported mux unchanged. Never publish an unverified re-mux."""
    check()
    try:
        moov, begin, tracks = _description(data, check)
        output = _rewrite(data, moov, begin, tracks)
        if len(output) > 256*1024**2:
            return data
        other, new_begin, reread = _description(output, check)
        if ((other, new_begin) != (moov, begin) or
                [t.digest for t in tracks] != [t.digest for t in reread]):
            return data
        return output
    except (_Unsupported, KeyError, IndexError, struct.error, StopIteration):
        return data
