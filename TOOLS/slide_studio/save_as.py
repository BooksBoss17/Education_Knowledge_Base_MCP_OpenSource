"""File-backed working copies created from the editor's Save As dialog."""
import hashlib
import os
import tempfile
from pathlib import Path

from deck import Conflict, check
from portable import offline_pack, source_fingerprint


def current_deck(store, db, key, revision):
    row = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
    check(row, "幻灯片不存在")
    if row[0] != revision:
        raise Conflict("文稿已有新修改，请同步后再保存")
    return store.version(db,key,revision)


def named_copy(deck, title):
    check(isinstance(title,str) and 0 < len(title.strip()) <= 160, "副本名称需要 1 至 160 个字符")
    return {**deck, "title":title}


def _digest(path):
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream,"sha256").hexdigest()
    except FileNotFoundError:
        return None


def save_working_file(store, key, revision, destination=None):
    creating = destination is not None
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        deck = current_deck(store,db,key,revision)
        if creating:
            supplied = Path(destination)
            check(supplied.is_absolute() and supplied.suffix.lower() in {".htmlppt",".html"}, "请选择 HTMLPPT 或 HTML 文件")
            path = supplied.resolve()
            check(path.suffix.lower() in {".htmlppt",".html"}, "目标路径必须是幻灯片文件")
            linked = db.execute("""SELECT path FROM source_locations WHERE deck=?
                UNION SELECT path FROM disk_locations WHERE deck=?
                UNION SELECT path FROM working_files""",(key,key))
            check(all(Path(r[0]).resolve() != path for r in linked), "请为副本选择其他文件名或位置")
            deck = named_copy(deck,path.stem)
            expected = _digest(path)
            target = store.insert_deck(db,deck,"另存为")
        else:
            row = db.execute("SELECT path,digest FROM working_files WHERE deck=?", (key,)).fetchone()
            if not row:
                return {"id":key,"file":None}
            path, expected, target = Path(row["path"]), row["digest"], key
            source = db.execute("SELECT path FROM source_locations WHERE deck=?", (key,)).fetchone()
            if not source or Path(source[0]).resolve() != path:
                raise Conflict("当前文稿的关联位置已变更，请另存为新文件")
            if _digest(path) != expected:
                raise Conflict("副本文件已被移动或修改，请另存为新文件")
        payload = offline_pack(store.pack_deck(db,deck),target).encode("utf8")
        digest = hashlib.sha256(payload).hexdigest()
        fingerprint = source_fingerprint(path.name,[digest])
        db.execute("INSERT OR REPLACE INTO working_files VALUES (?,?,?)",(target,str(path),digest))
        db.execute("INSERT OR REPLACE INTO source_locations VALUES (?,?)",(target,str(path)))
        db.execute("DELETE FROM opened_sources WHERE deck=?", (target,))
        db.execute("INSERT INTO opened_sources VALUES (?,?)",(fingerprint,target))
        store.log_change(db,target,"另存为" if creating else "保存文件",str(path))
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".keye-",delete=False) as output:
                tmp = Path(output.name)
                output.write(payload)
            if _digest(path) != expected:
                raise Conflict("保存期间目标文件已变化，请重新选择")
            if expected is None and os.name == "nt":
                tmp.rename(path)  # Windows rejects a concurrent creation.
            elif expected is None:
                os.link(tmp,path)
            else:
                os.replace(tmp,path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return {"id":target,"file":str(path)}
