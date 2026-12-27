"""Transaction store shared by the browser, CLI and agent."""

import base64
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from deck import Conflict, apply_edits, asset_ids, check, uid, validate
from authoring import animation_review, check_reply_scope
import session_link
import agent_activity
import web_cache
import document_history
import revision_content
import workspace_connections
import model_profiles
import component_resources as libraries
from equations import normalize, normalize_object


ASSET_MIMES = frozenset({
    "application/octet-stream", "image/png", "image/jpeg", "image/webp", "image/gif",
    "video/mp4", "video/webm", "audio/mpeg", "audio/wav", "audio/ogg",
})


# A verified import or a "locate file" result is never evidence of authorship.
# Use the same joins for the confirmation and the write-locked recheck.
_HOME_FILES = """
    LEFT JOIN source_locations s ON s.deck=d.id
    LEFT JOIN working_files w ON w.deck=d.id AND w.path=s.path COLLATE BINARY
    LEFT JOIN generated_outputs g ON g.path=w.path AND g.digest=w.digest
        AND (lower(s.path) LIKE '%.htmlppt' OR lower(s.path) LIKE '%.html')
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def edit_label(row):
    path = json.loads(row["path"])
    second = json.loads(row["second_path"] or "[]")
    prop = path[-1]
    if path == ["boards"]:
        return "保存黑板"
    if len(path)>=5 and path[4]=="richText":
        return "编辑文字与公式"
    if path == ["title"] or (path[:1] == ["slides"] and len(path) == 3 and prop == "title"):
        return "重命名幻灯片" if len(path) == 1 else "修改页标题"
    if path == ["order"]:
        return "调整页面顺序"
    if path[0] == "slides" and len(path) == 2:
        return "删除页面" if row["removed"] else ("添加页面" if second == ["order"] else "修改页面")
    if len(path) == 4 and path[2] == "elements":
        if row["removed"]:
            return "删除对象"
        inserted = second == path[:2]+["order"]
        return "插入对象" if inserted else "编辑对象"
    return {"order":"调整图层顺序", "steps":"修改动画", "notes":"修改演讲备注",
            "x":"移动对象","y":"移动对象","w":"调整对象大小","h":"调整对象大小",
            "text":"修改对象内容","size":"调整字号或粗细","name":"重命名对象",
            "rotation":"旋转对象","background":"修改页面背景","fill":"修改填充",
            "color":"修改颜色","font":"修改字体","bold":"修改字重","align":"调整对齐",
            "group":"修改组合","transition":"修改页面切换","transitionDuration":"调整切换时长",
            "accent":"修改主题色","ink":"修改笔迹"}.get(prop, "编辑幻灯片")


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS decks(id TEXT PRIMARY KEY, revision INTEGER, undo TEXT, redo TEXT);
            CREATE TABLE IF NOT EXISTS versions(deck TEXT, revision INTEGER, body TEXT, actor TEXT, PRIMARY KEY(deck,revision));
            CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY, mime TEXT, content BLOB);
            CREATE TABLE IF NOT EXISTS requests(deck TEXT, id TEXT, payload TEXT, response TEXT, PRIMARY KEY(deck,id));
            CREATE TABLE IF NOT EXISTS feedback(id TEXT PRIMARY KEY,deck TEXT,context TEXT,message TEXT,state TEXT,reply TEXT);
            CREATE TABLE IF NOT EXISTS workspace_options(name TEXT PRIMARY KEY, enabled INTEGER NOT NULL);
            -- A delivery receipt outlives its editable/deletable copy.
            CREATE TABLE IF NOT EXISTS guide_deliveries(
                digest TEXT PRIMARY KEY, deck TEXT NOT NULL UNIQUE, refreshed INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS opened_decks(seq INTEGER PRIMARY KEY AUTOINCREMENT, deck TEXT NOT NULL UNIQUE, opened_ms INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS pinned_decks(seq INTEGER PRIMARY KEY AUTOINCREMENT, deck TEXT NOT NULL UNIQUE);
            CREATE TRIGGER IF NOT EXISTS remove_deck_pin AFTER DELETE ON decks BEGIN
                DELETE FROM pinned_decks WHERE deck=OLD.id;
            END;
            CREATE TABLE IF NOT EXISTS opened_sources(fingerprint TEXT PRIMARY KEY, deck TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ppt_conversion_folder(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), path TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ppt_origins(deck TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE);
            CREATE TRIGGER IF NOT EXISTS forget_ppt_origin AFTER DELETE ON decks BEGIN
                DELETE FROM ppt_origins WHERE deck=OLD.id;
            END;
            CREATE TABLE IF NOT EXISTS source_locations(deck TEXT PRIMARY KEY REFERENCES decks(id), path TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS working_files(deck TEXT PRIMARY KEY,path TEXT NOT NULL UNIQUE COLLATE NOCASE,
                digest TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS working_file_sync(deck TEXT PRIMARY KEY, revision INTEGER NOT NULL);
            CREATE TRIGGER IF NOT EXISTS working_file_sync_deleted AFTER DELETE ON decks BEGIN
                DELETE FROM working_file_sync WHERE deck=OLD.id;
            END;
            CREATE TRIGGER IF NOT EXISTS working_file_deleted AFTER DELETE ON decks BEGIN
                DELETE FROM working_files WHERE deck=OLD.id;
            END;
            CREATE TABLE IF NOT EXISTS file_changes(seq INTEGER PRIMARY KEY, title TEXT NOT NULL,
                action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                stamp INTEGER NOT NULL DEFAULT (CAST((julianday('now')-2440587.5)*86400000 AS INTEGER)));
            CREATE TRIGGER IF NOT EXISTS file_changes_limit AFTER INSERT ON file_changes BEGIN
                DELETE FROM file_changes WHERE seq<=NEW.seq-100;
            END;
            CREATE TRIGGER IF NOT EXISTS file_changes_new AFTER INSERT ON versions WHEN NEW.revision=0 BEGIN
                INSERT INTO file_changes(title,action) VALUES(json_extract(NEW.body,'$.title'),
                    CASE NEW.actor WHEN '新建' THEN '新建' WHEN '复制副本' THEN '复制副本'
                                   WHEN '内置示例' THEN '添加示例' ELSE '加入幻灯片库' END);
            END;
            DROP TRIGGER IF EXISTS file_changes_edit;
            CREATE TRIGGER IF NOT EXISTS file_changes_rename AFTER UPDATE OF revision ON decks
                WHEN NEW.revision!=OLD.revision BEGIN
                INSERT INTO file_changes(title,action,detail)
                SELECT json_extract(v.body,'$.title'),'重命名',json_extract(p.body,'$.title')
                FROM versions v JOIN versions p ON p.deck=v.deck
                WHERE v.deck=NEW.id AND v.revision=NEW.revision AND p.revision=OLD.revision
                  AND json_extract(v.body,'$.title')!=json_extract(p.body,'$.title');
            END;
            CREATE TABLE IF NOT EXISTS disk_locations(deck TEXT PRIMARY KEY, path TEXT NOT NULL, label TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS disk_location_deleted AFTER DELETE ON decks BEGIN
                DELETE FROM disk_locations WHERE deck=OLD.id;
            END;
            CREATE TABLE IF NOT EXISTS deck_listing(deck TEXT PRIMARY KEY, created_ms INTEGER, modified_ms INTEGER,
                                                   hidden INTEGER NOT NULL DEFAULT 0);
            CREATE TRIGGER IF NOT EXISTS listing_created AFTER INSERT ON decks BEGIN
                INSERT OR REPLACE INTO deck_listing(deck,created_ms,modified_ms)
                VALUES(NEW.id,CAST((julianday('now')-2440587.5)*86400000 AS INTEGER),
                              CAST((julianday('now')-2440587.5)*86400000 AS INTEGER));
            END;
            CREATE TRIGGER IF NOT EXISTS listing_modified AFTER UPDATE OF revision ON decks
            WHEN NEW.revision != OLD.revision BEGIN
                INSERT INTO deck_listing(deck,modified_ms)
                VALUES(NEW.id,CAST((julianday('now')-2440587.5)*86400000 AS INTEGER))
                ON CONFLICT(deck) DO UPDATE SET modified_ms=excluded.modified_ms;
            END;
            CREATE TRIGGER IF NOT EXISTS listing_deleted AFTER DELETE ON decks BEGIN
                DELETE FROM deck_listing WHERE deck=OLD.id;
            END;
            """)
            db.executescript(session_link.SCHEMA)
            db.executescript(web_cache.SCHEMA)
            db.executescript(document_history.SCHEMA)
            db.executescript(workspace_connections.SCHEMA)
            db.executescript(model_profiles.SCHEMA)
            agent_activity.initialize(db)
            # Seed once from older releases' explicit conversion / Save As
            # records. Never grant deletion rights merely by reopening a file.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_outputs'").fetchone():
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS generated_outputs(
                    path TEXT PRIMARY KEY, digest TEXT NOT NULL)""")
                db.execute("""INSERT OR IGNORE INTO generated_outputs(path,digest)
                    SELECT w.path,w.digest FROM working_files w
                    JOIN source_locations s ON s.deck=w.deck AND s.path=w.path COLLATE BINARY
                    WHERE (lower(w.path) LIKE '%.htmlppt' OR lower(w.path) LIKE '%.html')
                    AND NOT EXISTS(SELECT 1 FROM versions v WHERE v.deck=w.deck AND v.actor='重新打开原文件')
                    AND (EXISTS(SELECT 1 FROM ppt_origins o WHERE o.deck=w.deck)
                      OR EXISTS(SELECT 1 FROM document_event_ids i JOIN file_changes f ON f.seq=i.seq
                                WHERE i.deck=w.deck AND f.action='另存为' AND f.detail=w.path))""")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def home_preferences(self, changes=None):
        """Home settings belong to the local library, never to a slide or a queue."""
        with self.db() as db:
            if changes is not None:
                check(isinstance(changes, dict) and changes.keys() <= {"list", "pptMode", "pptEngine", "pptLocalVideo"}, "无效的主页设置")
                if "list" in changes:
                    check(type(changes["list"]) is bool, "列表设置无效")
                if "pptLocalVideo" in changes:
                    check(type(changes["pptLocalVideo"]) is bool,"同目录视频设置无效")
                if "pptEngine" in changes:
                    check(changes["pptEngine"] in ("native","wps"), "请选择可页原生或 WPS 兼容转换")
                if "pptMode" in changes:
                    check(changes["pptMode"] in ("auto", "serial", "parallel"), "请选择自动、串行或并行")
                if "list" in changes:
                    db.execute("INSERT OR REPLACE INTO workspace_options VALUES('home_list',?)", (changes["list"],))
                if "pptMode" in changes:
                    # Previous versions used a boolean. Keep both explicit choices intact.
                    if changes["pptMode"] == "auto":
                        db.execute("DELETE FROM workspace_options WHERE name='ppt_parallel'")
                    else:
                        db.execute("INSERT OR REPLACE INTO workspace_options VALUES('ppt_parallel',?)",
                                   (changes["pptMode"] == "parallel",))
                if "pptEngine" in changes:
                    db.execute("INSERT OR REPLACE INTO workspace_options VALUES('ppt_wps',?)",
                               (changes["pptEngine"] == "wps",))
                if "pptLocalVideo" in changes:
                    db.execute("INSERT OR REPLACE INTO workspace_options VALUES('ppt_local_video',?)",
                               (changes["pptLocalVideo"],))
            rows = dict(db.execute("SELECT name,enabled FROM workspace_options WHERE name IN "
                                   "('home_list','ppt_parallel','ppt_wps','ppt_local_video')"))
        return {"list": bool(rows.get("home_list")),
                "pptEngine": "wps" if rows.get("ppt_wps") == 1 else "native",
                "pptLocalVideo": rows.get("ppt_local_video") == 1,
                "pptMode": "auto" if "ppt_parallel" not in rows else
                           "parallel" if rows["ppt_parallel"] == 1 else "serial"}

    def workspace_options(self, changes=None, *, connection=None):
        options = {"grid": True, "autoSnap": True, "darkToolbar": False, "compact": False, "liveComponents": True,
                   "sendSelection": True, "holdEnterToCancel": True, "resetScopeOnPageChange": True,
                   **agent_activity.PREFERENCES}
        widths = {"railWidth", "panelWidth"}
        with (self.db() if connection is None else nullcontext(connection)) as db:
            if changes is not None:
                check(isinstance(changes, dict) and all(
                    (k in options and type(v) is bool) or
                    (k in widths and type(v) is int and 0 <= v <= 1000) for k, v in changes.items()
                ), "无效的工作区设置")
                db.executemany("INSERT OR REPLACE INTO workspace_options VALUES (?,?)", changes.items())
            for name, enabled in db.execute("SELECT name, enabled FROM workspace_options"):
                if name in options:
                    options[name] = bool(enabled)
                elif name in widths and type(enabled) is int and 0 < enabled <= 1000:
                    options[name] = enabled
        return options

    def asset(self, mime, content, *, connection=None):
        check(mime in ASSET_MIMES, "不支持的素材格式")
        check(0 < len(content) <= 256 * 1024**2, "素材大小无效")
        key = hashlib.sha256(content).hexdigest()
        with (self.db() if connection is None else nullcontext(connection)) as db:
            db.execute(
                "INSERT OR IGNORE INTO assets VALUES(?,?,?)", (key, mime, content)
            )
        return key

    @staticmethod
    def verify_assets(db, deck):
        for key in asset_ids(deck):
            check(
                db.execute("SELECT 1 FROM assets WHERE id=?", (key,)).fetchone(),
                "找不到素材 " + key,
            )

    def attach_libraries(self, db, deck):
        for digest, ref in libraries.references(deck).items():
            stored = db.execute("SELECT mime,content FROM assets WHERE id=?", (digest,)).fetchone()
            if stored is None:
                self.asset(libraries.MIME, libraries.resource_bytes(ref), connection=db)
            else:
                check(stored[0] == libraries.MIME and hashlib.sha256(stored[1]).hexdigest() == digest,
                      "库内离线资源损坏：" + ref["id"])

    def source_deck(self, fingerprint):
        with self.db() as db:
            row = db.execute("SELECT deck FROM opened_sources WHERE fingerprint=?", (fingerprint,)).fetchone()
            return row["deck"] if row else None

    @staticmethod
    def _pristine_ppt_cache(db, key, fingerprint):
        # A source match can refer to a user's working document. Only upgrade
        # untouched imports from the fixed-width WPS exporter.
        row = db.execute("""
            SELECT substr(a.content,1,24) AS png
            FROM opened_sources f JOIN decks d ON d.id=f.deck
            JOIN versions v ON v.deck=d.id AND v.revision=0
            JOIN assets a ON a.id=json_extract(v.body,'$.slides.p1.reference')
            WHERE f.fingerprint=? AND d.id=? AND d.revision=0 AND v.actor='导入'
              AND json_type(v.body,'$.importReport')='array'
              AND json_extract(v.body,'$.pptImportVersion') IS NULL
              AND NOT EXISTS(SELECT 1 FROM working_files WHERE deck=d.id)
              AND NOT EXISTS(SELECT 1 FROM document_saves WHERE deck=d.id AND saved_ms>0)
              AND NOT EXISTS(SELECT 1 FROM document_checkpoints WHERE deck=d.id)
              AND NOT EXISTS(SELECT 1 FROM editor_room_leases WHERE deck=d.id AND seen>?)
              AND NOT EXISTS(SELECT 1 FROM session_links WHERE deck=d.id AND state IN ('pairing','bound'))
              AND NOT EXISTS(SELECT 1 FROM api_model_presence WHERE deck=d.id AND expires>?)
              AND NOT EXISTS(SELECT 1 FROM feedback WHERE deck=d.id AND state IN ('pending','scheduled'))
            """, (fingerprint, key, time.time()-180, time.time())).fetchone()
        return bool(row and row["png"].startswith(b"\x89PNG\r\n\x1a\n")
                    and int.from_bytes(row["png"][16:20], "big")==1920)

    def needs_ppt_refresh(self, key, fingerprint):
        with self.db() as db:
            return self._pristine_ppt_cache(db, key, fingerprint)

    def refresh_ppt_import(self, key, fingerprint, deck):
        validate(deck)
        normalize(deck)
        with self.db() as db:
            # Conversion runs outside the write transaction. A second window
            # may have opened, edited or removed this document in the meantime.
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT deck FROM opened_sources WHERE fingerprint=?", (fingerprint,)).fetchone()
            if not row or row["deck"] != key:
                raise Conflict("原导入记录已变更，请重新打开 PPT")
            if not self._pristine_ppt_cache(db,key,fingerprint):
                return key
            self.verify_assets(db,deck)
            db.execute("INSERT INTO versions VALUES(?,1,?,?)", (key,dump(revision_content.snapshot(db,key,deck)),"更新 PPT 转换"))
            db.execute("UPDATE decks SET revision=1,undo='[[0,1]]',redo='[]' WHERE id=?", (key,))
            # Reopening a PPT is not a user save. Keep the original revision
            # available without consuming a rollback slot on editor close.
            document_history.baseline(db,key,1)
            db.execute("UPDATE document_saves SET revision=1 WHERE deck=? AND saved_ms=0", (key,))
            return key

    @staticmethod
    def insert_deck(db, deck, actor):
        normalize(deck)
        key = uid()
        db.execute("INSERT INTO decks VALUES(?,0,'[]','[]')", (key,))
        db.execute("INSERT INTO versions VALUES(?,0,?,?)", (key, dump(revision_content.snapshot(db,key,deck)), actor))
        return key

    def initialize_home(self, example_factory, *, guide_digest=None):
        """Deliver a changed bundled guide once, including to pre-existing libraries."""
        with self.db() as db:
            def delivered():
                if guide_digest is not None:
                    return db.execute("SELECT 1 FROM guide_deliveries WHERE digest=?", (guide_digest,)).fetchone()
                return db.execute("SELECT 1 FROM workspace_options WHERE name='home_initialized'").fetchone()

            if delivered():
                return
            db.execute("BEGIN IMMEDIATE")
            if delivered():  # Another window may have completed delivery while we waited.
                return
            first = db.execute("INSERT OR IGNORE INTO workspace_options VALUES ('home_initialized',1)").rowcount
            existing = (not first or db.execute("SELECT 1 FROM decks LIMIT 1").fetchone() is not None
                        or db.execute("SELECT 1 FROM file_changes LIMIT 1").fetchone() is not None)
            if existing and guide_digest is None:
                return
            sample = example_factory()
            deck = sample.get("deck", sample)
            validate(deck)
            if "deck" in sample:
                from portable import decode_assets
                for mime, data in decode_assets(sample["assets"]):
                    self.asset(mime, data, connection=db)
            self.verify_assets(db, deck)
            key = self.insert_deck(db, deck, "内置教程" if "deck" in sample else "内置示例")
            if guide_digest is not None:
                if existing:
                    # Archive only an untouched bundled original. A matching title is
                    # never sufficient. Edits, pins, file links and active rooms win.
                    db.execute("""
                        UPDATE deck_listing SET hidden=1 WHERE hidden=0 AND deck IN (
                          SELECT d.id FROM decks d JOIN versions v ON v.deck=d.id AND v.revision=0
                          WHERE d.id<>? AND d.revision=0 AND v.actor='内置教程'
                            AND json_extract(v.body,'$.title')='可页上手指南'
                            AND NOT EXISTS (SELECT 1 FROM pinned_decks WHERE deck=d.id)
                            AND NOT EXISTS (SELECT 1 FROM working_files WHERE deck=d.id)
                            AND NOT EXISTS (SELECT 1 FROM source_locations WHERE deck=d.id)
                            AND NOT EXISTS (SELECT 1 FROM feedback WHERE deck=d.id)
                            AND NOT EXISTS (SELECT 1 FROM session_links WHERE deck=d.id AND state IN ('bound','pairing'))
                            AND NOT EXISTS (SELECT 1 FROM editor_room_leases WHERE deck=d.id)
                        )""", (key,))
                db.execute("INSERT INTO guide_deliveries VALUES (?,?,?)", (guide_digest, key, int(existing)))

    def create(self, deck, fingerprint=None, *, actor="导入", connection=None):
        if deck.get("format") == "classpage/1":
            libraries.bind(deck, "classpage/1")
        validate(deck)
        with (self.db() if connection is None else nullcontext(connection)) as db:
            if fingerprint:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                existing = db.execute("SELECT deck FROM opened_sources WHERE fingerprint=?", (fingerprint,)).fetchone()
                if existing:
                    return existing["deck"]
            self.attach_libraries(db, deck)
            self.verify_assets(db, deck)
            key = self.insert_deck(db, deck, actor)
            if fingerprint:
                db.execute("INSERT INTO opened_sources VALUES(?,?)", (fingerprint, key))
        return key

    # A newly opened local file has a synced revision but no explicit save yet.
    # Never use decks.revision here: it may include unsaved edits.
    _SAVED_WORKS = """
        SELECT d.id AS deck, v.revision, v.body
        FROM decks d
        LEFT JOIN document_saves s ON s.deck=d.id AND s.saved_ms>0
        LEFT JOIN working_file_sync w ON w.deck=d.id
        JOIN versions v ON v.deck=d.id AND v.revision=coalesce(s.revision,w.revision)
        WHERE NOT EXISTS (SELECT 1 FROM guide_deliveries g WHERE g.deck=d.id)
    """

    @staticmethod
    def _work_steps(slide, oid):
        # Keep the object's own actions. Page entrances, timings for other
        # objects, and group membership belong to the source slide.
        return [s for s in slide["steps"] if s["target"]==oid and s["effect"]=="component"]

    def saved_works(self):
        """Build the picker on demand without copying media or opening decks."""
        seen = set()
        items = []
        with self.db() as db:
            db.execute("BEGIN")
            rows = db.execute(self._SAVED_WORKS + """
                AND instr(v.body, '"component"')>0
                ORDER BY s.saved_ms DESC, d.rowid DESC""")
            for key, rev, body in rows:
                doc = json.loads(body)
                for number, pid in enumerate(doc["order"], 1):
                    slide = doc["slides"][pid]
                    for oid in slide["order"]:
                        obj = slide["elements"][oid]
                        if obj["type"] != "component":
                            continue
                        html = obj["html"]
                        if isinstance(html, str):
                            webgl = any(k in html for k in ("THREE.", "WebGLRenderer", "<model-viewer", "BABYLON."))
                        else:
                            # Large sources are already content-addressed. Do not
                            # inflate their stored parts for a list of names.
                            webgl = False
                        steps = self._work_steps(slide, oid)
                        behavior = {k: obj[k] for k in ("parameters","dependencies","actions","entryAction",
                                    "playbackMode","localPlayback","rememberState","poster","asset") if k in obj}
                        behavior["steps"] = [{k:v for k,v in step.items() if k!="target"} for step in steps]
                        identity = (revision_content.source_digest(obj),
                                    hashlib.sha256(json.dumps(behavior, sort_keys=True, ensure_ascii=False).encode()).digest())
                        if identity in seen:
                            continue
                        seen.add(identity)
                        model = webgl or any(dep["id"].split("@")[0] in {"three","orbit-controls","gltf-loader"}
                                             for dep in obj.get("dependencies", ()))
                        items.append(dict(deck=key, revision=rev, page=pid, object=oid, number=number,
                                          title=doc["title"], slide=slide["title"], name=obj["name"],
                                          kind="3D 模型" if model else "互动演示"))
        return items

    def saved_work(self, key, revision, page, oid):
        """Return one self-contained object from the exact saved revision."""
        with self.db() as db:
            db.execute("BEGIN")
            found = db.execute(self._SAVED_WORKS + " AND d.id=? AND v.revision=?",
                               (key, revision)).fetchone()
            check(found, "来源课件已更新或删除，请刷新本机作品。")
            doc = json.loads(found["body"])
            slide = doc["slides"].get(page)
            obj = slide and slide["elements"].get(oid)
            check(obj and obj["type"]=="component", "未找到这件作品，请刷新后重试。")
            single = {"slides":{page:{"elements":{oid:obj}}}}
            revision_content.hydrate(db, key, single)
            self.verify_assets(db, single)
            return {"component":obj, "steps":self._work_steps(slide, oid)}

    def library(self):
        with self.db() as db:
            return [
                dict(row)
                for row in db.execute("""SELECT d.id,d.revision,json_extract(v.body,'$.title') AS title,
              json_array_length(v.body,'$.order') AS pages FROM decks d JOIN versions v ON v.deck=d.id AND v.revision=d.revision ORDER BY d.rowid DESC""")
            ]

    def home_items(self):
        with self.db() as db:
            return [dict(row) for row in db.execute(f"""
                SELECT d.id, d.revision, json_extract(v.body,'$.title') AS title,
                       json_array_length(v.body,'$.order') AS pages, h.opened_ms,
                       (h.opened_ms IS NULL AND v.actor='内置教程' AND v.revision=0) AS unread_guide,
                       (h.opened_ms IS NULL AND v.revision=0 AND d.id=(
                            SELECT deck FROM guide_deliveries WHERE refreshed=1 ORDER BY rowid DESC LIMIT 1
                       )) IS TRUE AS updated_guide,
                       coalesce(pin.seq,0) AS pin_order,
                       d.rowid AS created_order, v.rowid AS modified_order,
                       m.created_ms, m.modified_ms, coalesce(m.hidden,0) AS hidden,
                       s.path AS source_path, g.digest AS recycle_digest
                  FROM decks d JOIN versions v ON v.deck=d.id AND v.revision=d.revision
                  LEFT JOIN opened_decks h ON h.deck=d.id
                  LEFT JOIN pinned_decks pin ON pin.deck=d.id
                  LEFT JOIN deck_listing m ON m.deck=d.id
                  {_HOME_FILES}
                 ORDER BY pin.seq DESC, h.seq DESC, d.rowid DESC
            """)]

    def remember_source(self, key, path):
        canonical = str(Path(path).resolve())
        with self.db() as db:
            db.execute("""INSERT OR REPLACE INTO source_locations SELECT id,? FROM decks WHERE id=?
                          AND NOT EXISTS(SELECT 1 FROM working_files WHERE deck=? AND path!=? COLLATE NOCASE)""",
                       (str(path), key, key, canonical))

    def home_sort(self, value=None):
        modes = ("opened", "name", "modified", "created")
        with self.db() as db:
            if value is not None:
                check(value in modes, "未知的排序方式")
                db.execute("INSERT OR REPLACE INTO workspace_options VALUES ('home_sort',?)", (modes.index(value),))
            row = db.execute("SELECT enabled FROM workspace_options WHERE name='home_sort'").fetchone()
            return {"sort": modes[row[0]] if row and row[0] in range(len(modes)) else modes[0]}

    def remember_disk_file(self, key, file, label):
        path = Path(file)
        check(path.is_absolute() and path.suffix.lower() in {".ppt", ".pptx", ".html", ".htmlppt"} and
              path.is_file(), "找不到所选的幻灯片文件")
        with self.db() as db:
            check(db.execute("INSERT OR REPLACE INTO disk_locations SELECT id,?,? FROM decks WHERE id=?",
                             (str(path),label,key)).rowcount, "幻灯片不存在")
            if label == "导出文件":
                self.log_change(db, key, "导出", str(path))

    @staticmethod
    def log_change(db, key, action, detail=""):
        # Saves are represented exclusively by document checkpoints.
        if action=="保存文件":
            return
        event=db.execute("""INSERT INTO file_changes(title,action,detail)
            SELECT json_extract(v.body,'$.title'),?,? FROM decks d JOIN versions v
            ON v.deck=d.id AND v.revision=d.revision WHERE d.id=?""",(action,detail,key))
        if event.rowcount:
            db.execute("INSERT INTO document_event_ids VALUES(?,?)",(event.lastrowid,key))

    def file_changes(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM file_changes ORDER BY seq DESC LIMIT 100")]

    def relink_file(self, key, file):
        from recycle import verify_source
        path = Path(file)
        with self.db() as db:
            fingerprints = {r[0] for r in db.execute("SELECT fingerprint FROM opened_sources WHERE deck=?", (key,))}
        check(fingerprints, "没有可核验的导入记录，请将库内幻灯片另存为文件")
        verify_source(path, fingerprints)
        self.remember_disk_file(key,path,"已核验文件")

    def file_location(self, key):
        with self.db() as db:
            row = db.execute("""SELECT s.path AS source,f.path AS file,f.label,
                EXISTS(SELECT 1 FROM opened_sources WHERE deck=d.id) AS imported
                FROM decks d LEFT JOIN source_locations s ON s.deck=d.id
                LEFT JOIN disk_locations f ON f.deck=d.id WHERE d.id=?""",(key,)).fetchone()
        check(row, "幻灯片不存在")
        for file,label in [(row["source"],"原文件"),(row["file"],row["label"])]:
            if file and Path(file).is_file():
                return {"path":file,"label":label}
        return {"path":None,"missing":row["source"] or row["file"],"imported":bool(row["imported"])}

    def duplicate(self, key, request):
        check(isinstance(request, str) and 0 < len(request) <= 100, "缺少请求 ID")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            seen = db.execute("SELECT payload,response FROM requests WHERE deck=? AND id=?", (key, request)).fetchone()
            if seen:
                check(seen["payload"] == "duplicate", "请求 ID 已用于其他操作")
                return json.loads(seen["response"])
            row = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
            check(row, "幻灯片不存在")
            deck = self.version(db, key, row["revision"])
            titles = {r[0] for r in db.execute("""SELECT json_extract(v.body,'$.title') FROM decks d
                JOIN versions v ON v.deck=d.id AND v.revision=d.revision""")}
            n = 1
            while True:
                suffix = " - 副本" if n == 1 else f" - 副本 ({n})"
                title = deck["title"][:160-len(suffix)] + suffix
                if title not in titles:
                    break
                n += 1
            deck["title"] = title
            new = self.insert_deck(db, deck, "复制副本")
            result = {"id": new, "title": title}
            db.execute("INSERT INTO requests VALUES (?,?,?,?)", (key, request, "duplicate", dump(result)))
            return result

    def delete(self, key, base):
        # Previously released clients confirmed library-only deletion.
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._delete_record(db, key, base)

    @staticmethod
    def _delete_record(db, key, base):
        row = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
        if not row:
            return
        if row["revision"] != base:
            raise Conflict("幻灯片已更新，请重新确认删除")
        Store.log_change(db,key,"从库中删除")
        db.execute("DELETE FROM session_messages WHERE link IN (SELECT id FROM session_links WHERE deck=?)", (key,))
        for table in ("session_links", "model_connection_rooms", "editor_room_leases", "feedback", "requests", "opened_decks", "opened_sources",
                      "source_locations", "versions"):
            db.execute(f"DELETE FROM {table} WHERE deck=?", (key,))
        db.execute("DELETE FROM decks WHERE id=?", (key,))

    def delete_files(self, items):
        from recycle import verify_output, recycle_file
        prepared = []
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                key = item["id"]
                row = db.execute(f"""SELECT d.revision,s.path,g.digest FROM decks d {_HOME_FILES}
                                    WHERE d.id=?""", (key,)).fetchone()
                if not row:
                    continue
                if (row["revision"] != item["base"] or row["path"] != item["source_path"]
                        or item.get("recycle_digest", row["digest"]) != row["digest"]):
                    raise Conflict("幻灯片或关联文件已变化，请刷新后重新确认")
                # Protected originals never reach filesystem operations, even
                # when the old record points at a missing or inaccessible PPT.
                path = Path(row["path"]) if row["digest"] else None
                stamp = None
                if path:
                    try:
                        stamp = path.lstat()
                    except FileNotFoundError:
                        pass
                    if stamp is not None:
                        fingerprints = {r[0] for r in db.execute("SELECT fingerprint FROM opened_sources WHERE deck=?", (key,))}
                        verify_output(path, row["digest"], fingerprints)
                prepared.append((key,item["base"],path,stamp))
            # All conflicts and fingerprints have been checked before touching a source.
            # On a shell error commit only preceding successful entries; the rest can be retried.
            recycled = set()
            for index,(key,base,path,stamp) in enumerate(prepared):
                if path and path not in recycled:
                    try:
                        try:
                            current = path.lstat()
                        except FileNotFoundError:
                            current = None
                        if ((current is None) != (stamp is None) or current and
                                (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns) !=
                                (stamp.st_dev,stamp.st_ino,stamp.st_size,stamp.st_mtime_ns)):
                            raise ValueError("待回收的生成文件已变化：" + str(path))
                        if current:
                            recycle_file(path)
                            recycled.add(path)
                            self.log_change(db,key,"移入回收站",str(path))
                        db.execute("DELETE FROM generated_outputs WHERE path=?", (str(path),))
                    except (OSError, ValueError) as error:
                        db.commit()
                        raise ValueError(f"已处理 {index} 份，其余保留。{error}") from error
                self._delete_record(db, key, base)
        return {"removed": len(prepared), "recycled": len(recycled)}

    def manage_items(self, action, items):
        check(action in ("delete", "hide", "show", "pin", "unpin") and isinstance(items, list) and items, "请选择幻灯片")
        if action == "delete":
            return self.delete_files(items)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                key = item["id"]
                row = db.execute("SELECT revision FROM decks WHERE id=?", (key,)).fetchone()
                if not row:
                    raise Conflict("幻灯片已删除，请刷新列表")
                if action in ("pin", "unpin"):
                    sql = ("INSERT OR IGNORE INTO pinned_decks(deck) VALUES (?)" if action == "pin"
                           else "DELETE FROM pinned_decks WHERE deck=?")
                    if db.execute(sql, (key,)).rowcount:
                        self.log_change(db, key, "置顶" if action == "pin" else "取消置顶")
                    continue
                if db.execute("""INSERT INTO deck_listing(deck,hidden) VALUES (?,?)
                    ON CONFLICT(deck) DO UPDATE SET hidden=excluded.hidden WHERE hidden!=excluded.hidden""",
                              (key, action=="hide")).rowcount:
                    self.log_change(db,key,"隐藏" if action=="hide" else "恢复显示")

    def cover(self, key):
        with self.db() as db:
            row = db.execute("""
                SELECT json_extract(v.body,'$.width') AS width, json_extract(v.body,'$.height') AS height,
                       s.value AS page FROM decks d JOIN versions v ON v.deck=d.id AND v.revision=d.revision
                  JOIN json_each(v.body,'$.slides') s ON s.key=json_extract(v.body,'$.order[0]')
                 WHERE d.id=?
            """, (key,)).fetchone()
        check(row, "幻灯片不存在")
        page = json.loads(row["page"])
        for obj in page["elements"].values():
            normalize_object(obj)
            for field in ("html", "actions", "parameters"):
                obj.pop(field, None)
            if obj["type"] in {"audio", "video"}:
                poster = obj.get("poster")
                obj.update(type="image" if poster else "text", asset=poster or "", text=obj["name"])
                obj.pop("original", None)
        return {"width": row["width"], "height": row["height"], "page": {
            k: page[k] for k in ("elements", "order", "background", "backdrop", "webPage","title") if k in page
        }}

    @staticmethod
    def version(db, key, revision):
        row = db.execute(
            "SELECT body FROM versions WHERE deck=? AND revision=?", (key, revision)
        ).fetchone()
        check(row, "未找到幻灯片版本")
        deck=revision_content.hydrate(db, key, json.loads(row[0]))
        from ppt_richtext import hydrate
        hydrate(db,key,deck)
        return normalize(deck)

    def state(self, key, *, opened=False, since=0):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE" if opened else "BEGIN")
            meta = db.execute("SELECT * FROM decks WHERE id=?", (key,)).fetchone()
            check(meta, "幻灯片不存在")
            if opened:
                document_history.baseline(db,key,meta["revision"])
                db.execute("INSERT OR REPLACE INTO opened_decks(deck,opened_ms) VALUES(?,?)",
                           (key, time.time_ns() // 1_000_000))
            return {
                "id": key,
                "revision": meta["revision"],
                "unsaved": document_history.status(db,key,meta["revision"]),
                "canUndo": any(pair[1] > since for pair in json.loads(meta["undo"])),
                "canRedo": self._can_redo(json.loads(meta["redo"]), since),
                "deck": self.version(db, key, meta["revision"]),
                "feedback": [
                    {**dict(r), "context": json.loads(r["context"])}
                    for r in db.execute(
                        """SELECT f.id,f.context,f.message,f.state,f.reply,r.rowid AS chatOrder,r.updated AS chatUpdated,r.steps AS chatSteps
                           FROM feedback f LEFT JOIN agent_runs r ON r.deck=f.deck AND r.id=f.id
                           WHERE f.deck=? ORDER BY f.rowid""",
                        (key,),
                    )
                ],
            }

    @staticmethod
    def _can_redo(redo, since):
        # A different window may have undone a step from before this window opened.
        # Redo must not skip across that boundary to reach a later step.
        return bool(redo and redo[-1][1] > since)

    def edit_history(self, key, since=0):
        with self.db() as db:
            db.execute("BEGIN")
            meta = db.execute("SELECT revision,undo,redo FROM decks WHERE id=?",(key,)).fetchone()
            check(meta,"幻灯片不存在")
            undo, redo = json.loads(meta["undo"]), json.loads(meta["redo"])
            undo = [pair for pair in undo if pair[1] > since]
            redo = redo if self._can_redo(redo, since) else []
            revisions = [after for _,after in undo + redo[::-1]]
            labels = dict.fromkeys(revisions, "编辑幻灯片")
            # Project small fields from historical requests; a single pasted page
            # may otherwise contain megabytes of content. Duplicate-copy receipts
            # in older libraries have a plain-text payload.
            if revisions:
                for row in db.execute("""SELECT json_extract(response,'$.revision') AS revision,
                    json_extract(payload,'$.edits[0].path') AS path,
                    json_extract(payload,'$.edits[0].remove') AS removed,
                    json_extract(payload,'$.edits[1].path') AS second_path
                    FROM requests WHERE deck=? AND json_extract(response,'$.revision') IN
                    (SELECT value FROM json_each(?)) AND CASE WHEN json_valid(payload)
                    THEN json_extract(payload,'$.op') END='edit'""", (key,dump(revisions))):
                    if row["revision"] in labels:
                        labels[row["revision"]] = edit_label(row)
            return {"revision":meta["revision"], "position":len(undo),
                    "steps":["本次起点", *(labels[v] for v in revisions)]}

    def transact(self, key, cmd, *, connection=None, authored=False, deferred=False):
        op = cmd["op"]
        req = cmd["request"]
        check(isinstance(req, str) and 0 < len(req) <= 100, "缺少请求 ID")
        packed = json.dumps(cmd, sort_keys=True, ensure_ascii=False, allow_nan=False)
        receipt = revision_content.edit_receipt(cmd, packed)
        with (self.db() if connection is None else nullcontext(connection)) as db:
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            seen = db.execute(
                "SELECT payload,response FROM requests WHERE deck=? AND id=?",
                (key, req),
            ).fetchone()
            if seen:
                check(seen[0] in (packed, receipt), "请求 ID 已用于其他操作")
                return json.loads(seen[1])
            meta = db.execute("SELECT * FROM decks WHERE id=?", (key,)).fetchone()
            check(meta, "幻灯片不存在")
            rev = meta["revision"]
            cur = self.version(db, key, rev)
            base = cmd["base"]
            check(type(base) is int and 0 <= base <= rev, "无效基础版本")
            undo, redo = json.loads(meta["undo"]), json.loads(meta["redo"])
            since = cmd.get("since",0)
            check(type(since) is int and 0 <= since <= rev, "无效的历史起点")
            result = {}
            if op == "edit":
                if "feedbackId" in cmd:
                    feedback = db.execute(
                        "SELECT context FROM feedback WHERE deck=? AND id=? AND state='pending'",
                        (key, cmd["feedbackId"]),
                    ).fetchone()
                    if not feedback:
                        raise Conflict("意见已处理或不存在")
                    check_reply_scope(json.loads(feedback["context"]), cmd["edits"], allow_page_replacement=True)
                before = cur
                cur = apply_edits(cur, self.version(db, key, base), cmd["edits"], authored=authored)
                if authored:
                    review = []
                    for pid, page in cur["slides"].items():
                        prior = before["slides"].get(pid, {})
                        if page == prior:
                            continue
                        for item in animation_review(page):
                            k = item["object"]
                            if (page["elements"][k] != prior.get("elements", {}).get(k)
                                    or page["steps"] != prior.get("steps")):
                                review.append(dict(item, slide=pid))
                        if len(review) >= 20:
                            break
                    if review:
                        result["animationReview"] = review[:20]
                self.attach_libraries(db, cur)
                self.verify_assets(db, cur)
                undo.append([rev, rev + 1])
                redo.clear()
            elif op == "history":
                if rev != base:
                    raise Conflict("操作历史已更新，请重新选择步骤")
                steps = undo + redo[::-1]
                position = cmd.get("position")
                start = sum(pair[1] <= since for pair in undo)
                end = len(steps) if self._can_redo(redo,since) else len(undo)
                check(type(position) is int and 0 <= position <= end-start, "本次历史步骤不存在")
                position += start
                if position == len(undo):
                    result["revision"] = rev
                    db.execute("INSERT INTO requests VALUES(?,?,?,?)",(key,req,packed,dump(result)))
                    return result
                target = steps[position][0] if position < len(undo) else steps[position-1][1]
                cur = self.version(db,key,target)
                undo, redo = steps[:position], steps[position:][::-1]
            elif op in {"undo", "redo"}:
                if rev != base:
                    raise Conflict("幻灯片已更新，请确认后再撤销或重做")
                src, dst = (undo, redo) if op == "undo" else (redo, undo)
                check(src and src[-1][1] > since, "本次打开后没有可撤销或恢复的操作")
                item = src.pop()
                cur = self.version(db, key, item[0 if op == "undo" else 1])
                dst.append(item)
            elif op == "comment":
                if "dockRoom" in cmd:
                    session_link.validate_room(cmd["dockRoom"])
                    session_link.expire(db)
                    if session_link.current_link(db, key, cmd["dockRoom"]):
                        raise Conflict("此对话框的连接已变更，请确认接收会话后再发送")
                ctx = session_link.message_context(db, cmd["context"])
                attachments=ctx.get("imageAttachments",[])
                check(isinstance(attachments,list) and len(attachments)<=64, "单条反馈最多附加 64 张图片")
                total=0
                for aid in attachments:
                    check(isinstance(aid,str) and len(aid)==64, "图片附件无效")
                    asset=db.execute("SELECT mime,length(content) FROM assets WHERE id=?",(aid,)).fetchone()
                    check(asset and asset[0] in {"image/png","image/jpeg","image/webp","image/gif"}, "图片附件不存在")
                    total+=asset[1]
                check(total<=32*1024*1024,"图片附件合计超过 32 MB")
                page = self.version(db, key, base)["slides"].get(ctx["slide"])
                ctx = session_link.marked_context(ctx, page)
                check(
                    page
                    and isinstance(ctx["selection"], list)
                    and all(i in page["elements"] for i in ctx["selection"]),
                    "选区已失效",
                )
                check(
                    type(ctx.get("step", 0)) is int and ctx.get("step", 0) >= 0,
                    "无效播放步",
                )
                check(
                    isinstance(cmd["message"], str)
                    and 0 < len(cmd["message"].strip()) <= 8000,
                    "意见为空或过长",
                )
                fid = uid()
                db.execute(
                    "INSERT INTO feedback VALUES(?,?,?,?,?,?)",
                    (
                        fid,
                        key,
                        dump({**ctx, "base": base}),
                        cmd["message"],
                        "scheduled" if deferred else "pending",
                        "",
                    ),
                )
                agent_activity.enqueue(db, key, fid, ctx, phase="scheduled" if deferred else "queued")
                result["feedbackId"] = fid
            elif op not in {"reply", "clarify", "retry_note"}:
                raise ValueError("未知命令")
            if "feedbackId" in cmd or op in {"reply", "clarify", "retry_note"}:
                check(
                    op in {"edit", "reply", "clarify", "retry_note"}
                    and len(cmd.get("reply", "").strip()) > 0,
                    "缺少处理说明",
                )
                row = db.execute(
                    "UPDATE feedback SET state=?,reply=? WHERE id=? AND deck=? AND state='pending'",
                    (
                        {"retry_note": "pending", "clarify": "needs_input"}.get(
                            op, "resolved"
                        ),
                        cmd["reply"],
                        cmd["feedbackId"],
                        key,
                    ),
                )
                if row.rowcount != 1:
                    raise Conflict("意见已处理或不存在")
            db.execute(
                "INSERT INTO versions VALUES(?,?,?,?)",
                (key, rev + 1, dump(revision_content.snapshot(db,key,cur)), str(cmd.get("actor", "agent"))[:100]),
            )
            db.execute(
                "UPDATE decks SET revision=?,undo=?,redo=? WHERE id=?",
                (rev + 1, dump(undo), dump(redo), key),
            )
            if "feedbackId" in cmd:
                agent_activity.finish_feedback(db, key, cmd, rev + 1)
            result["revision"] = rev + 1
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?)", (key, req, receipt, dump(result))
            )
            return result

    def portable(self, key):
        deck = self.state(key)["deck"]
        with self.db() as db:
            return self.pack_deck(db,deck)

    @staticmethod
    def pack_deck(db, deck):
        assets = {}
        refs = libraries.references(deck)
        for aid in sorted(asset_ids(deck)):
            r = db.execute("SELECT mime,content FROM assets WHERE id=?", (aid,)).fetchone()
            check(r, "缺少离线资源或素材：" + aid)
            if aid in refs:
                check(r[0] == libraries.MIME and hashlib.sha256(r[1]).hexdigest() == aid,
                      "无法导出，离线资源损坏：" + refs[aid]["id"])
            assets[aid] = f"data:{r[0]};base64," + base64.b64encode(r[1]).decode()
        return {"deck": deck, "assets": assets}
