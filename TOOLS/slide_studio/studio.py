"""Local editor service, offline package IO and headless command entry."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import base64
import hashlib
import hmac
import document_history
import json
import os
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit
import webbrowser

from deck import Conflict, apply_edits, blank, check, uid
from authoring import animation_review, brief, canvas
from example import GUIDE_SHA256, guide_package
from htmlppt import MAGIC, MAX_TOTAL, read_document, stream_htmlppt
from portable import ROOT, export_suffix, filename, import_ppt, offline, read_html
from ppt_fonts import FONT_FILES, font_css
from store import Store, dump
from import_queue import ImportJob, ImportQueue, ImportStore, PRESENTATIONS
import session_link
import agent_activity
import agent_inbox
import web_cache
import workspace_connections
import model_profiles
import codex_notify
import chat_delivery
import agent_stops
import private_chat
import component_resources as libraries
from motion import CATALOG, player_script, templates

DEFAULT_HOME = Path(os.environ.get("CLASSPAGE_STUDIO_HOME") or
                    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ClasspageStudio")


def convert_presentation(source, dest, *, progress=None, ppt_mode="serial", ppt_engine="native",
                         local_video=False, output_store=None):
    """Publish only a fully written, verified output under a previously unused name."""
    from save_as import ConversionOutput, record_output
    check(dest.suffix.lower() == ".htmlppt" and not dest.exists(), "请选择尚不存在的 HTMLPPT 输出文件")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".keye-", delete=False) as output:
            tmp = Path(output.name)
            if ppt_engine == "native":
                from ppt_native_stream import FileDestination
                target = FileDestination(output, progress)
                digest = import_ppt(target, source, progress=progress, ppt_mode=ppt_mode,
                                    ppt_engine=ppt_engine, local_video=local_video)
                check(digest and digest == target.digest, "转换文件校验失败")
                report = target.report
            else:
                with tempfile.TemporaryDirectory(prefix="keye-convert-") as scratch:
                    library = Store(Path(scratch) / "studio.sqlite")
                    key = import_ppt(library, source, progress=progress, ppt_mode=ppt_mode,
                                     ppt_engine=ppt_engine, local_video=local_video)
                    if progress:
                        progress(99, "正在生成 HTMLPPT 文件")
                    deck = library.state(key)["deck"]
                    with library.db() as db:
                        digest = stream_htmlppt(output, db, deck, poll=getattr(progress, "check", None))
                    report = deck.get("importReport", [])
        with ConversionOutput() as pending, (output_store.db() if output_store else nullcontext()) as db:
            if db is not None:
                if isinstance(progress, ImportJob):
                    progress.reserve_writer(db)
                record_output(db, dest, digest)
            if hasattr(progress, "seal"):
                progress.seal()
            pending.publish(tmp, dest, digest)
        return report
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def save_feedback_file(library, name, stream, size):
    check(bool(name) and name not in {".",".."} and not re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
          and not name.endswith((" ", ".")) and not Path(name).is_reserved(), "无效文件名")
    directory = library / "feedback-files"
    directory.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=directory))
    path = folder / name
    try:
        with path.open("xb") as dest:
            while size:
                part = stream.read(min(size, 1024*1024))
                check(part, "文件传输中断")
                dest.write(part)
                size -= len(part)
    except BaseException:
        path.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return str(path.resolve())


def save_presentation_ink(server, key, args):
    store = server.store
    command = dict(op="edit", request=args.get("request") or uid(), actor="放映批注",
                   base=args["base"], edits=args["edits"])
    source = server.presentation_file
    if source is not None:
        check(key == server.presentation_key, "当前放映文件已切换")
    has_boards = any(isinstance(edit, dict) and edit.get("path") == ["boards"] for edit in command["edits"])
    if has_boards and (source is None or source.suffix.lower() != ".htmlppt"):
        from save_as import save_working_file
        # A failed file write must also roll back the revision so the live board can be retried.
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            result = store.transact(key, command, connection=db)
            if result["revision"] != command["base"] + 1:
                raise Conflict("放映期间文稿已有更新，请先同步后再保存")
            save_working_file(store, key, result["revision"], connection=db, include_boards=True)
            return result
    if source is None:
        return store.transact(key, command)
    state = store.state(key)
    check(command["base"] == state["revision"], "放映版本已变化，请重新打开")
    deck = apply_edits(state["deck"], state["deck"], command["edits"])
    lock = source.with_name("." + source.name + ".classpage-lock")
    try:
        handle = lock.open("xb")
    except FileExistsError as err:
        raise Conflict("幻灯片文件正在保存，请稍后重试") from err
    temporary = None
    try:
        handle.close()
        with tempfile.NamedTemporaryFile(dir=source.parent, delete=False) as out:
            temporary = Path(out.name)
            if source.suffix.lower() == ".htmlppt":
                with store.db() as db:
                    digest = bytes.fromhex(stream_htmlppt(out, db, deck))
            else:
                content = offline(store, key, deck=deck).encode("utf8")
                digest = hashlib.sha256(content).digest()
                out.write(content)
            out.flush()
            os.fsync(out.fileno())
        with source.open("rb") as current:
            old = hashlib.file_digest(current, "sha256").digest()
        if old == digest:
            return {"saved": True}
        if old != server.presentation_digest:
            raise Conflict("原文件已被其他程序修改，请先保留原文件并重新打开")
        os.replace(temporary, source)
        server.presentation_digest = digest
        return {"saved": True}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)


def reveal_slide_file(file):
    check(Path(file).is_file(), "文件已移动或删除")
    if os.name != "nt":
        return False
    import ctypes
    ole, shell = ctypes.OleDLL("ole32"), ctypes.OleDLL("shell32")
    ole.CoInitializeEx(None, 2)
    pidl = ctypes.c_void_p()
    try:
        shell.SHParseDisplayName(str(file), None, ctypes.byref(pidl), 0, None)
        shell.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
    finally:
        ole.CoTaskMemFree(pidl)
        ole.CoUninitialize()
    return True


def import_path(store, path, *, reopen=False, progress=None, save_converted=False):
    path = Path(path).resolve(strict=True)
    key = _read_path(store,path,reopen=reopen,progress=progress,save_converted=save_converted)
    if reopen:
        store.remember_source(key,path)
    else:
        store.remember_disk_file(key,path,"导入文件")
    return key


def _read_path(store, path, *, reopen, progress=None, save_converted=False):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() in {".ppt", ".pptx"}:
        return import_ppt(store, path, reopen=reopen, progress=progress, save_converted=save_converted)
    check(path.suffix.lower() in {".html", ".htmlppt"}, "支持 PPT、PPTX、可页 HTMLPPT 或 HTML")
    images = path.parent / "images"
    with path.open("rb") as source:
        working_file = None
        if reopen:
            working_file = (path, hashlib.file_digest(source, "sha256").hexdigest())
            source.seek(0)
            with store.db() as db:
                known = db.execute("""SELECT w.deck FROM working_files w JOIN working_file_sync s ON s.deck=w.deck
                                      WHERE w.path=? COLLATE NOCASE AND w.digest=?""",
                                   (str(path), working_file[1])).fetchone()
            if known:
                return known[0]
        return read_document(store, source, path.name, images if images.is_dir() else None,
                             reopen=reopen, working_file=working_file, poll=getattr(progress, "check", None))


def record_open_source(store, key, name, header):
    if not header:
        return
    path = Path(unquote(header))
    if (path.is_absolute() and path.name == name and path.suffix.lower() in {".html", ".htmlppt", ".ppt", ".pptx"}
            and not str(path).startswith(("\\\\", "//")) and path.is_file()):
        store.remember_source(key, path)


def agent_call(store, name, args):
    if name == "catalog":
        section = args.get("section", "effects")
        if section == "resources":
            return libraries.catalog(args.get("name"))
        if section == "authoring":
            deck = store.state(args["id"])["deck"] if args.get("id") else blank("")
            return brief(deck)
        if section == "templates":
            return [t if args.get("name") == t["name"] else {"name": t["name"], "actions": t["actions"]}
                    for t in templates(store if args.get("name") else None) if not args.get("name") or args["name"] == t["name"]]
        if section == "effects":
            return {key: {"label": label, "group": group}
                    for group, entries in CATALOG["authoring"].items() for key, label in entries.items()}
        check(section == "transitions", "未知目录")
        return {key: {"label": item["label"], "group": item.get("group", "page")} for key, item in CATALOG[section].items()}
    if name == "library":
        return store.library()
    if name == "create":
        deck = blank(args["title"])
        for axis in ("width", "height"):
            if axis in args:
                deck[axis] = args[axis]
        return {"id": store.create(deck, actor="新建"), "authoring": brief(deck)}
    if name == "import":
        return {"id": import_path(store, args["path"])}
    key = args["id"]
    if name == "edit":
        return agent_activity.edit(store, key, args["command"])
    if name == "package":
        from package_deck import package

        title = filename(store.state(key)["deck"]["title"])[:-5]
        dest = Path(args["directory"]).resolve(strict=True) / (title + ".zip")
        content = package(store, key)
        if dest.exists():
            # ZIP stores timestamps: compare actual members instead of archive bytes.
            import zipfile
            from io import BytesIO

            with zipfile.ZipFile(dest) as a, zipfile.ZipFile(BytesIO(content)) as b:
                check(
                    a.namelist() == b.namelist()
                    and all(a.read(n) == b.read(n) for n in a.namelist()),
                    "同名幻灯片包已存在且内容不同",
                )
        else:
            with dest.open("xb") as f:
                f.write(content)
            with store.db() as db:
                store.log_change(db,key,"导出文件包",str(dest))
        return {"file": str(dest)}
    if name == "export":
        suffix = export_suffix(args)
        state = store.state(key)
        dest = Path(args["directory"]).resolve(strict=True) / filename(state["deck"]["title"], suffix)
        if suffix == ".htmlppt":
            from save_as import export_htmlppt
            export_htmlppt(store, key, state, dest)
            return {"file": str(dest)}
        html = offline(store, key)
        if dest.exists():
            check(
                dest.read_text("utf8") == html, "导出目标已存在且内容不同，请选择新目录"
            )
        else:
            with dest.open("x", encoding="utf8") as f:
                f.write(html)
        store.remember_disk_file(key,dest,"导出文件")
        return {"file": str(dest)}
    if name == "feedback":
        agent_inbox.recover(store, key)
    state = store.state(key)
    if name == "feedback":
        return {"revision": state["revision"], "feedback": [m for m in state["feedback"] if m["state"] != "scheduled"]}
    check(name == "inspect", "未知操作")
    if args.get("slide"):
        inspected = state["deck"]["slides"][args["slide"]]
        from richtext import GUIDE
        return {
            "revision": state["revision"],
            "slide": inspected,
            "liveEditing": agent_activity.GUIDE,
            **({"richTextEditing":GUIDE} if any("richText" in o for o in inspected["elements"].values()) else {}),
            "animationReview": animation_review(inspected),
            "canvas": canvas(state["deck"]),
        }
    return {
        "revision": state["revision"],
        "title": state["deck"]["title"],
        "liveEditing": agent_activity.GUIDE,
        "canvas": canvas(state["deck"]),
        "pages": [
            {"id": s, "title": state["deck"]["slides"][s]["title"]}
            for s in state["deck"]["order"]
        ],
    }


class LiveChanges:
    """A bounded wait on commits, including those made by a separate MCP process.

    SQLite data_version is comparable only on the same connection. Never keep a
    transaction open while waiting, and never hold the app's worker lock here.
    The cursor is only an invalidation hint. Reads still check the deck and room.
    """
    def __init__(self):
        self.changed = threading.Condition()
        self.db = self.version = None
        self.stamp = secrets.token_hex(12)
        self.closed = False
        self.waiters = 0

    def pulse(self):
        with self.changed:
            self.stamp = secrets.token_hex(12)
            self.changed.notify_all()

    def wait(self, store, previous):
        deadline = time.monotonic() + 1.1
        with self.changed:
            if self.waiters >= 12:
                return None
            self.waiters += 1
            try:
                while not self.closed:
                    if self.db is None:
                        self.db = sqlite3.connect(store.path, check_same_thread=False, timeout=.05)
                        self.db.execute("PRAGMA query_only=ON")
                    version = self.db.execute("PRAGMA data_version").fetchone()[0]
                    if version != self.version:
                        self.version = version
                        self.pulse()
                    remaining = deadline - time.monotonic()
                    if previous != self.stamp or remaining <= 0:
                        return self.stamp
                    self.changed.wait(min(.024, remaining))
            except sqlite3.Error:
                # Fall back to the original snapshot path on transient contention.
                self._close_reader()
                return None
            finally:
                self.waiters -= 1

    def _close_reader(self):
        if self.db is not None:
            self.db.close()
            self.db = self.version = None

    def close(self):
        with self.changed:
            self.closed = True
            self.changed.notify_all()
            self._close_reader()


class WorkspaceHTTPServer(ThreadingHTTPServer):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.live_changes = LiveChanges()
        self.conversions=tempfile.TemporaryDirectory(prefix="keye-downloads-",ignore_cleanup_errors=True)
        self.imports = ImportQueue(self.run_import, Path(self.conversions.name),
                                   preferences=lambda: self.store.home_preferences(),
                                   storage=self._import_storage)

    def _import_storage(self, job):
        from save_as import conversion_settings
        roots = [self.store.path.parent] if job.mode == "open" else []
        if job.save_file:
            roots.append(Path(conversion_settings(self.store)["path"]))
        return roots

    def run_import(self, job):
        source = job.source
        check(source.is_file(), "文件不存在或已移动，请重新选择")
        if job.mode == "convert":
            if job.save_file:
                from save_as import available_htmlppt, conversion_folder
                folder = conversion_folder(self.store, check_writable=True)
                with self.store.db() as db:
                    dest = available_htmlppt(db, folder, filename(source.stem, ""))
            else:
                dest = self.imports.spool / (job.id + ".htmlppt")
            prefs = job.preferences or self.store.home_preferences()
            report = convert_presentation(source, dest, progress=job, output_store=self.store if job.save_file else None,
                                          ppt_mode=prefs["pptMode"], ppt_engine=prefs["pptEngine"],
                                          local_video=prefs["pptLocalVideo"] and not job.upload)
            return {"file": str(dest) if job.save_file else None, "download": not job.save_file, "report": report}

        from save_as import ConversionOutput
        with ConversionOutput() as output, self.store.db() as db:
            store = ImportStore(self.store, db, job)
            store.conversion_output = output
            if not job.upload:
                key = import_path(store, source, reopen=True, progress=job, save_converted=True)
            elif source.suffix.lower() in PRESENTATIONS:
                key = import_ppt(store, source, reopen=True, progress=job, save_converted=job.save_file,
                                 local_video=False)
            else:
                # A browser upload is a temporary copy, never a writable source.
                with source.open("rb") as stream:
                    key = read_document(store, stream, source.name, reopen=True, poll=job.check)
            row = db.execute("SELECT path FROM working_files WHERE deck=?", (key,)).fetchone()
            report = db.execute("""SELECT json_extract(v.body,'$.importReport') FROM decks d
                JOIN versions v ON d.id=v.deck AND d.revision=v.revision WHERE d.id=?
                AND json_type(v.body,'$.importReport')='array'""", (key,)).fetchone()
            job.seal()
            return {"deck": key, "file": row[0] if row else None,
                    "report": json.loads(report[0]) if report and report[0] else []}

    def server_close(self):
        if hasattr(self, "live_changes"):
            self.live_changes.close()
        super().server_close()
        if hasattr(self, "imports"):
            self.imports.close()
        if hasattr(self,"conversions"):
            self.conversions.cleanup()
    # Chromium may open several connections at once for covers and the next editor page.
    request_queue_size = 64

    def service_actions(self):
        if not self.worker_model or time.monotonic()<self.next_presence:
            return
        with self.worker_lock:
            if not self.worker_model:
                return
            model=self.worker_model if self.worker and self.worker.is_alive() else ""
            try:
                workspace_connections.publish(self.store,self.instance,self.worker_deck,model,heartbeat=True)
            except sqlite3.OperationalError:
                self.next_presence=time.monotonic()+1
                return
            self.worker_model=model
            if not model:
                self.worker_deck=None
            self.next_presence=time.monotonic()+workspace_connections.RENEW_SECONDS


class HTTP(BaseHTTPRequestHandler):
    server_version = "Classpage/1"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, *args):
        pass

    def handle_one_request(self):
        # WebView may drop an idle keep-alive socket when closing or switching
        # documents. Nothing has been dispatched until the new request line arrives.
        self.raw_requestline = None
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError):
            if self.raw_requestline is not None:
                raise
            self.close_connection = True

    def send_progress_record(self, record):
        self.wfile.write((dump(record)+"\n").encode("utf8"))
        self.wfile.flush()

    def send_download(self, stream, name):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(stream.seek(0, 2)))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        stream.seek(0)
        shutil.copyfileobj(stream, self.wfile)

    def send_htmlppt(self, key, *, copy=None):
        from save_as import current_deck, named_copy
        store = self.server.store
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024**2) as output:
            with store.db() as db:
                db.execute("BEGIN")
                ident = None
                if copy is not None:
                    deck = current_deck(store, db, key, copy["revision"])
                    ident = key
                    if not copy.get("working"):
                        deck = named_copy(deck, copy["title"])
                        ident = uid()
                else:
                    row = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
                    check(row, "幻灯片不存在")
                    deck = store.version(db, key, row[0])
                stream_htmlppt(output, db, deck, ident)
            # Finish validation and release the read transaction before serving a slow client.
            self.send_download(output, filename(deck["title"], ".htmlppt"))

    def send(self, code, body, mime="application/json; charset=utf-8", headers=None):
        if getattr(self,"streaming_ppt",False):
            self.send_progress_record(body)
            return
        if not isinstance(body, bytes):
            body = dump(body).encode()
        self.send_response(code)
        if code >= 400:
            # Some rejected requests still have an unread body.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self, write):
        store = self.server.store
        addr = f"127.0.0.1:{self.server.server_port}"
        check(self.headers.get("Host") == addr, "无效服务地址")
        path = urlsplit(self.path).path
        if not write and path in {f"/fonts/{file}" for file in FONT_FILES}:
            self.send(200,(ROOT/"ui"/path[1:]).read_bytes(),"font/ttf")
            return
        if not write and path in {
            "/",
            "/editor.js",
            "/agent-activity.js",
            "/agent-inbox.js",
            "/reply-reader.js",
            "/reply-reader.css",
            "/agent-activity.css",
            "/equation-editor.js",
            "/text-editor.js",
            "/text-editor.css",
            "/editor-preview.js",
            "/editor-layout.js",
            "/editor-commands.js",
            "/settings-screen.js",
            "/resource-gallery.js",
            "/model-profiles.js",
            "/settings-screen.css",
            "/effect-icons.js",
            "/effect-gallery.js",
            "/editor.css",
            "/ribbon.css",
            "/home.js",
            "/problem.js",
            "/updates.js",
            "/home.css",
            "/workspace.js",
            "/imports.js",
            "/imports.css",
            "/file-changes.css",
            "/session-dock.js",
            "/agent-guide.json",
            "/agent-guide.html",
            "/web-storage.js",
            "/player.js",
            "/player.css",
            "/show.html",
            "/show.js",
            "/studio-mark.png",
            "/studio-symbol.png",
        }:
            if path == "/":
                requested = parse_qs(urlsplit(self.path).query).get("deck")
                p = ROOT / "ui" / ("index.html" if requested else "home.html")
            else:
                p = ROOT / "ui" / path[1:]
            self.send(
                200,
                player_script().encode("utf8") if path == "/player.js" else
                p.read_bytes()+font_css().encode("utf8") if path == "/player.css" else p.read_bytes(),
                {
                    ".html": "text/html; charset=utf-8",
                    ".css": "text/css; charset=utf-8",
                    ".js": "text/javascript; charset=utf-8",
                    ".json": "application/json; charset=utf-8",
                    ".png": "image/png",
                }[p.suffix],
            )
            return
        # The opaque child has no access to the editor cookie. Its short-lived
        # capability authorizes only this page's cache, never an editor operation.
        guide_route=re.fullmatch(r"/api/onboarding/(workbuddy|dsh|codex|claude)",path)
        if write and guide_route:
            host=guide_route[1]
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=512 or self.headers.get("Origin") not in (None,"http://"+addr):
                self.send(403,{"error":"引导请求无效"})
                return
            body=json.loads(self.rfile.read(length))
            ticket=body.get("ticket") if isinstance(body,dict) else None
            if not isinstance(ticket,str) or not hmac.compare_digest(self.guide_ticket(host),ticket):
                self.send(403,{"error":"引导授权无效"})
                return
            exe=self.guide_executable()
            check(exe,"此编辑器请使用网页版引导")
            with self.server.guide_lock:
                now=time.monotonic()
                if now-self.server.last_guide.get(host,-10)>=0.8:
                    subprocess.Popen([str(exe),"--guide",host],cwd=exe.parent,stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    self.server.last_guide[host]=now
            self.send(200,{"opened":True})
            return
        cache_route=web_cache.ROUTE.fullmatch(path) if write else None
        if cache_route:
            scope=cache_route.groups()[:3]
            if self.headers.get("Origin")!="null" or not hmac.compare_digest(
                    cache_route[4],web_cache.signature(self.server.token,scope)):
                self.send(403,{"error":"缓存授权无效"})
                return
            length=int(self.headers.get("Content-Length","0"))
            check(0<length<=6*web_cache.QUOTA+1024, "缓存请求大小无效")
            command=json.loads(self.rfile.read(length))
            check(isinstance(command,dict), "缓存请求无效")
            self.send(200,web_cache.apply(store,scope,command),headers={"Access-Control-Allow-Origin":"null"})
            return
        if write:
            check(
                self.headers.get("Origin") in {None, "http://" + addr}, "请求来源不符"
            )
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        token = self.headers.get("Authorization", "").removeprefix("Bearer ") or (
            cookie["studio"].value if "studio" in cookie else ""
        )
        if not hmac.compare_digest(token, self.server.token):
            self.send(401, {"error": "请使用启动器显示的本机链接"})
            return
        if path == "/api/imports":
            if write:
                size = int(self.headers.get("Content-Length", "0"))
                check(size > 0, "缺少导入内容")
                ids = self.server.imports.receive(self.rfile, size, self.server.save_secret)
                self.send(202, {"ids": ids})
            else:
                self.send(200, self.server.imports.snapshot())
            return
        if write:
            size = int(self.headers.get("Content-Length", "0"))
            if path == "/api/home/report":
                import app_feedback
                binary = self.headers.get_content_type() == "application/octet-stream"
                meta = int(self.headers.get("X-Keye-Meta", "0")) if binary else size
                if (not (binary or self.headers.get_content_type() == "application/json") or
                        not 0 < meta <= min(size, app_feedback.MAX_META) or size > app_feedback.MAX_BODY):
                    self.send(400, {"error": "请检查反馈格式和长度"})
                    return
                fields = json.loads(self.rfile.read(meta))
                self.send(*app_feedback.submit(fields, self.rfile, size-meta))
                return
            if path == "/api/feedback-file":
                check("Content-Length" in self.headers and size >= 0, "缺少文件大小")
                name = unquote(self.headers.get("X-Filename", ""))
                result = save_feedback_file(store.path.parent, name, self.rfile, size)
                self.send(201, {"path": result})
                return
            if path == "/api/import-html" and self.headers.get_content_type() == "application/octet-stream":
                name = unquote(self.headers.get("X-Filename", ""))
                check(name and name == Path(name).name and Path(name).suffix.lower() == ".htmlppt"
                      and not self.headers.get("X-Keye-Open"), "请选择 HTMLPPT 文件")
                check(0 < size <= MAX_TOTAL, "HTMLPPT 文件大小无效")
                with tempfile.SpooledTemporaryFile(max_size=8 * 1024**2) as stream:
                    while size:
                        part = self.rfile.read(min(size, 512 * 1024))
                        check(part, "文件传输中断")
                        if not stream.tell() and size > 512 * 1024**2:
                            check(part.startswith(MAGIC), "旧版 HTMLPPT 上传文件过大")
                        stream.write(part)
                        size -= len(part)
                    stream.seek(0)
                    key = read_document(store, stream, name, reopen=self.headers.get("X-Studio-Open") == "1")
                record_open_source(store, key, name, self.headers.get("X-Studio-Source"))
                self.send(201, {"id": key})
                return
            check(0 <= size <= 512 * 1024**2, "文件过大")
            data = self.rfile.read(size)
            if path == "/api/login":
                self.send(
                    200,
                    {},
                    headers={
                        "Set-Cookie": f"studio={token}; Path=/; SameSite=Strict; HttpOnly"
                    },
                )
                return
            if path in {"/api/import-ppt","/api/convert-ppt"}:
                name = Path(unquote(self.headers.get("X-Filename", ""))).name
                check(name and not any(c in name for c in '<>:"/\\|?*'), "无效文件名")
                progress=None
                if self.headers.get("X-Keye-Progress")=="1":
                    self.send_response(200)
                    self.send_header("Content-Type","application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control","no-store")
                    self.send_header("X-Content-Type-Options","nosniff")
                    self.send_header("Connection","close")
                    self.end_headers()
                    self.streaming_ppt=self.close_connection=True
                    def progress(percent,detail):
                        self.send_progress_record({"progress":percent,"detail":detail})
                with tempfile.TemporaryDirectory(prefix="classpage-input-") as tmp:
                    src = Path(tmp) / name
                    src.write_bytes(data)
                    if path=="/api/convert-ppt":
                        prefs = store.home_preferences()
                        ppt_mode = prefs["pptMode"]
                        ticket=uid()
                        if self.server.save_secret and self.headers.get("X-Keye-Conversion-File")=="1":
                            from save_as import available_htmlppt, conversion_folder
                            folder = conversion_folder(store, check_writable=True)
                            with store.db() as db:
                                target = available_htmlppt(db, folder, filename(src.stem, ""))
                            report = convert_presentation(src, target, progress=progress, ppt_mode=ppt_mode,
                                                          ppt_engine=prefs["pptEngine"], output_store=store)
                            self.send(201, {"id":ticket, "file":str(target), "report":report})
                            return
                        spool=Path(self.server.conversions.name)
                        for old in spool.glob("*.htmlppt"):
                            try:
                                if old.stem not in self.server.imports.jobs and old.stat().st_mtime < time.time()-3600:
                                    old.unlink(missing_ok=True)
                            except OSError: pass
                        report=convert_presentation(src,spool/(ticket+".htmlppt"),progress=progress,ppt_mode=ppt_mode,
                                                    ppt_engine=prefs["pptEngine"])
                        self.send(201,{"id":ticket,"report":report})
                        return
                    reopen = self.headers.get("X-Studio-Open") == "1"
                    key = import_ppt(store, src, reopen=reopen, progress=progress, local_video=False,
                                     save_converted=bool(self.server.save_secret and reopen))
                record_open_source(store, key, name, self.headers.get("X-Studio-Source"))
                self.send(201, {"id": key, "report":store.state(key)["deck"].get("importReport",[])})
                return
            if path == "/api/asset":
                self.send(
                    201,
                    {"asset": store.asset(self.headers.get("Content-Type", ""), data)},
                )
                return
            args = json.loads(data or b"{}")
            if path in {"/api/imports/cancel", "/api/imports/clear"}:
                self.server.imports.change(path.rsplit("/", 1)[1], args["ids"])
                self.send(200, {})
                return
            if path == "/api/imports/open":
                with self.server.imports.lock:
                    job = self.server.imports.jobs.get(args["id"])
                    check(job and job.state == "done" and job.mode == "convert"
                          and job.result.get("file"), "转换文件不存在")
                    target = Path(job.result["file"])
                self.send(200, {"id": import_path(store, target, reopen=True)})
                return
            if path == "/api/saved-work":
                check(isinstance(args,dict) and type(args.get("revision")) is int
                      and 0 <= args["revision"] < 2**63
                      and all(isinstance(args.get(k),str) for k in ("deck","page","object")),
                      "无效的本机作品")
                self.send(200, store.saved_work(args["deck"], args["revision"], args["page"], args["object"]))
                return
            if path == "/api/equation":
                from equations import office_math,check_omml
                from richtext import linear,math_root
                source=args.get("text","")
                check(isinstance(source,str) and len(source)<=16000,"公式输入过长")
                markup=args.get("omml") or office_math(source.strip())
                root=math_root(markup)
                if args.get("validate"):
                    check_omml(markup)
                self.send(200,{"omml":markup,"text":linear(root)})
                return
            if path == "/api/model-profiles":
                self.send(200,model_profiles.change(store,args))
                return
            if path == "/api/open-project-site":
                check(self.server.save_secret is not None, "仅桌面程序需要此入口")
                check(webbrowser.open("https://github.com/BooksBoss17/Keye"), "未能打开系统浏览器")
                self.send(200,{"opened":True})
                return
            if path == "/api/document-history":
                self.send(200,document_history.action(store,**args))
                return
            if path == "/api/library-retention":
                self.send(200,document_history.library_settings(store,args))
                return
            if path == "/api/cache-files":
                self.send(200,document_history.cache_files(store,args.get("clear")))
                return
            if path == "/api/home/preferences":
                self.send(200, store.home_preferences(args))
                return
            if path == "/api/home/conversion-folder":
                from save_as import configure_conversion_folder, conversion_folder, conversion_settings
                check(self.server.save_secret is not None, "请在可页桌面版设置保存位置")
                if args.get("action") == "show":
                    folder = conversion_folder(store)
                    os.startfile(str(folder))
                    self.send(200, conversion_settings(store))
                    return
                if args.get("action") == "reset":
                    self.send(200, configure_conversion_folder(store, None))
                    return
                check(hmac.compare_digest(self.headers.get("X-Keye-Save",""),self.server.save_secret),
                      "请选择桌面文件夹")
                check(isinstance(args.get("path"),str) and args["path"], "未选择文件夹")
                self.send(200, configure_conversion_folder(store, args["path"]))
                return
            if path=="/api/web-cache/open":
                grant=web_cache.open_page(store,self.server.token,**args)
                self.send(200,json.dumps(grant,ensure_ascii=True,separators=(",",":")).encode("ascii"))
                return
            if path in {"/api/save-as-native","/api/save-working"}:
                from save_as import save_working_file
                if path == "/api/save-as-native":
                    check(self.server.save_secret and hmac.compare_digest(
                        self.headers.get("X-Keye-Save",""),self.server.save_secret), "需要桌面另存为对话框授权")
                    check(isinstance(args["path"],str), "缺少文件位置")
                result = save_working_file(store,args["id"],args["revision"],
                    args["path"] if path == "/api/save-as-native" else None)
                self.send(200,result)
                return
            if path == "/api/browser-copy":
                if export_suffix(args) == ".htmlppt":
                    self.send_htmlppt(args["id"], copy=args)
                    return
                from save_as import current_deck, named_copy
                from portable import offline_pack
                with store.db() as db:
                    db.execute("BEGIN")
                    deck = current_deck(store,db,args["id"],args["revision"])
                    if not args.get("working"):
                        deck = named_copy(deck,args["title"])
                    html = offline_pack(store.pack_deck(db,deck),args["id"] if args.get("working") else uid())
                self.send(200, {"html":html})
                return
            if path == "/api/browser-saved":
                from portable import source_fingerprint, offline_pack
                check(re.fullmatch(r"[0-9a-f]{64}",args["digest"]), "无效的文件摘要")
                fingerprint = source_fingerprint(args["name"],[args["digest"]])
                with store.db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    key = args["id"]
                    deck = store.version(db,key,args["revision"])
                    suffix = Path(args["name"]).suffix.lower()
                    check(suffix in {".htmlppt", ".html"}, "无效的幻灯片文件名")
                    if suffix == ".htmlppt":
                        expected = stream_htmlppt(None, db, deck, key)
                    else:
                        saved = offline_pack(store.pack_deck(db, deck), key).encode("utf8")
                        expected = hashlib.sha256(saved).hexdigest()
                    check(hmac.compare_digest(expected, args["digest"]), "文件内容与保存版本不符")
                    check(not db.execute("SELECT 1 FROM opened_sources WHERE fingerprint=? AND deck!=?",(fingerprint,key)).fetchone(),
                          "文件已关联其他幻灯片")
                    db.execute("INSERT OR IGNORE INTO opened_sources VALUES(?,?)",(fingerprint,key))
                    store.log_change(db,key,"保存文件",args["name"])
                    document_history.saved(db,key,args["revision"])
                self.send(200,{})
                return
            if path in ("/api/agent/status", "/api/agent/message", "/api/agent/draft"):
                live = path == "/api/agent/status" and "watch" in args
                if live:
                    session_link.validate_room(args["room"])
                    cursor = self.server.live_changes.wait(store, args["watch"])
                with self.server.worker_lock:
                    worker = self.server.worker
                    profile = self.server.worker_profile if (
                        self.server.worker_model and self.server.worker_deck == args["deck"]
                        and worker and worker.is_alive()) else None
                    name = profile["id"] if profile else ""
                    view = getattr(self.server,"worker_view",None) if profile else None
                    if path == "/api/agent/message":
                        if profile and args.get("action") != "remove":
                            check(model_profiles.is_verified(store, profile), "模型配置已经变化，请重新连接")
                        result = agent_inbox.submit(store, args, name)
                        if result.get("awaitingStop"):
                            self.server.stop_requested.set()
                        self.server.incoming_feedback.set()
                        if profile:
                            self.server.worker_inbox.set()
                if path != "/api/agent/message":
                    draft = path == "/api/agent/draft"
                    result = agent_activity.status(store, args["deck"], args["room"], args.get("since"), profile=name)
                    if live:
                        result["watch"] = cursor
                        result["session"] = session_link.status(
                            store, args["deck"], args["room"], args.get("sessionSince"))
                    extra = {}
                    if view and (draft or "viewSince" in args) and draft == ("draftPage" in args):
                        try:
                            extra = view.render(result,args)
                        except Exception:
                            pass  # A failed preview must never break status, cancellation or editing.
                    if draft:
                        result = extra
                    elif view and "viewSince" in args:
                        result["views"] = extra
                self.send(200, result)
                return
            dock_actions = {
                "/api/agent/interrupt-visible": agent_activity.interrupt_visible,
                "/api/agent/cancel": agent_activity.cancel,
                "/api/agent/stop": agent_stops.resolve,
                "/api/agent/undo": agent_activity.undo,
                "/api/session/room": session_link.editor_room,
                "/api/session/lease": session_link.room_lease,
                "/api/session/disconnect-saved": session_link.disconnect_saved,
                "/api/session/status": session_link.status,
                "/api/session/issue": session_link.issue,
                "/api/session/disconnect": session_link.disconnect,
                "/api/session/recover": session_link.recover,
                "/api/session/send": session_link.send,
                "/api/session/wake": codex_notify.configure,
                "/api/session/retry-notice": codex_notify.retry_notice,
                "/api/session/listen": chat_delivery.set_policy,
            }
            if path in dock_actions:
                result=dock_actions[path](store, **args)
                if path in ("/api/agent/cancel", "/api/agent/stop"):
                    self.server.stop_requested.set()
                if path in ("/api/session/send", "/api/session/retry-notice", "/api/agent/stop"):
                    self.server.incoming_feedback.set()
                self.send(200,result)
                return
            if path == "/api/session/private":
                self.send(200,self.server.private_chats.connect(**args))
                return
            if path == "/api/session/config":
                config={"mcpServers": {"classpage": {"command": sys.executable, "args": [
                    "-B","-X","utf8",str(Path(__file__).resolve()),"--home",str(store.path.parent.resolve()),"mcp"]}}}
                installed=Path(__file__).resolve().parent.parent/"setup/agents.py"
                normal_home=Path(os.environ.get("LOCALAPPDATA",Path.home()))/"ClasspageStudio"
                available=bool(self.server.save_secret and installed.is_file() and store.path.parent.resolve()==normal_home.resolve())
                guide_exe=self.guide_executable()
                self.send(200,{"config":config,"canConfigure":available,
                          "privateHosts":list(private_chat.runtime.commands()),
                          "guideExe":str(guide_exe) if guide_exe else None,
                          "guideTickets":{host:self.guide_ticket(host) for host in ("workbuddy","dsh","codex","claude")} if guide_exe else {}} if args.get("details") else config)
                return
            if path == "/api/workspace-options":
                self.send(200, store.workspace_options(args))
                return
            if path == "/api/import-html":
                signed = self.headers.get("X-Keye-Open")
                if signed:
                    source = unquote(self.headers.get("X-Studio-Source",""))
                    secret = self.server.save_secret
                    check(secret and hmac.compare_digest(signed,hmac.new(secret.encode(),
                          ("open-file\0"+source).encode(),hashlib.sha256).hexdigest()),"文件未获得桌面打开授权")
                    file = Path(source)
                    check(file.is_absolute() and file.name == args["name"] and file.suffix.lower() in {".html",".htmlppt"},
                          "请选择本机 HTML 或 HTMLPPT 文件")
                    self.send(201,{"id":import_path(store,file,reopen=True)})
                    return
                key = read_html(
                    store,
                    args["html"],
                    args["name"],
                    {
                        k: base64.b64decode(v, validate=True)
                        for k, v in args.get("images", {}).items()
                    },
                    reopen=self.headers.get("X-Studio-Open") == "1",
                )
                record_open_source(store, key, args["name"], self.headers.get("X-Studio-Source"))
                self.send(201, {"id": key})
                return
            if path == "/api/agent/answer":
                with self.server.worker_lock:
                    loop=getattr(self.server,"worker_loop",None)
                    check(loop is not None and bool(self.server.worker_model)
                          and self.server.worker_deck==args.get("deck")
                          and self.server.worker is not None and self.server.worker.is_alive(),
                          "会话已变更，请查看当前对话。")
                    loop.answer(args)
                self.send(200,{"ok":True})
                return
            if path == "/api/agent":
                with self.server.worker_lock:
                    if not args.get("enabled"):
                        workspace_connections.publish(store,self.server.instance,None,None)
                        if self.server.worker_stop:
                            self.server.worker_stop.set()
                        self.server.worker_model = ""
                        self.server.worker_view = None
                        self.server.worker_deck = None
                    else:
                        identity = args.get("profile")
                        check(isinstance(identity,dict), "请先在主页配置 API 并测试所选模型")
                        config = model_profiles.verified_config(store,identity)
                        from agent_worker import watch

                        store.state(args["id"])
                        if self.server.worker and self.server.worker.is_alive():
                            self.server.worker_stop.set()
                            self.server.worker.join(timeout=1.5)
                            check(not self.server.worker.is_alive(),"当前反馈仍在处理中，请等待完成后再连接")
                        self.server.worker_deck = args["id"]
                        self.server.worker_profile = identity
                        self.server.worker_effort = dict(model_profiles.reasoning.picker(config),revision=identity["revision"],
                                                         engine=config.get("engine","direct"),contextUsage=None)
                        # A new snapshot per connection also isolates late or cancelled workers.
                        config["_usage_target"]=self.server.worker_effort
                        self.server.worker_view = config["_views"] = agent_activity.ApiView(self.server.live_changes.pulse)
                        self.server.worker_inbox = config["_incoming"] = threading.Event()
                        self.server.worker_loop=None
                        if config.get("engine")=="native":
                            from native_loop import Interaction
                            self.server.worker_loop=Interaction(self.server.worker_effort)
                            config["_loop"]=self.server.worker_loop
                        self.server.worker_stop = threading.Event()
                        self.server.worker_model = ("内置 Agent · " if config.get("engine")=="native" else "")+config["model"]
                        self.server.worker = threading.Thread(
                            target=watch,
                            args=(
                                store,
                                config,
                                self.server.worker_stop,
                                self.server.worker_deck,
                                identity,
                            ),
                            daemon=True,
                        )
                        try:
                            workspace_connections.publish(store,self.server.instance,self.server.worker_deck,self.server.worker_model)
                            self.server.worker.start()
                        except Exception:
                            self.server.worker_model=""
                            self.server.worker_deck=None
                            workspace_connections.publish(store,self.server.instance,None,None)
                            raise
                self.send(
                    200,
                    {
                        "model": self.server.worker_model,
                        "deck": self.server.worker_deck,
                        "effort": getattr(self.server,"worker_effort",None) if self.server.worker_model else None,
                    },
                )
                return
            if path == "/api/create":
                self.send(201, {"id": store.create(blank(args["title"]),actor="新建")})
                return
            if path == "/api/home/duplicate":
                self.send(201, store.duplicate(args["id"], args["request"]))
                return
            if path == "/api/home/delete":
                store.delete(args["id"], args["base"])
                self.send(200, {})
                return
            if path == "/api/home/manage":
                result = store.manage_items(args["action"], args["items"])
                self.send(200, result or {})
                return
            if path == "/api/home/sort":
                self.send(200, store.home_sort(args["sort"]))
                return
            if path == "/api/home/location":
                result = store.file_location(args["id"])
                result["opened"] = bool(result["path"]) and reveal_slide_file(result["path"])
                self.send(200, result)
                return
            if path == "/api/home/saved-output":
                output = Path(args["path"])
                action = {".png":"保存截图",".zip":"导出文件包"}.get(output.suffix.lower())
                check(action and output.is_absolute() and output.is_file(), "找不到保存的文件")
                with store.db() as db:
                    store.log_change(db,args["id"],action,str(output))
                self.send(200,{})
                return
            if path in {"/api/home/saved-file","/api/home/relink"}:
                if path.endswith("/relink"):
                    store.relink_file(args["id"], args["path"])
                else:
                    store.remember_disk_file(args["id"],args["path"],"导出文件")
                opened = bool(args.get("reveal")) and reveal_slide_file(args["path"])
                self.send(200, {"opened":opened,"path":args["path"]})
                return
            if path.startswith("/api/open/"):
                key = path.split("/")[-1]
                from save_as import refresh_working_file
                warning = refresh_working_file(store,key)
                state = store.state(key, opened=True)
                if self.server.save_secret:
                    with store.db() as db:
                        source = db.execute("SELECT path FROM source_locations WHERE deck=?", (key,)).fetchone()
                        state["desktopPath"] = source[0] if source else ""
                if warning:
                    state["fileWarning"] = warning
                self.send(200,state)
                return
            if path.startswith("/api/presentation-ink/"):
                self.send(200, save_presentation_ink(self.server, path.split("/")[-1], args))
                return
            if path.startswith("/api/edit/"):
                key=path.split("/")[-1]
                if args.get("op")=="comment" and args.pop("useProfile",False):
                    with self.server.worker_lock:
                        check(self.server.worker_deck==key and self.server.worker_model and self.server.worker.is_alive()
                              and model_profiles.is_verified(store,self.server.worker_profile),
                              "API 连接已变更，请重新选择通过测试的模型")
                        args["context"]["apiProfile"]=self.server.worker_profile["id"]
                self.send(200, store.transact(key, args))
                return
        elif path == "/api/library-retention":
            self.send(200,document_history.library_settings(store))
            return
        elif path == "/api/model-profiles":
            self.send(200,model_profiles.listing(store))
            return
        elif path == "/api/library-connections":
            self.send(200,workspace_connections.overview(store))
            return
        elif path == "/api/agent":
            self.send(
                200,
                {"model": self.server.worker_model, "deck": self.server.worker_deck,
                 "profileId":self.server.worker_profile["id"] if self.server.worker_model else None,
                 "effort":getattr(self.server,"worker_effort",None) if self.server.worker_model else None},
            )
            return
        elif path == "/api/home/conversion-folder":
            from save_as import conversion_settings
            check(self.server.save_secret is not None, "保存位置由可页桌面版管理")
            self.send(200, conversion_settings(store))
            return
        elif path == "/api/component-resources":
            self.send(200, [{"key": k, "name": t[0], "hint": t[1]}
                            for k, t in libraries.PREVIEWS.items()])
            return
        elif path.startswith("/api/component-resources/"):
            kind, _, name = path.removeprefix("/api/component-resources/").partition("/")
            check(name in libraries.PREVIEWS and kind in ("cover", "demo"), "未知资源预览")
            if kind == "cover":
                self.send(200, libraries.cover(name), "image/png")
                return
            # Built-in previews never import a document or write to the user's asset table.
            self.send(200, libraries.preview_pack(name))
            return
        elif path == "/api/saved-works":
            self.send(200, store.saved_works())
            return
        elif path == "/api/components":
            self.send(200, templates(store))
            return
        elif path == "/api/workspace-options":
            self.send(200, store.workspace_options())
            return
        elif path == "/api/library":
            self.send(200, store.library())
            return
        elif path == "/api/component-poster":
            from snapshot import component_poster
            params=parse_qs(urlsplit(self.path).query)
            self.send(200,component_poster(store,params["id"][0],params["page"][0],
                      params["object"][0],int(params["revision"][0])),"image/png")
            return
        elif path == "/api/file-changes":
            self.send(200, store.file_changes())
            return
        elif path == "/api/home":
            self.send(200, store.home_items())
            return
        elif path == "/api/home/sort":
            self.send(200, store.home_sort())
            return
        elif path.startswith("/api/cover/"):
            self.send(200, store.cover(path.split("/")[-1]))
            return
        elif path.startswith("/api/history/"):
            since = int(parse_qs(urlsplit(self.path).query).get("since",["0"])[0])
            self.send(200, store.edit_history(path.split("/")[-1],since))
            return
        elif path.startswith("/api/state/"):
            since = int(parse_qs(urlsplit(self.path).query).get("since",["0"])[0])
            key = path.split("/")[-1]
            state = store.state(key, since=since)
            with store.db() as db:
                state["agentEdited"] = bool(db.execute(
                    "SELECT 1 FROM agent_events WHERE deck=? AND revision=? LIMIT 1",
                    (key, state["revision"])).fetchone())
            self.send(200, state)
            return
        elif path.startswith("/api/revision/"):
            key = path.split("/")[-1]
            with store.db() as db:
                row = db.execute(
                    "SELECT revision FROM decks WHERE id=?", (key,)
                ).fetchone()
                check(row, "幻灯片不存在")
                options = store.workspace_options(connection=db)
            result = {"revision": row[0], "sendSelection": options["sendSelection"],
                      "resetScopeOnPageChange": options["resetScopeOnPageChange"],
                      "holdEnterToCancel": options["holdEnterToCancel"], "autoSnap": options["autoSnap"],
                      "apiModel":self.server.worker_model if self.server.worker_deck==key
                      and self.server.worker and self.server.worker.is_alive() else ""}
            if result["apiModel"]:
                result["effort"]=getattr(self.server,"worker_effort",None)
            query = parse_qs(urlsplit(self.path).query)
            if "room" in query:
                result["session"] = session_link.status(store, key, query["room"][0], query.get("since", [None])[0])
            self.send(200, result)
            return
        elif path.startswith("/api/package/"):
            from package_deck import package

            key = path.split("/")[-1]
            name = filename(store.state(key)["deck"]["title"])[:-5] + ".zip"
            self.send(
                200,
                package(store, key),
                "application/zip",
                {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)},
            )
            return
        elif path.startswith("/api/export/"):
            query=parse_qs(urlsplit(self.path).query)
            if query.get("converted")==["1"]:
                ticket=path.rsplit("/",1)[-1]
                check(re.fullmatch("[a-f0-9]{32}",ticket),"无效的转换任务")
                file=Path(self.server.conversions.name)/(ticket+".htmlppt")
                name=filename(query.get("title",["幻灯片"])[0],".htmlppt")
                check(file.is_file(),"转换文件已取走或已过期，请重新转换")
                with file.open("rb") as stream:
                    self.send_download(stream, name)
                # Downloads from the import list remain available until cleared.
                with self.server.imports.lock:
                    if ticket not in self.server.imports.jobs:
                        file.unlink(missing_ok=True)
                return
            key = path.split("/")[-1]
            export_format = parse_qs(urlsplit(self.path).query).get("format", ["html"])
            check(export_format in (["html"], ["htmlppt"]), "未知的幻灯片导出格式")
            if export_format == ["htmlppt"]:
                self.send_htmlppt(key)
                return
            name = filename(store.state(key)["deck"]["title"], ".html")
            self.send(
                200,
                offline(store, key).encode(),
                "text/html; charset=utf-8",
                {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)},
            )
            return
        elif path.startswith("/asset/"):
            self.stream_asset(store, path.split("/")[-1])
            return
        self.send(404, {"error": "找不到此入口"})

    def stream_asset(self, store, key):
        with store.db() as db:
            row = db.execute(
                "SELECT rowid,mime,length(content) FROM assets WHERE id=?", (key,)
            ).fetchone()
            check(row, "找不到素材")
            rowid, mime, size = row
            first, last = 0, size - 1
            partial = self.headers.get("Range")
            if partial:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", partial)
                if match and any(match.groups()):
                    a, b = match.groups()
                    first = int(a) if a else max(0, size - int(b))
                    last = min(size - 1, int(b)) if a and b else size - 1
                else:
                    first = size
                if first > last:
                    self.send(
                        416, b"", "text/plain", {"Content-Range": f"bytes */{size}"}
                    )
                    return
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Accept-Ranges", "bytes")
            if mime == "application/octet-stream":
                self.send_header("Content-Disposition", "attachment")
                self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=86400, immutable")
            if partial:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.end_headers()
            with db.blobopen("assets", "content", rowid, readonly=True) as blob:
                blob.seek(first)
                remaining = last - first + 1
                try:
                    while remaining:
                        chunk = blob.read(min(remaining, 262144))
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return

    def route(self, write):
        try:
            self.handle_request(write)
        except Conflict as exc:
            self.send(409, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Navigation may cancel an outstanding thumbnail or asset response.
            return
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            self.send(400, {"error": str(exc)})
        except Exception as exc:
            self.send(500, {"error": str(exc)})

    def guide_executable(self):
        exe=Path(__file__).resolve().parent.parent/"Keye.exe"
        normal=Path(os.environ.get("LOCALAPPDATA",Path.home()))/"ClasspageStudio"
        return exe if self.server.save_secret and self.server.store.path.parent.resolve()==normal.resolve() and exe.is_file() else None

    def guide_ticket(self,host):
        return hmac.new(self.server.token.encode(),("keye:display-guide:"+host).encode(),hashlib.sha256).hexdigest()

    def do_POST(self):
        self.route(True)

    def do_GET(self):
        self.route(False)


# A Windows installation may allocate loopback ports from a low dynamic range.
# Exclude ports blocked by browser fetch: https://fetch.spec.whatwg.org/#port-blocking
_FETCH_BLOCKED_PORTS = frozenset({
    1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79,
    87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137,
    139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532,
    540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723,
    2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668,
    6669, 6679, 6697, 10080,
})


def open_workspace_server(port):
    if port in _FETCH_BLOCKED_PORTS:
        raise ValueError(f"浏览器不允许使用端口 {port}，请改用 --port 0 自动选择。")
    for _ in range(16):
        server = WorkspaceHTTPServer(("127.0.0.1", port), HTTP)
        if server.server_port not in _FETCH_BLOCKED_PORTS:
            return server
        server.server_close()
    raise OSError("未能分配浏览器可用的本地端口，请重试或指定其他端口。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--desktop", action="store_true", help="Run for a desktop host over private stdio")
    parser.add_argument("--presentation-file", action="store_true", help="Save confirmed presenter ink to the supplied slide file")
    parser.add_argument("--open", type=Path, action="append", dest="files", default=[],
                        help="Open a local course. Desktop hosts may submit multiple files.")
    parser.add_argument(
        "action",
        nargs="?",
        default="serve",
        choices=[
            "serve",
            "init-home",
            "convert",
            "catalog",
            "library",
            "inspect",
            "edit",
            "feedback",
            "create",
            "export",
            "package",
            "import",
            "mcp",
            "agent",
        ],
    )
    parser.add_argument("--args", type=Path, help="UTF-8 JSON parameters")
    parser.add_argument("--input", type=Path, help="待转换的 PPT 或 PPTX 文件")
    parser.add_argument("--with-local-video", action="store_true", help="在原文件所在目录匹配外链视频文件名并嵌入")
    parser.add_argument("--ppt-engine", choices=("native","wps"), default="native", help="原生或 WPS 兼容转换")
    parser.add_argument("--ppt-mode", choices=("auto","serial","parallel"), default="auto", help="PPT 自动、串行或并行处理")
    parser.add_argument("--output", type=Path, help="新 HTMLPPT 路径，默认存到原文件旁")
    args = parser.parse_args()
    if len(args.files) > 1 and (not args.desktop or args.presentation_file or args.action != "serve"):
        parser.error("只有桌面编辑器可以一次导入多份文件")
    args.open = args.files[0] if args.files else None
    if args.action == "convert":
        if not args.input:
            parser.error("convert 需要 --input")
        dest=args.output or args.input.with_suffix(".htmlppt")
        print(dump({"file":str(dest.resolve()),"report":convert_presentation(args.input,dest,ppt_engine=args.ppt_engine,ppt_mode=args.ppt_mode,local_video=args.with_local_video)}))
        return
    path = args.home / "studio.sqlite"
    if args.action == "init-home":
        # Setup never migrates an existing library or opens a running editor.
        if not path.exists():
            Store(path).initialize_home(guide_package, guide_digest=GUIDE_SHA256)
        return
    store = Store(path)
    if args.action == "mcp":
        from mcp_stdio import serve

        serve(store)
        return
    if args.action == "agent":
        from agent_worker import watch

        watch(store)
        return
    if args.action != "serve":
        params = json.loads(args.args.read_text("utf-8-sig")) if args.args else {}
        print(dump(agent_call(store, args.action, params)))
        return
    source = None
    digest = None
    if args.presentation_file:
        check(args.desktop and args.open and args.open.suffix.lower() in {".html", ".htmlppt"}, "需要指定放映文件")
        source = args.open.resolve(strict=True)
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").digest()
    queued_open = args.desktop and args.open and (len(args.files) > 1 or args.open.suffix.lower() in PRESENTATIONS)
    # Portable installs and other user profiles can first start by opening a
    # file directly. Seed before that import, without changing the open target.
    if not args.presentation_file:
        try:
            store.initialize_home(guide_package, guide_digest=GUIDE_SHA256)
        except (OSError, ValueError) as exc:
            print(f"未能载入内置教程：{exc}", file=sys.stderr)
    target = import_path(store, args.open, reopen=True,
                         save_converted=args.desktop and not args.presentation_file) if args.open and not queued_open else None
    server = open_workspace_server(args.port)
    server.daemon_threads = True
    server.worker_deck = None
    server.instance = uid()
    server.next_presence = 0
    server.worker_lock = threading.Lock()
    server.guide_lock=threading.Lock()
    server.last_guide={}
    server.worker = None
    server.worker_model = ""
    server.worker_stop = None
    server.worker_inbox = threading.Event()
    server.store = store
    server.presentation_file, server.presentation_digest, server.presentation_key = source, digest, target
    wake_stop = threading.Event()
    server.incoming_feedback=threading.Event()
    wake_worker = threading.Thread(target=codex_notify.watch, args=(store, wake_stop, server.incoming_feedback), daemon=True)
    wake_worker.start()
    server.private_chats = private_chat.Manager(store)
    server.stop_requested = threading.Event()
    stop_worker = threading.Thread(target=agent_stops.watch, args=(store, wake_stop, server.stop_requested), daemon=True)
    stop_worker.start()
    server.token = secrets.token_urlsafe(32)
    server.save_secret = secrets.token_urlsafe(32) if args.desktop else None
    pending = None
    if queued_open:
        ids = server.imports.submit([ImportJob(server.imports, path.absolute(), "open") for path in args.files])
        pending = ids[0] if len(ids) == 1 else "batch"
    query = "?deck=" + target if target else ""
    url = f"http://127.0.0.1:{server.server_port}/{query}#access={server.token}"
    connection = args.home / "session.json"
    if args.desktop:
        # The owning window closes its pipe on exit, including abnormal exit.
        def wait_for_host():
            sys.stdin.buffer.read(1)
            server.shutdown()

        threading.Thread(target=wait_for_host, daemon=True).start()
        print(dump({"url": url, "deck": target, "saveSecret":server.save_secret, "import": pending}), flush=True)
    else:
        connection.write_text(dump({"url": url, "pid": os.getpid()}), "utf8")
        print("可页 " + url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        # Signal a running conversion before waiting on any independent workers.
        server.imports.close()
        with server.worker_lock:
            if server.worker_stop:
                server.worker_stop.set()
            workspace_connections.publish(store,server.instance,None,None)
        wake_stop.set()
        server.incoming_feedback.set()
        server.stop_requested.set()
        server.private_chats.close()
        if server.worker and server.worker.is_alive():
            server.worker.join(timeout=4)
        stop_worker.join(timeout=12)
        wake_worker.join(timeout=10)
        session_link.release_editor_rooms(store)
        server.server_close()
        if (
            not args.desktop and connection.is_file()
            and json.loads(connection.read_text("utf8"))["pid"] == os.getpid()
        ):
            connection.unlink()


if __name__ == "__main__":
    main()
