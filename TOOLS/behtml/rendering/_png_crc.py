"""Recover only a missing classic-ZIP checksum on a referenced, independently verified PNG."""
from __future__ import annotations

from binascii import crc32
from io import BytesIO
import re
import stat
import struct
import tempfile
import warnings
from zipfile import BadZipFile, ZipFile, ZIP_STORED
import zlib

from ._common import MIB, require

_NAME = re.compile(r"word/media/image(?:0|[1-9][0-9]{0,5})\.png")
_PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_REL = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "http://purl.oclc.org/ooxml/officeDocument/relationships")
_DRAW = ("{http://schemas.openxmlformats.org/drawingml/2006/main}blip",
         "{http://purl.oclc.org/ooxml/drawingml/main}blip")
_WORD = ("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document",
         "{http://purl.oclc.org/ooxml/wordprocessingml/main}document")
_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_PNG = b"\x89PNG\r\n\x1a\n"
_EOCD = struct.Struct("<4s4H2IH")
_CENTRAL = struct.Struct("<4s6H3I5H2I")
_LOCAL = struct.Struct("<4s5H3I2H")


def _check(ok):
    require(ok, "bad_word")


def _read(stream, length):
    data = stream.read(length)
    _check(len(data) == length)
    return data


def _eligible(entry):
    return (entry.CRC == 0 and entry.flag_bits == 0x0808 and entry.compress_type == ZIP_STORED
            and 0 < entry.file_size == entry.compress_size <= 32 * MIB
            and _NAME.fullmatch(entry.filename) is not None)


def _failed_images(package):
    # A real CRC of zero can be valid. Never touch a member accepted by ZipFile.
    result = set()
    for entry in package.infolist():
        if _eligible(entry):
            try:
                package.read(entry)
            except BadZipFile:
                result.add(entry.filename)
    return result


def _linked(package, names, parse):
    """Limit recovery to actual main-story DrawingML/VML images in a Word document."""
    types = parse(package.read("[Content_Types].xml"))
    _check(types.tag == _CT + "Types")
    defaults, overrides = {}, {}
    for el in types:
        _check(el.tag in {_CT + "Default", _CT + "Override"})
        if el.tag == _CT + "Default":
            target, key = defaults, el.get("Extension", "").lower()
        else:
            target, key = overrides, el.get("PartName", "").lstrip("/")
        _check(key and key not in target)
        target[key] = el.get("ContentType")
    _check(overrides.get("word/document.xml") == _MAIN)
    _check(all(overrides.get(n, defaults.get("png")) == "image/png" for n in names))

    root = parse(package.read("_rels/.rels"))
    _check(root.tag == _PACKAGE + "Relationships")
    mains = [el for el in root if el.tag == _PACKAGE + "Relationship" and
             el.get("Type") in {ns + "/officeDocument" for ns in _REL}]
    _check(len(mains) == 1 and mains[0].get("TargetMode", "Internal") == "Internal"
           and mains[0].get("Target") in ("word/document.xml", "/word/document.xml"))
    document = parse(package.read("word/document.xml"))
    _check(document.tag in _WORD)
    ns_word = document.tag.removesuffix("document")
    bodies = document.findall(ns_word + "body")
    _check(len(bodies) == 1)
    body = bodies[0]
    rels = parse(package.read("word/_rels/document.xml.rels"))
    _check(rels.tag == _PACKAGE + "Relationships")
    links = {}
    for el in rels:
        rid, target = el.get("Id"), el.get("Target", "")
        _check(el.tag == _PACKAGE + "Relationship" and rid and rid not in links)
        links[rid] = None
        if el.get("Type") in {ns + "/image" for ns in _REL} and el.get("TargetMode", "Internal") == "Internal":
            links[rid] = target[1:] if target.startswith("/") else "word/" + target
    referenced = set()
    for el in body.iter():
        if el.tag in _DRAW:
            attr = "embed"
        elif el.tag == "{urn:schemas-microsoft-com:vml}imagedata":
            attr = "id"
        else:
            continue
        ancestors = {parent.tag for parent in el.iterancestors()}
        if (ns_word + "r" in ancestors and ns_word + "p" in ancestors and
                any(ns_word + tag in ancestors for tag in ("drawing", "pict", "object"))):
            referenced.update(links.get(el.get("{" + ns + "}" + attr)) for ns in _REL)
    _check(names <= referenced)


def _extra(data):
    # No alternate paths, encrypted members, ZIP64 sizes, or uninterpreted fields.
    i = 0
    seen = set()
    while i < len(data):
        _check(len(data) - i >= 4)
        tag, size = struct.unpack_from("<HH", data, i)
        _check(tag in (0xA220, 0x5455, 0x000A) and tag not in seen)
        seen.add(tag)
        i += 4 + size
    _check(i == len(data))


def _layout(stream, package):
    """Check offsets structurally, independently of ZipFile's member lookup."""
    entries = package.infolist()
    end = stream.seek(0, 2)
    _check(_EOCD.size <= end <= 256 * MIB)
    stream.seek(end - _EOCD.size)
    sig, disk, cd_disk, count, total, size, start, comment = _EOCD.unpack(_read(stream, _EOCD.size))
    _check(sig == b"PK\x05\x06" and disk == cd_disk == comment == 0 and
           count == total == len(entries) and start == package.start_dir and
           start + size == end - _EOCD.size)
    stream.seek(start)
    rows = []
    for entry in entries:
        pointer = stream.tell()
        raw = _read(stream, _CENTRAL.size)
        (sig, _, needed, flags, method, _, _, checksum, packed, length, n, ex, note,
         volume, _, mode, offset) = _CENTRAL.unpack(raw)
        _check(sig == b"PK\x01\x02" and volume == 0 and 0 < needed <= 20
               and flags == entry.flag_bits and not flags & ~0x080E
               and method == entry.compress_type and checksum == entry.CRC
               and packed == entry.compress_size and length == entry.file_size
               and offset == entry.header_offset and stat.S_IFMT(mode >> 16) in
               (0, stat.S_IFREG, stat.S_IFDIR))
        _check(method != ZIP_STORED or (packed == length and not flags & 6))
        if _eligible(entry):
            _check(stat.S_IFMT(mode >> 16) in (0, stat.S_IFREG) and not mode & 0x410)
        name = _read(stream, n)
        _check(name == entry.filename.encode("utf-8" if flags & 0x800 else "cp437"))
        _extra(_read(stream, ex))
        _check(note == 0)
        rows.append((offset, pointer, raw, name, entry))
    _check(stream.tell() == start + size)
    rows.sort(key=lambda row: row[0])
    _check(rows and rows[0][0] == 0)
    for index, (offset, pointer, central, name, entry) in enumerate(rows):
        boundary = rows[index + 1][0] if index + 1 < len(rows) else start
        _check(offset + _LOCAL.size <= boundary)
        stream.seek(offset)
        raw = _read(stream, _LOCAL.size)
        sig, _, flags, _, _, _, check, packed, length, n, ex = _LOCAL.unpack(raw)
        _check(sig == b"PK\x03\x04" and raw[4:14] == central[6:16] and _read(stream, n) == name)
        _extra(_read(stream, ex))
        data = stream.tell()
        stop = data + entry.compress_size
        _check(stop <= boundary)
        sizes = (entry.compress_size, entry.file_size)
        descriptor = None
        recorded = entry.CRC
        if flags & 8:
            _check(check in (0, entry.CRC) and (packed, length) in ((0, 0), sizes))
            # Use exact member boundaries, never search image data for a ZIP signature.
            gap = boundary - stop
            _check(gap in (12, 16))
            stream.seek(stop)
            if gap == 16:
                _check(_read(stream, 4) == b"PK\x07\x08")
            descriptor = stream.tell()
            recorded, a, b = struct.unpack("<III", _read(stream, 12))
            _check((a, b) == sizes and stream.tell() == boundary)
        else:
            _check(stop == boundary and check == entry.CRC and (packed, length) == sizes)
        yield entry, data, pointer + 16, descriptor, recorded


def _png(data):
    """Narrow static PNG subset. Check structure, each CRC, the entire zlib stream and pixels."""
    _check(data.startswith(_PNG))
    i, count = len(_PNG), 0
    seen = set()
    compressed = bytearray()
    palette = None
    while i < len(data):
        _check(len(data) - i >= 12 and count < 8192)
        size, kind = struct.unpack_from(">I4s", data, i)
        stop = i + 8 + size
        _check(stop + 4 <= len(data) and
               crc32(memoryview(data)[i + 4:stop]) == struct.unpack_from(">I", data, stop)[0])
        chunk = memoryview(data)[i + 8:stop]
        i, count = stop + 4, count + 1
        _check(kind not in seen or kind == b"IDAT")
        if count == 1:
            _check(kind == b"IHDR" and size == 13)
            width, height, depth, color, method, filt, interlace = struct.unpack(">IIBBBBB", chunk)
            _check(0 < width <= 16384 and 0 < height <= 16384 and width * height <= 16_000_000)
            _check(color in (0, 2, 3, 4, 6) and depth in ((1, 2, 4, 8) if color in (0, 3) else (8,))
                   and method == filt == interlace == 0)
        elif kind == b"IDAT":
            _check(color != 3 or palette is not None)
            compressed.extend(chunk)
        elif kind == b"IEND":
            _check(size == 0 and i == len(data) and compressed)
        else:
            _check(b"IDAT" not in seen)
            if kind == b"PLTE":
                _check(color in (2, 3, 6) and b"tRNS" not in seen and
                       0 < size <= 768 and size % 3 == 0)
                palette = size // 3
                _check(color != 3 or palette <= 2 ** depth)
            elif kind == b"tRNS":
                if color == 3:
                    _check(palette is not None and 0 < size <= palette)
                else:
                    _check((color, size) in ((0, 2), (2, 6)) and all(
                        value < 2 ** depth for value in struct.unpack(">" + "H" * (size // 2), chunk)))
            elif kind == b"pHYs":
                _check(size == 9 and chunk[-1] in (0, 1))
            elif kind == b"gAMA":
                _check(palette is None and size == 4 and int.from_bytes(chunk, "big") > 0)
            elif kind == b"cHRM":
                _check(palette is None and size == 32)
            elif kind == b"sRGB":
                _check(palette is None and size == 1 and chunk[0] <= 3)
            else:
                # No unknown chunks, scripts, free text, embedded profiles, EXIF or animation.
                _check(False)
        seen.add(kind)
    _check(b"IEND" in seen)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    row = 1 + (width * channels * depth + 7) // 8
    expected = row * height
    stream = zlib.decompressobj()
    unpacked = stream.decompress(compressed, expected + 1)
    _check(stream.eof and not stream.unused_data and not stream.unconsumed_tail
           and len(unpacked) == expected and max(unpacked[::row]) <= 4)
    del compressed, unpacked

    from PIL import Image, ImageFile
    _check(not ImageFile.LOAD_TRUNCATED_IMAGES)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            _check(image.format == "PNG" and image.size == (width, height) and image.n_frames == 1)
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.load()
            _check(image.size == (width, height))
            if color == 3:
                _check(image.mode == "P" and image.getextrema()[1] < palette)


def verified_package(package, stack, work, parse):
    """Open a checked temporary derivative or return the original unchanged."""
    failed = _failed_images(package)
    if not failed:
        return package, 0
    _linked(package, failed, parse)
    patches, verified = {}, set()
    with open(package.filename, "rb") as stream:
        for entry, pos, central, descriptor, recorded in _layout(stream, package):
            if entry.filename not in failed:
                _check(recorded == entry.CRC)
                continue
            _check(_eligible(entry) and descriptor is not None)
            stream.seek(pos)
            data = _read(stream, entry.file_size)
            expected = crc32(data)
            _check(expected != 0 and recorded in (0, expected))
            _png(data)
            verified.add(entry.filename)
            patches[central] = expected
            if recorded == 0:
                patches[descriptor] = expected
        _check(verified == failed)
        # Only CRC words change. Every other byte, including the PNG stream, is copied verbatim.
        fixed = stack.enter_context(tempfile.TemporaryFile(mode="w+b", dir=work))
        stream.seek(0)
        for pos, checksum in sorted(patches.items()):
            _check(pos >= stream.tell())
            while stream.tell() < pos:
                fixed.write(_read(stream, min(MIB, pos - stream.tell())))
            _check(_read(stream, 4) == bytes(4))
            fixed.write(struct.pack("<I", checksum))
        while block := stream.read(MIB):
            fixed.write(block)
    fixed.seek(0)
    checked = stack.enter_context(ZipFile(fixed))
    _check(checked.namelist() == package.namelist() and checked.testzip() is None)
    return checked, len(failed)
