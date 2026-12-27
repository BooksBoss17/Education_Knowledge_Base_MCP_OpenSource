"""File-backed working copies created from the editor's Save As dialog."""
import hashlib
import json
import os
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from deck import Conflict, check
from htmlppt import read_document, stream_htmlppt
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


class ConversionOutput:
    """Scope a *new* converted file to the transaction that registers it.

    The caller enters this before opening the database transaction. Rollback
    must never remove a pre-existing file or someone else's later edits.
    """
    def __init__(self):
        self.created = None

    def __enter__(self):
        return self

    def publish(self, tmp, path, digest):
        check(self.created is None, "同一次转换只能生成一个文件")
        original = tmp.stat()
        if os.name == "nt":
            tmp.rename(path)  # Windows rejects a concurrent creation.
        else:
            os.link(tmp, path)
        self.created = path, original, digest

    def __exit__(self, error, exc, traceback):
        if error is None or self.created is None:
            return
        path, original, digest = self.created

        def unchanged():
            current = path.lstat()
            return (original.st_ino and os.path.samestat(current, original)
                    and current.st_size == original.st_size and current.st_mtime_ns == original.st_mtime_ns)

        try:
            if unchanged() and _digest(path) == digest and unchanged():
                path.unlink()
            else:
                raise ValueError("保存记录失败，已保留发生变化的文件：" + path.name) from exc
        except FileNotFoundError:
            pass
        except OSError as err:
            raise ValueError("保存记录失败，文件仍在转换文件夹中：" + path.name) from err


def export_htmlppt(store, key, state, dest):
    """MCP export: publish one complete snapshot without taking ownership of its path."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".keye-", delete=False) as output:
            tmp = Path(output.name)
            with store.db() as db:
                db.execute("BEGIN")
                digest = stream_htmlppt(output, db, state["deck"])
        with ConversionOutput() as pending, store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current_deck(store, db, key, state["revision"])
            if os.path.lexists(dest):
                check(dest.is_file() and not dest.is_symlink() and _digest(dest) == digest,
                      "导出目标已存在且内容不同，请选择新目录")
            else:
                pending.publish(tmp, dest, digest)
            db.execute("INSERT OR REPLACE INTO disk_locations VALUES(?,?,?)", (key, str(dest), "导出文件"))
            store.log_change(db, key, "导出", str(dest))
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def record_output(db, path, digest, previous=None):
    # Saving edits to an imported original must not turn it into a disposable
    # output. Only advance an existing record if its prior bytes also match.
    if previous is None:
        db.execute("INSERT OR REPLACE INTO generated_outputs(path,digest) VALUES (?,?)",
                   (str(path), digest))
    else:
        db.execute("UPDATE generated_outputs SET digest=? WHERE path=? AND digest=?",
                   (digest, str(path), previous))


def bind_working_file(db, key, path, digest, revision, fingerprint):
    db.execute("""INSERT INTO working_files(deck,path,digest) VALUES (?,?,?)
                  ON CONFLICT(deck) DO UPDATE SET path=excluded.path,digest=excluded.digest""",
               (key,str(path),digest))
    db.execute("INSERT OR REPLACE INTO working_file_sync VALUES (?,?)",(key,revision))
    db.execute("INSERT OR REPLACE INTO source_locations VALUES (?,?)",(key,str(path)))
    # Saving new HTMLPPT bytes invalidates the old file digests, not the PPT
    # fingerprint. Opening the original again should keep the edited document.
    db.execute("""DELETE FROM opened_sources WHERE deck=? AND fingerprint NOT IN
                  (SELECT fingerprint FROM ppt_origins WHERE deck=?)""", (key,key))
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


def open_working_file(store, deck, path, digest, fingerprint, *, connection=None):
    normalize(deck)
    with (store.db() if connection is None else nullcontext(connection)) as db:
        if not db.in_transaction:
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
            from revision_content import snapshot
            db.execute("INSERT INTO versions VALUES(?,?,?,?)",(key,revision,dump(snapshot(db,key,deck)),"重新打开原文件"))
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
                with path.open("rb") as source:
                    read_document(store, source, path.name, reopen=True, working_file=(path, digest))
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
    return available_htmlppt(db, folder, stem)


def available_htmlppt(db, folder, stem):
    base = folder / (stem + ".htmlppt")
    for n in range(1, 10001):
        candidate = base if n == 1 else folder / (stem + " (" + str(n) + ").htmlppt")
        if not os.path.lexists(candidate) and not db.execute(
                "SELECT 1 FROM working_files WHERE path=? COLLATE NOCASE", (str(candidate),)).fetchone():
            return candidate
    raise Conflict("请选择其他 HTMLPPT 文件名")


def default_conversion_folder(store):
    app = Path(__file__).resolve().parent
    # An unpackaged development server uses its own isolated profile.
    root = app.parent if app.name == "app" and (app.parent / "Keye.exe").is_file() else store.path.parent
    return root.resolve() / "转换文件"


def conversion_settings(store, db=None):
    with (store.db() if db is None else nullcontext(db)) as conn:
        row = conn.execute("SELECT path FROM ppt_conversion_folder WHERE singleton=1").fetchone()
    return {"path": row[0] if row else str(default_conversion_folder(store)), "isDefault": not row}


def conversion_folder(store, db=None, *, check_writable=False):
    setting = conversion_settings(store, db)
    folder = Path(setting["path"])
    try:
        if setting["isDefault"]:
            folder.mkdir(exist_ok=True)
        if not folder.is_absolute() or not folder.is_dir() or folder.resolve(strict=True) != folder:
            raise ValueError("PPT 转换文件夹已移动或不可用，请在主页设置中更改保存位置。")
        if check_writable:
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".keye-write-"):
                pass
        return folder
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法访问 PPT 转换文件夹，请在主页设置中更改保存位置。") from exc


def configure_conversion_folder(store, path):
    """Only called for a trusted desktop selection or an explicit reset."""
    default = default_conversion_folder(store)
    folder = default if path is None else Path(path)
    check(folder.is_absolute(), "请选择有效的文件夹")
    try:
        if folder == default:
            folder.mkdir(exist_ok=True)
        resolved = folder.resolve(strict=True)
        check(folder != default or resolved == default, "默认转换文件夹已被重定向，请选择其他位置。")
        folder = resolved
        check(folder.is_dir(), "请选择文件夹")
        # A read-only folder must not replace a valid preference.
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".keye-write-"):
            pass
    except (OSError, RuntimeError) as exc:
        raise ValueError("无法写入这个文件夹，请选择其他位置。") from exc
    with store.db() as db:
        if folder == default:
            db.execute("DELETE FROM ppt_conversion_folder WHERE singleton=1")
        else:
            db.execute("INSERT OR REPLACE INTO ppt_conversion_folder VALUES(1,?)", (str(folder),))
        return conversion_settings(store, db)


def save_ppt_conversion(store, key, source_name, fingerprint, progress=None):
    """Attach the first converted file to the import itself, without making a second deck."""
    if hasattr(store, "prepare_write"):
        store.prepare_write()
    with store.db() as db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        linked = db.execute("SELECT path FROM working_files WHERE deck=?", (key,)).fetchone()
        if linked:
            return linked[0]
        check(db.execute("SELECT 1 FROM opened_sources WHERE deck=? AND fingerprint=?",
                         (key, fingerprint)).fetchone(), "PPT 导入记录已变化，请重新打开文件")
        folder = conversion_folder(store, db)
        path = available_htmlppt(db, folder, filename(Path(source_name).stem, ""))
        # Adopting a cached deck must never turn outstanding changes into a save.
        revision = db.execute("""SELECT COALESCE(s.revision,d.revision) FROM decks d
                                 LEFT JOIN document_saves s ON s.deck=d.id WHERE d.id=?""", (key,)).fetchone()[0]
        deck = store.version(db, key, revision)
        db.execute("INSERT INTO ppt_origins VALUES(?,?)", (key, fingerprint))
        if progress:
            progress(99, "正在保存 " + path.name)
        try:
            _publish(store, db, key, deck, revision, path, None, "PPT 转换", converted=True,
                     before_publish=getattr(progress, "seal", None), poll=getattr(progress,"check",None))
        except OSError as exc:
            raise ValueError("无法保存转换文件，请检查磁盘空间或在主页设置中更改文件夹。") from exc
        return str(path)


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
        _publish(store, db, target, deck, 0 if creating else revision, path, expected,
                 "另存为" if creating else "保存文件")
        return {"id":target,"file":str(path)}


def _publish(store, db, target, deck, revision, path, expected, action, *, converted=False, before_publish=None, poll=None):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".keye-",delete=False) as output:
            tmp = Path(output.name)
            if path.suffix.lower() == ".htmlppt":
                digest = stream_htmlppt(output, db, deck, target, poll=poll)
            else:
                payload=offline_pack(store.pack_deck(db,deck),target).encode("utf8")
                digest=hashlib.sha256(payload).hexdigest()
                output.write(payload)
        fingerprint = source_fingerprint(path.name,[digest])
        bind_working_file(db,target,path,digest,revision,fingerprint)
        record_output(db, path, digest, expected)
        store.log_change(db,target,action,str(path))
        if converted:
            document_history.baseline(db,target,revision)
        else:
            document_history.saved(db,target,revision)
        if expected is None:
            if os.path.lexists(path):
                raise Conflict("保存期间目标文件已变化，请重新选择")
            if before_publish:
                before_publish()
            pending = getattr(store, "conversion_output", None) if converted else None
            (pending or ConversionOutput()).publish(tmp, path, digest)
        else:
            _replace_unchanged(tmp, path, expected)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _replace_unchanged(tmp, path, expected):
    # Windows may briefly deny replacement while a previewer is reading a
    # newly created file. Recheck the digest on every attempt, including retries.
    for delay in (0, 0.04, 0.08, 0.16, 0.28):
        if delay:
            time.sleep(delay)
        if _digest(path) != expected:
            raise Conflict("保存期间目标文件已变化，请重新选择")
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            locked = exc
    raise ValueError("无法写入文件，请关闭占用它的程序后重试，或另存为其他文件。") from locked
