"""Keye's native HTMLPPT storage profile. No extraction, player or executable loader.

The JSON model and every asset ID are identical to the offline HTML profile.
Only the container changes. Files are streamed through the existing publication
and import transactions. Never infer a missing member from the host library.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import re
import stat
import struct
import zipfile
import zlib

import component_resources as libraries
from deck import asset_ids, check, validate
from store import ASSET_MIMES, dump

MAGIC = b"PK\x03\x04"
FORMAT = "keye-htmlppt/1"
MANIFEST, DOCUMENT = "manifest.json", "deck.json"
BLOCK = 512 * 1024
MAX_ASSET = 256 * 1024**2  # Same limit as Store.asset.
MAX_DECK = 256 * 1024**2
MAX_MANIFEST = 4 * 1024**2
MAX_ASSETS = 32768
MAX_TOTAL = (1 << 31) - 1  # ZIP32, including headers.
SHA = re.compile("[a-f0-9]{64}")


class _Writer:
    """Non-seekable by design: ZIP writes descriptors, so the hash covers final bytes."""
    def __init__(self, output, poll):
        self.output, self.poll = output, poll
        self.sha = hashlib.sha256()
        self.size = 0

    def write(self, data):
        if self.poll:
            self.poll()
        self.size += len(data)
        check(self.size <= MAX_TOTAL, "HTMLPPT 超过 2 GiB，请拆分文稿")
        if self.output is not None:
            check(self.output.write(data) == len(data), "HTMLPPT 写入不完整")
        self.sha.update(data)
        return len(data)

    def flush(self):
        pass


def _entry(name, compress):
    # Fixed DOS date, attributes and order give reproducible copies and receipts.
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    return info


def _manifest(deck, digest, assets, ident):
    check(len(assets) <= MAX_ASSETS, "HTMLPPT 素材数量超出限制")
    check(assets.keys() == asset_ids(deck), "HTMLPPT 素材清单与文稿不符")
    refs = libraries.references(deck)
    for aid, mime in assets.items():
        check(SHA.fullmatch(aid) and mime in ASSET_MIMES and
              (aid not in refs or mime == libraries.MIME), "HTMLPPT 素材类型或标识无效")
    result = {"format": FORMAT, "deckSha256": digest, "assets": assets}
    if ident is not None:
        check(isinstance(ident, str) and re.fullmatch("[a-f0-9]{32}", ident), "文稿副本标识无效")
        result["copyId"] = ident
    return result


def _compress_font(source):
    """Avoid a second DEFLATE pass on WOFF or already-compressed EOT (TTEMBED_TTCOMPRESSED)."""
    head = source.read(36)
    source.seek(0)
    if head[:4] in (b"wOFF", b"wOF2"):
        return False
    return not (head[34:36] == b"LP" and head[12] & 4)


def stream_htmlppt(output, db, deck, ident=None, *, files=None, poll=None):
    """Write from a captured library revision or the native reader's temporary materials.

    Passing output=None computes the browser save receipt without allocating a second copy.
    """
    validate(deck)
    data = dump(deck).encode("utf8")
    check(len(data) <= MAX_DECK, "HTMLPPT 文稿内容过大，请拆分文稿")
    sources, assets = {}, {}
    for aid in sorted(asset_ids(deck)):
        if files is None:
            row = db.execute("SELECT rowid,mime FROM assets WHERE id=?", (aid,)).fetchone()
            check(row, "缺少素材 " + aid)
            sources[aid], assets[aid] = row
        else:
            check(aid in files, "缺少转换素材 " + aid)
            assets[aid], sources[aid] = files[aid]
    manifest = _manifest(deck, hashlib.sha256(data).hexdigest(), assets, ident)
    header = dump(manifest).encode("utf8")
    check(len(header) <= MAX_MANIFEST, "HTMLPPT 清单过大")
    fonts = {f["asset"] for f in deck.get("pptFonts", [])}
    writer = _Writer(output, poll)
    total = len(data) + len(header)
    with zipfile.ZipFile(writer, "w", allowZip64=False) as archive:
        archive.writestr(_entry(MANIFEST, False), header)
        with archive.open(_entry(DOCUMENT, True), "w") as out:
            for offset in range(0, len(data), BLOCK):
                out.write(data[offset:offset + BLOCK])
        for aid, location in sources.items():
            digest, size = hashlib.sha256(), 0
            # Store media verbatim. Only font blobs already owned by the deck
            # can use lossless DEFLATE; no font conversion or glyph removal.
            with (location.open("rb") if files is not None else
                  db.blobopen("assets", "content", location, readonly=True)) as source:
                compress = aid in fonts and assets[aid] == libraries.MIME and _compress_font(source)
                with archive.open(_entry("assets/" + aid, compress), "w") as out:
                    while part := source.read(BLOCK):
                        size += len(part)
                        total += len(part)
                        check(size <= MAX_ASSET and total <= MAX_TOTAL, "HTMLPPT 素材过大，请拆分文稿")
                        digest.update(part)
                        out.write(part)
            check(size and digest.hexdigest() == aid, "素材内容校验失败")
    return writer.sha.hexdigest()


def read_document(store, stream, name, images=None, *, reopen=False, working_file=None, poll=None):
    """Detect native ZIP bytes before decoding legacy HTML, even for old .htmlppt files."""
    from portable import install_document, read_html, source_fingerprint
    prefix = stream.read(4)
    stream.seek(0)
    if prefix != MAGIC:
        html = stream.read().decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        return read_html(store, html, name, images, reopen=reopen, working_file=working_file)
    check(Path(name).suffix.lower() == ".htmlppt", "二进制文稿请使用 .htmlppt 后缀，在可页中导出 HTML")
    fingerprint = None
    if reopen:
        digest = working_file[1] if working_file else hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        fingerprint = source_fingerprint(name, [digest])
        if not working_file:
            existing = store.source_deck(fingerprint)
            if existing:
                return existing

    def load(db):
        return read_htmlppt(stream, db=db, poll=poll)["deck"]

    return install_document(store, load, working_file, fingerprint)


def _directory(stream):
    # Bound the central directory *before* ZipFile builds objects from untrusted data.
    size = stream.seek(0, 2)
    check(22 <= size <= MAX_TOTAL, "HTMLPPT 文件长度无效")
    stream.seek(0)
    check(stream.read(4) == MAGIC, "缺少 HTMLPPT 文件头")
    stream.seek(-22, 2)
    end, disk, start, count, entries, length, offset, comment = struct.unpack("<4s4H2IH", stream.read(22))
    check(end == b"PK\x05\x06" and disk == start == comment == 0 and
          2 <= count == entries <= MAX_ASSETS + 2 and
          46 * count <= length <= 128 * count and offset + length == size - 22,
          "HTMLPPT 目录无效或文件不完整")
    # This profile never emits a ZIP64 locator, extra fields or a second archive.
    if size >= 42:
        stream.seek(-42, 2)
        check(stream.read(4) != b"PK\x06\x07", "不支持 ZIP64 文稿")
    return count


def _members(archive, count):
    members = archive.infolist()
    names = {item.filename for item in members}
    check(len(members) == len(names) == count and {MANIFEST, DOCUMENT} <= names,
          "HTMLPPT 缺少必需条目或存在重复条目")
    total = 0
    for info in members:
        name = info.filename
        check(name == info.orig_filename and (name in (MANIFEST, DOCUMENT) or
              re.fullmatch("assets/[a-f0-9]{64}", name)), "HTMLPPT 条目名称无效")
        check(not info.extra and not info.comment and info.flag_bits & ~0x808 == 0 and
              stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG) and
              info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
              "HTMLPPT 包含不支持的条目")
        limit = {MANIFEST: MAX_MANIFEST, DOCUMENT: MAX_DECK}.get(name, MAX_ASSET)
        total += info.file_size
        check(0 < info.file_size <= limit and total <= MAX_TOTAL and info.compress_size > 0 and
              (info.compress_type != zipfile.ZIP_STORED or info.file_size == info.compress_size),
              "HTMLPPT 条目大小无效")
    return names


def _unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "HTMLPPT 中存在重复的 JSON 属性")
    return obj


def _finite(value):
    result = float(value)
    check(math.isfinite(result), "HTMLPPT 数值无效")
    return result


def _json(data):
    result = json.loads(data.decode("utf8"), object_pairs_hook=_unique,
                        parse_float=_finite, parse_constant=_finite)
    check(isinstance(result, dict), "HTMLPPT 文稿或清单无效")
    return result


@contextmanager
def _destination(db, aid, mime, size):
    if db is None:
        with BytesIO() as buf:
            yield buf, False
        return
    row = db.execute("SELECT rowid,mime,length(content) FROM assets WHERE id=?", (aid,)).fetchone()
    if row:
        # Do not silently replace a broken or incompatible asset in an existing document.
        check(row[1] == mime and row[2] == size, "库内同名素材不匹配")
        with db.blobopen("assets", "content", row[0], readonly=True) as existing:
            yield existing, True
    else:
        cursor = db.execute("INSERT INTO assets VALUES(?,?,zeroblob(?))", (aid, mime, size))
        with db.blobopen("assets", "content", cursor.lastrowid) as target:
            yield target, False


def read_htmlppt(stream, *, db=None, poll=None):
    """Read a complete package. An optional db must belong to the caller's write transaction.

    Without a database return the legacy pack shape for bounded readers such as
    the bundled guide. Normal import streams directly to SQLite without Base64.
    """
    if db is not None:
        check(db.in_transaction, "导入 HTMLPPT 需要事务")
    try:
        count = _directory(stream)
        with zipfile.ZipFile(stream) as archive:
            names = _members(archive, count)
            manifest = _json(archive.read(MANIFEST))
            check(manifest.get("format") == FORMAT, "不支持此 HTMLPPT 版本，请更新可页")
            assets = manifest.get("assets")
            check(isinstance(assets, dict) and names == {MANIFEST, DOCUMENT, *("assets/" + a for a in assets)},
                  "HTMLPPT 素材不完整或含多余条目")
            raw = archive.read(DOCUMENT)
            digest = hashlib.sha256(raw).hexdigest()
            check(digest == manifest.get("deckSha256"), "HTMLPPT 文稿校验失败")
            deck = _json(raw)
            validate(deck)
            check(manifest == _manifest(deck, digest, assets, manifest.get("copyId")), "HTMLPPT 清单无效")
            pack = {"deck": deck}
            if db is None:
                pack["assets"] = {}
            for aid, mime in assets.items():
                info = archive.getinfo("assets/" + aid)
                sha, size = hashlib.sha256(), 0
                with archive.open(info) as source, _destination(db, aid, mime, info.file_size) as (out, existing):
                    while chunk := source.read(BLOCK):
                        if poll:
                            poll()
                        size += len(chunk)
                        sha.update(chunk)
                        if existing:
                            check(out.read(len(chunk)) == chunk, "库内素材校验失败")
                        else:
                            out.write(chunk)
                    check(size == info.file_size and sha.hexdigest() == aid, "HTMLPPT 素材校验失败")
                    if db is None:
                        pack["assets"][aid] = "data:" + mime + ";base64," + base64.b64encode(out.getvalue()).decode("ascii")
            return pack
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, struct.error, EOFError,
            UnicodeError, OverflowError, RecursionError, KeyError, TypeError, IndexError,
            AttributeError, NotImplementedError, json.JSONDecodeError) as exc:
        raise ValueError("HTMLPPT 文件不完整或内容无效") from exc
