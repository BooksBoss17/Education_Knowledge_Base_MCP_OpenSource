"""Import-only HTMLPPT byte writer. Preserve the canonical offline_pack byte stream."""
from __future__ import annotations
import base64
import hashlib
import json
from deck import asset_ids, check
from ppt_fonts import font_parts, included_families
from portable import offline_json, offline_parts
from store import ASSET_MIMES
import component_resources as libraries

BLOCK = 3 * 128 * 1024


def encoded(stream, put, expected=None):
    # Each nonterminal block must contain a multiple of three bytes.
    digest = hashlib.sha256() if expected else None
    rest = b""
    while raw := stream.read(BLOCK):
        if digest is not None:
            digest.update(raw)
        if rest:
            raw = rest + raw
        stop = len(raw) - len(raw) % 3
        rest = raw[stop:]
        if stop:
            put(base64.b64encode(raw[:stop]))
    if rest:
        put(base64.b64encode(rest))
    if digest is not None:
        check(digest.hexdigest() == expected, "素材内容校验失败")


def stream_fonts(deck, put):
    for i, family in enumerate(included_families(deck)):
        if i:
            put(b"\n")
        before, file, after = font_parts(family, True)
        put(before.encode("utf8") + b"data:font/ttf;base64,")
        with file.open("rb") as fp:
            encoded(fp, put)
        put(after.encode("utf8"))


def stream_assets(db, deck, put, files=None):
    refs = libraries.references(deck)
    for i, aid in enumerate(sorted(asset_ids(deck))):
        if i:
            put(b",")
        if files is None:
            row = db.execute("SELECT rowid,mime FROM assets WHERE id=?", (aid,)).fetchone()
            check(row, "缺少素材 " + aid)
            mime = row[1]
        else:
            check(aid in files, "缺少转换素材 " + aid)
            mime, path = files[aid]
        check(mime in ASSET_MIMES and (aid not in refs or mime == libraries.MIME), "素材类型无效")
        header = offline_json(aid) + ":" + offline_json("data:" + mime + ";base64,")[:-1]
        put(header.encode("ascii"))
        with (db.blobopen("assets", "content", row[0], readonly=True) if files is None
              else path.open("rb")) as blob:
            encoded(blob, put, aid)
        put(b'"')


def stream_offline(output, db, deck, ident=None, *, files=None, poll=None):
    digest = hashlib.sha256()

    def put(part):
        if poll:
            poll()
        output.write(part)
        digest.update(part)

    head, body, tail = offline_parts(deck, ident)
    put(head.encode("utf8"))
    stream_fonts(deck, put)
    put(body.encode("utf8"))
    put(b'{"deck":')
    put(offline_json(deck).encode("ascii"))
    put(b',"assets":{')
    stream_assets(db, deck, put, files)
    put(b"}}")
    put(tail.encode("utf8"))
    return digest.hexdigest()


class FileDestination:
    """One disposable, already-open temporary file for a convert-only job.

    The native reader owns all material paths until create() returns. Never
    use this sink for editing, refreshing a document or importing WPS layers.
    """
    def __init__(self, output, progress=None):
        self.output = output
        self.progress = progress
        self.digest = None
        self.report = []

    def create(self, deck, *, materials=None):
        from deck import validate
        from equations import normalize
        from store import dump
        check(self.digest is None, "输出只能提交一次")
        if deck.get("format") == "classpage/1":
            libraries.bind(deck, "classpage/1")
        validate(deck)
        # Store.insert_deck and Store.version normalize on either side of
        # the document boundary. Preserve identical canonical text/OMML.
        normalize(deck)
        frozen = normalize(json.loads(dump(deck)))
        validate(frozen)
        files = {} if materials is None else materials.files
        for aid, ref in libraries.references(frozen).items():
            if aid not in files:
                check(materials is not None, "缺少内嵌资源")
                check(materials.put(libraries.MIME, libraries.resource_bytes(ref)) == aid, "资源摘要不一致")
        if self.progress:
            self.progress(99, "正在生成 HTMLPPT 文件")
        self.digest = stream_offline(self.output, None, frozen, files=files,
                                     poll=getattr(self.progress, "check", None))
        self.report = frozen.get("importReport", [])
        return self.digest
