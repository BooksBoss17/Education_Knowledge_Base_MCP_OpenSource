"""File-backed working copies created from the editor's Save As dialog."""
import hashlib
import json
import os
import tempfile
from contextlib import nullcontext
from pathlib import Path

from deck import Conflict, check
from portable import filename, offline_pack, source_fingerprint
from equations import normalize
from store import dump
import document_history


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


def bind_working_file(db, key, path, digest, revision, fingerprint):
    db.execute("""INSERT INTO working_files(deck,path,digest) VALUES (?,?,?)
                  ON CONFLICT(deck) DO UPDATE SET path=excluded.path,digest=excluded.digest""",
               (key,str(path),digest))
    db.execute("INSERT OR REPLACE INTO working_file_sync VALUES (?,?)",(key,revision))
    db.execute("INSERT OR REPLACE INTO source_locations VALUES (?,?)",(key,str(path)))
    db.execute("DELETE FROM opened_sources WHERE deck=?", (key,))
    # The name-based key preserves compatibility with uploads. The path-based key also
    # verifies independent, initially identical files with the same name in two folders.
    db.executemany("INSERT OR IGNORE INTO opened_sources VALUES (?,?)", [
        (fingerprint,key),(source_fingerprint(path.name,[digest,str(path).casefold()]),key)])


def legacy_source_for_path(db, path, fingerprint):
    rows = db.execute("""SELECT s.deck,s.path FROM source_locations s
        LEFT JOIN opened_decks h ON h.deck=s.deck
        WHERE NOT EXISTS(SELECT 1 FROM working_files w WHERE w.deck=s.deck)
        ORDER BY s.path=? COLLATE NOCASE DESC,
                 EXISTS(SELECT 1 FROM opened_sources f WHERE f.deck=s.deck AND f.fingerprint=?) DESC,
                 h.seq DESC,s.rowid DESC""",(str(path),fingerprint))
    for row in rows:
        recorded = Path(row["path"])
        if recorded == path:
            return row["deck"]
        try:
            if recorded.resolve(strict=True) == path:
                return row["deck"]
        except (OSError, RuntimeError):
            continue
    return None


def open_working_file(store, deck, path, digest, fingerprint):
    normalize(deck)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if _digest(path) != digest:
            raise Conflict("文件在打开期间发生了变化，请重新打开")
        owner = db.execute("SELECT deck,digest FROM working_files WHERE path=? COLLATE NOCASE",
                           (str(path),)).fetchone()
        if owner:
            key = owner["deck"]
        else:
            # Adopt a pre-upgrade import of this path, preferring the matching edition.
            key = legacy_source_for_path(db,path,fingerprint)
        store.verify_assets(db,deck)
        if key is None:
            key = store.insert_deck(db,deck,"导入")
            bind_working_file(db,key,path,digest,0,fingerprint)
            return key
        meta = db.execute("SELECT revision,undo FROM decks WHERE id=?",(key,)).fetchone()
        revision = meta["revision"]
        current = store.version(db,key,revision)
        synced = db.execute("SELECT revision FROM working_file_sync WHERE deck=?",(key,)).fetchone()
        if owner and owner["digest"] == digest and synced:
            return key
        base = synced[0] if synced else 0
        if deck != current:
            known = db.execute("SELECT 1 FROM opened_sources WHERE deck=? AND fingerprint=?",
                               (key,fingerprint)).fetchone()
            if (owner and owner["digest"] == digest) or (not owner and known):
                # A legacy library edit may be newer than the unchanged source file.
                base = 0 if store.version(db,key,0) == deck else -1
                bind_working_file(db,key,path,digest,base,fingerprint)
                return key
            previous = store.version(db,key,base) if base >= 0 else None
            if previous == deck:
                bind_working_file(db,key,path,digest,base,fingerprint)
                return key
            if previous != current:
                raise Conflict("幻灯片库和原文件都有新修改。请从主页打开库内版本，另存为后再处理原文件。")
            undo = json.loads(meta["undo"]) + [[revision,revision+1]]
            revision += 1
            db.execute("INSERT INTO versions VALUES(?,?,?,?)",(key,revision,dump(deck),"重新打开原文件"))
            db.execute("UPDATE decks SET revision=?,undo=?,redo='[]' WHERE id=?",(revision,dump(undo),key))
        bind_working_file(db,key,path,digest,revision,fingerprint)
        document_history.saved(db,key,revision,explicit=False)
        return key


def refresh_working_file(store,key):
    with store.db() as db:
        row = db.execute("SELECT path,digest FROM working_files WHERE deck=?",(key,)).fetchone()
    if row:
        path = Path(row["path"])
        try:
            digest = _digest(path)
            if digest is None:
                return "原文件已移动或删除，当前打开的是幻灯片库中的版本"
            if digest != row["digest"]:
                from portable import read_html
                raw = path.read_bytes()
                read_html(store,raw.decode("utf-8-sig"),path.name,reopen=True,
                          working_file=(path,hashlib.sha256(raw).hexdigest()))
        except (OSError,ValueError,KeyError,TypeError) as error:
            return "已保留库内版本："+str(error)


def _board_file_path(store, db, key, deck):
    """Choose a new combined document once, never overwriting an unrelated file."""
    source = db.execute("SELECT path FROM source_locations WHERE deck=?", (key,)).fetchone()
    original = Path(source[0]) if source else None
    if original and original.is_file() and original.suffix.lower() in {".ppt",".pptx",".html",".htmlppt"}:
        # Store the same canonical directory that later saves check, even if
        # the source arrived via a Windows 8.3 alias. Keep the new leaf intact.
        folder, stem = original.parent.resolve(), original.stem
    else:
        folder = store.path.parent.resolve() / "documents"
        folder.mkdir(exist_ok=True)
        stem = filename(deck["title"], "")
    base = folder / (stem + ".htmlppt")
    for n in range(1, 10001):
        candidate = base if n == 1 else folder / (stem + " (" + str(n) + ").htmlppt")
        if not os.path.lexists(candidate) and not db.execute(
                "SELECT 1 FROM working_files WHERE path=? COLLATE NOCASE", (str(candidate),)).fetchone():
            return candidate
    raise Conflict("请选择其他 HTMLPPT 文件名")


def save_working_file(store, key, revision, destination=None, *, connection=None, include_boards=False):
    creating = destination is not None
    with (store.db() if connection is None else nullcontext(connection)) as db:
        if connection is None:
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
            if include_boards and (not row or Path(row["path"]).suffix.lower() != ".htmlppt"):
                path, expected, target = _board_file_path(store,db,key,deck), None, key
            elif not row:
                document_history.saved(db,key,revision)
                return {"id":key,"file":None}
            else:
                path, expected, target = Path(row["path"]), row["digest"], key
                source = db.execute("SELECT path FROM source_locations WHERE deck=?", (key,)).fetchone()
                if not source or Path(source[0]).resolve() != path:
                    raise Conflict("当前文稿的关联位置已变更，请另存为新文件")
                if _digest(path) != expected:
                    raise Conflict("原文件已被移动或修改，请重新打开或另存为")
                synced = db.execute("SELECT revision FROM working_file_sync WHERE deck=?", (key,)).fetchone()
                if synced and synced[0] == revision:
                    document_history.saved(db,key,revision)
                    return {"id":key,"file":str(path)}
        payload = offline_pack(store.pack_deck(db,deck),target).encode("utf8")
        digest = hashlib.sha256(payload).hexdigest()
        fingerprint = source_fingerprint(path.name,[digest])
        bind_working_file(db,target,path,digest,0 if creating else revision,fingerprint)
        store.log_change(db,target,"另存为" if creating else "保存文件",str(path))
        document_history.saved(db,target,0 if creating else revision)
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
