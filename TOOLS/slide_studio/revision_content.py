"""Lossless, content-addressed storage for large component sources in the local library.

Only versions.body uses these references. Documents at the editor, MCP and
export boundaries always contain the original HTML string. Rows written by
older releases stay readable without rewriting the library at startup.
"""
import base64
import binascii
import hashlib
import json
import re
import zlib

from deck import MAX_HTML_CHARS, check

THRESHOLD = 64 * 1024
_MAX_BYTES = 4 * MAX_HTML_CHARS
_TAG = "keye.local.component.v1"
# Only match the compact object form produced by store.dump. A literal
# mention of the tag inside an older HTML string is not a local reference.
REFERENCE_PREFIX = '"html":{"' + _TAG + '":'
_BROKEN = "互动组件的本地历史资源缺失或损坏，请从其他可用版本恢复。"
# Keep the data URI header and its surroundings byte-exact. Split only long
# contiguous encoded runs. Other encodings are retained as ordinary source.
_MEDIA = re.compile(rb"data:(?:audio|video|image)/[^\"'<>\s,]{1,128};base64,([A-Za-z0-9+/]{16384,}={0,2})", re.I)
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS component_parts(
        id TEXT PRIMARY KEY, size INTEGER NOT NULL, codec TEXT NOT NULL, content BLOB NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS component_links(
        deck TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY(deck,part)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS component_owners ON component_links(part)",
    """CREATE TRIGGER IF NOT EXISTS release_component_parts AFTER DELETE ON component_links BEGIN
        DELETE FROM component_parts WHERE id=OLD.part
        AND NOT EXISTS(SELECT 1 FROM component_links WHERE part=OLD.part);
        END""",
    # All revisions, including redo and old collaboration bases, live until
    # deck deletion. Trimming a visible checkpoint must not discard bytes.
    """CREATE TRIGGER IF NOT EXISTS release_component_links AFTER DELETE ON decks BEGIN
        DELETE FROM component_links WHERE deck=OLD.id;
        END""",
)


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _encode(raw, media):
    if media:
        try:
            binary = base64.b64decode(raw, validate=True)
            if base64.b64encode(binary) == raw:
                return "base64", binary
        except binascii.Error:
            pass
    if len(raw) >= 256:
        packed = zlib.compress(raw, 1)
        if len(packed) < len(raw):
            return "deflate", packed
    return "raw", raw


def _save_part(db, key, raw, media):
    part = _hash(raw)
    found = db.execute("SELECT 1 FROM component_parts WHERE id=?", (part,)).fetchone()
    if found is None:
        codec, data = _encode(raw, media)
        db.execute("INSERT INTO component_parts VALUES (?,?,?,?)", (part, len(raw), codec, data))
    added = db.execute("INSERT OR IGNORE INTO component_links VALUES (?,?)", (key, part)).rowcount
    if found and added:
        # An independent import can supply a verified original even if a
        # shared blob on disk has been damaged. Repair only the exact digest
        # in the same transaction. Ordinary reads never substitute bytes.
        try:
            _read_part(db, key, part, len(raw))
        except (ValueError, zlib.error):
            codec, data = _encode(raw, media)
            db.execute("UPDATE component_parts SET size=?,codec=?,content=? WHERE id=?",
                       (len(raw), codec, data, part))
            _read_part(db, key, part, len(raw))
    return part


def _parts(raw):
    start = 0
    for hit in _MEDIA.finditer(raw):
        yield raw[start:hit.start(1)], False
        yield hit.group(1), True
        start = hit.end(1)
    if start < len(raw):
        yield raw[start:], False


def _large_objects(doc):
    for pid, page in doc.get("slides", {}).items():
        for oid, obj in page.get("elements", {}).items():
            if obj.get("type") == "component":
                source = obj.get("html")
                check(isinstance(source, str), "互动组件需要 HTML 源码")
                if len(source) >= THRESHOLD:
                    yield pid, oid, source


def snapshot(db, key, doc):
    """Return a shallow copy only on changed branches; caller holds a write transaction."""
    result = doc
    copied = set()
    for pid, oid, source in _large_objects(doc):
        if result is doc:
            # Never use executescript here: it commits the enclosing edit.
            check(db.in_transaction, "写入组件历史需要文稿事务")
            for statement in _SCHEMA:
                db.execute(statement)
            result = dict(doc, slides=doc["slides"].copy())
        if pid not in copied:
            page = doc["slides"][pid]
            result["slides"][pid] = dict(page, elements=page["elements"].copy())
            copied.add(pid)
        check(len(source) <= MAX_HTML_CHARS, "互动组件源码超过长度上限")
        raw = source.encode("utf-8")
        parts = [_save_part(db, key, data, media) for data, media in _parts(raw)]
        obj = doc["slides"][pid]["elements"][oid]
        reference = {_TAG: _hash(raw), "bytes": len(raw), "parts": parts}
        result["slides"][pid]["elements"][oid] = dict(obj, html=reference)
    return result


def _read_part(db, key, part, remaining):
    check(isinstance(part, str) and len(part) == 64, _BROKEN)
    row = db.execute("""SELECT p.size,p.codec,p.content FROM component_parts p
        JOIN component_links l ON l.part=p.id WHERE l.deck=? AND p.id=? AND p.size BETWEEN 1 AND ?
        AND length(p.content)<=p.size""", (key, part, remaining)).fetchone()
    check(row is not None, _BROKEN)
    size, codec, data = row
    check(type(size) is int and isinstance(data, bytes), _BROKEN)
    if codec == "base64":
        check((len(data)+2)//3*4 == size, _BROKEN)
        raw = base64.b64encode(data)
    elif codec == "deflate":
        stream = zlib.decompressobj()
        raw = stream.decompress(data, size+1)
        check(stream.eof and not stream.unused_data and not stream.unconsumed_tail, _BROKEN)
    else:
        check(codec == "raw", _BROKEN)
        raw = data
    check(len(raw) == size and _hash(raw) == part, _BROKEN)
    return raw


def source_digest(obj):
    """Read the stored content id without loading large local parts."""
    source = obj["html"]
    return _hash(source.encode("utf8")) if isinstance(source, str) else source[_TAG]


def hydrate(db, key, doc):
    """Only hydrate private DB rows, never client-supplied JSON or imported files."""
    for page in doc.get("slides", {}).values():
        for obj in page.get("elements", {}).values():
            ref = obj.get("html")
            if obj.get("type") != "component" or isinstance(ref, str):
                continue
            check(isinstance(ref, dict) and set(ref) == {_TAG,"bytes","parts"}, _BROKEN)
            size, parts = ref["bytes"], ref["parts"]
            check(type(size) is int and THRESHOLD <= size <= _MAX_BYTES and
                  isinstance(parts, list) and 1 <= len(parts) <= 1 + 2*(size//16384), _BROKEN)
            raw = bytearray()
            try:
                for part in parts:
                    raw.extend(_read_part(db, key, part, size-len(raw)))
                check(len(raw)==size and _hash(raw)==ref[_TAG], _BROKEN)
                obj["html"] = raw.decode("utf8")
                check(len(obj["html"])<=MAX_HTML_CHARS, _BROKEN)
            except (zlib.error, UnicodeError) as exc:
                raise ValueError(_BROKEN) from exc
    return doc


def equivalent(db, key, first, second):
    """Only mixed old/new representations require materializing large data."""
    if first == second:
        return True
    if (REFERENCE_PREFIX in first) == (REFERENCE_PREFIX in second):
        return False
    return hydrate(db,key,json.loads(first)) == hydrate(db,key,json.loads(second))


def edit_receipt(command, packed):
    # Undo labels only need the first two edit paths. Keep the hash of the
    # complete canonical request for idempotency, not a second copy of its media.
    if command["op"] != "edit" or len(packed) < THRESHOLD:
        return packed
    edits=command.get("edits")
    if not isinstance(edits,list) or not all(isinstance(e,dict) for e in edits[:2]):
        return packed
    paths=[{k:e[k] for k in ("path","remove") if k in e} for e in edits[:2]]
    return json.dumps({"op":"edit","edits":paths,"requestSHA256":_hash(packed.encode("utf8"))},
                      ensure_ascii=False, separators=(",",":"))
