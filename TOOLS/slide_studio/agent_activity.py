"""Durable Agent work and editor-only controls shared by independent processes.

The authority for a paired request stays in session_messages. For API feedback it
stays in feedback. State transitions and slide writes use the same SQLite lock.
Only concise targets, never the prompt, credentials or proposed content, go here.
"""
from contextlib import contextmanager
import hashlib
import threading
from collections import deque
import json
import time

from authoring import check_reply_scope
from deck import Conflict, check, uid

ACTIVE = ("queued", "processing", "editing", "waiting")
GUIDE = ("多步编辑可使用 studio_edit，command 中 op=task。独立任务以 action=begin 和唯一 request 取得 taskId。"
         "配对时沿用 feedbackId 作为 taskId，每次传绑定 credential。先 action=progress 报告 slide、可选 object 和 total，"
         "再用 action=step 携带 taskId、base、唯一 request 和 edits，按返回的 revision 继续。"
         "action=status 查询状态，已打断立即停止。独立任务以 finish 或 fail 结束，配对任务用 studio_session_reply 收尾。")
PREFERENCES = {"showAgentEdits": True, "allowAgentInterrupt": True, "followAgentEdits": False}
IDLE = 90
EXPIRY = 1800
REVIEW_SECONDS = 1.4
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs(
 deck TEXT, id TEXT, kind TEXT NOT NULL, link TEXT NOT NULL DEFAULT '',
 actor TEXT NOT NULL, phase TEXT NOT NULL, updated REAL NOT NULL,
 target TEXT NOT NULL DEFAULT '{}', steps INTEGER NOT NULL DEFAULT 0,
 total INTEGER NOT NULL DEFAULT 0, last_revision INTEGER, contiguous INTEGER DEFAULT 1,
 signature TEXT NOT NULL DEFAULT '', PRIMARY KEY(deck,id));
CREATE INDEX IF NOT EXISTS agent_recent ON agent_runs(deck,updated DESC);
CREATE INDEX IF NOT EXISTS agent_by_link ON agent_runs(link);
CREATE TABLE IF NOT EXISTS agent_receipts(
 deck TEXT,id TEXT,request TEXT,signature TEXT,response TEXT,PRIMARY KEY(deck,id,request));
CREATE TABLE IF NOT EXISTS agent_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,deck TEXT,id TEXT,phase TEXT,target TEXT,steps INTEGER,revision INTEGER);
CREATE INDEX IF NOT EXISTS agent_event_stream ON agent_events(deck,seq);
CREATE TABLE IF NOT EXISTS agent_interrupt_window(
 deck TEXT, id TEXT, room TEXT, client TEXT, shown REAL NOT NULL,
 PRIMARY KEY(deck,id,room));
CREATE TRIGGER IF NOT EXISTS end_interrupt_window AFTER UPDATE OF phase ON agent_runs
 WHEN NEW.phase != 'processing' BEGIN
 DELETE FROM agent_interrupt_window WHERE deck=OLD.deck AND id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS drop_interrupt_window AFTER DELETE ON agent_runs BEGIN
 DELETE FROM agent_interrupt_window WHERE deck=OLD.deck AND id=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS remove_agent_runs AFTER DELETE ON decks BEGIN
 DELETE FROM agent_runs WHERE deck=OLD.id;
 DELETE FROM agent_receipts WHERE deck=OLD.id;
 DELETE FROM agent_events WHERE deck=OLD.id;
END;
"""


def initialize(db):
    upgrade = not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_runs'").fetchone()
    db.executescript(SCHEMA)
    if upgrade:
        # Existing inboxes may already have work in flight during an upgrade.
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT * FROM feedback WHERE state='pending'"):
            enqueue(db, row["deck"], row["id"], json.loads(row["context"]))
        for row in db.execute("""SELECT m.id fid,m.context,m.state delivery,l.* FROM session_messages m
                JOIN session_links l ON m.link=l.id WHERE l.state='bound'
                AND m.state IN ('queued','offered','received')"""):
            enqueue(db, row["deck"], row["fid"], json.loads(row["context"]), row,
                    "queued" if row["delivery"] == "queued" else "processing")
        db.commit()


def _hash(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _row(db, deck, task):
    check(isinstance(task, str) and 0 < len(task) <= 100, "任务编号无效")
    row = db.execute("SELECT * FROM agent_runs WHERE deck=? AND id=?", (deck, task)).fetchone()
    check(row, "没有找到该文稿的编辑任务")
    return row


def _active(row):
    if row["phase"] not in ACTIVE:
        raise Conflict("此任务已打断，不能继续写入" if row["phase"] == "cancelled" else "此任务已经结束")
    if row["kind"] == "direct" and time.time() - row["updated"] >= EXPIRY:
        raise Conflict("编辑任务已过期，请重新检查文稿后新建任务")


def _record(db, deck, task, revision=None):
    db.execute("""INSERT INTO agent_events(deck,id,phase,target,steps,revision)
                  SELECT deck,id,phase,target,steps,? FROM agent_runs WHERE deck=? AND id=?""",
               (revision, deck, task))
    db.execute("""DELETE FROM agent_events WHERE deck=? AND seq<=(
            SELECT seq FROM agent_events WHERE deck=? ORDER BY seq DESC LIMIT 1 OFFSET 128)""", (deck, deck))


def _insert(db, deck, task, kind, actor, phase, target, link="", signature="", total=0):
    added = db.execute("""INSERT OR IGNORE INTO agent_runs(deck,id,kind,actor,phase,updated,target,link,signature,total)
             VALUES(?,?,?,?,?,?,?,?,?,?)""", (deck, task, kind, actor, phase, time.time(),
                                             json.dumps(target), link, signature, total))
    if added.rowcount:
        _record(db, deck, task)
    return _row(db, deck, task)


def enqueue(db, deck, task, context, binding=None, phase="queued"):
    if binding:
        kind, actor, link = "session", binding["label"] or binding["host"], binding["id"]
    else:
        kind, actor, link = "api" if context.get("apiProfile") else "feedback", "Agent", ""
    return _insert(db, deck, task, kind, actor, phase,
                   {"slide": context["slide"], "objects": context.get("selection", [])[:8]}, link)


def describe(edits):
    """Derive targets from paths, not from actor names or generated explanations."""
    pages, objects, fields = {}, {}, set()
    for edit in edits:
        path = edit.get("path") if isinstance(edit, dict) else None
        check(isinstance(path, list) and path and all(isinstance(p, str) for p in path), "无效编辑路径")
        if path[0] == "slides" and len(path) >= 2:
            pages[path[1]] = True
            if len(path) >= 4 and path[2] == "elements":
                objects[(path[1], path[3])] = True
        fields.add(path[-1] if len(path) != 6 else path[4])
    slide = next(iter(pages), "")
    label = "调整内容"
    for names, name in (({"text", "richText", "omml"}, "编辑文字"), ({"x", "y", "w", "h"}, "调整布局"),
                        ({"steps", "transition"}, "调整动画"), ({"title"}, "修改标题"),
                        ({"color", "fill", "background", "theme"}, "调整配色"), ({"order"}, "调整顺序")):
        if fields <= names:
            label = name
            break
    return {"slide": slide, "objects": [i for p, i in objects if p == slide][:8], "pages": list(pages)[:64],
            "pageCount": len(pages), "objectCount": len(objects), "label": label}


def transition(db, deck, task, phase, *, target=None, revision=None, total=None):
    row = _row(db, deck, task)
    _active(row)
    encoded = json.dumps(target) if target is not None else row["target"]
    contiguous = row["contiguous"]
    if revision is not None and row["steps"] and revision != row["last_revision"] + 1:
        contiguous = 0
    db.execute("""UPDATE agent_runs SET phase=?,updated=?,target=?,steps=steps+?,total=?,
               last_revision=coalesce(?,last_revision),contiguous=? WHERE deck=? AND id=?""",
               (phase, time.time(), encoded, int(revision is not None), total if total is not None else row["total"],
                revision, contiguous, deck, task))
    if revision is not None or phase != row["phase"] or encoded != row["target"] or total is not None:
        _record(db, deck, task, revision)
    if phase not in ACTIVE:
        import agent_inbox
        agent_inbox.advance(db, deck, row)


def revoke(db, link):
    db.execute("UPDATE agent_runs SET phase='removed',updated=? WHERE link=? AND phase='scheduled'", (time.time(), link))
    rows = db.execute("SELECT * FROM agent_runs WHERE link=?", (link,)).fetchall()
    for row in rows:
        if row["phase"] in ACTIVE:
            transition(db, row["deck"], row["id"], "cancelled")


def _undoable(row, revision):
    return bool(row["phase"] in ("done", "cancelled", "needs_input", "failed") and row["contiguous"]
                and row["steps"] and row["last_revision"] == revision)


def _public(row, revision, now):
    age = max(0, now - row["updated"])
    phase = row["phase"]
    if phase in ACTIVE and row["kind"] == "direct" and age >= EXPIRY:
        phase = "expired"
    return dict(id=row["id"], kind=row["kind"], actor=row["actor"], phase=phase,
                target=json.loads(row["target"]), steps=row["steps"], total=row["total"],
                revision=row["last_revision"], active=phase in ACTIVE,
                stale=phase in ("processing", "editing") and age >= IDLE, age=int(age),
                canUndo=_undoable(row, revision))


def _revision(db, deck):
    meta = db.execute("SELECT revision FROM decks WHERE id=?", (deck,)).fetchone()
    check(meta, "幻灯片不存在")
    return meta[0]


def status(store, deck, room, since=None, *, profile=""):
    import session_link
    import agent_inbox
    session_link.validate_room(room)
    agent_inbox.recover(store, deck)
    check(since is None or type(since) is int and 0 <= since < 2**63, "进度序号无效")
    with store.db() as db:
        db.execute("BEGIN")
        revision = _revision(db, deck)
        options = store.workspace_options(connection=db)
        now = time.time()
        # Resolve the room through the binding so that recovery transfers the
        # controls and the previous room loses them in the same transaction.
        visible = "(a.link='' OR a.link IN (SELECT id FROM session_links WHERE deck=? AND room=?))"
        predicate = "a.deck=? AND " + visible
        args = (deck, deck, room)
        rows = db.execute(f"""SELECT a.* FROM agent_runs a WHERE {predicate}
                    AND a.phase NOT IN ('scheduled','removed')
                    AND (a.phase IN ('queued','processing','editing','waiting') OR a.updated>?)
                    ORDER BY a.updated DESC""", (*args, now - 20)).fetchall()
        jobs = [_public(row, revision, now) for row in rows]
        seq = db.execute("SELECT coalesce(max(seq),0) FROM agent_events WHERE deck=?", (deck,)).fetchone()[0]
        events = []
        if seq and ((since is None and jobs) or (since is not None and since < seq)):
            known = {j["id"] for j in jobs}
            for e in db.execute(f"""SELECT e.* FROM agent_events e JOIN agent_runs a
                    ON a.deck=e.deck AND a.id=e.id WHERE e.deck=? AND e.seq>? AND {predicate}
                    ORDER BY e.seq""", (deck, since or 0, *args)):
                if since is None and (e["id"] not in known or e["revision"] is None):
                    continue
                evt = {**dict(e), "target": json.loads(e["target"])}
                if e["phase"] in ("queued","removed","cancelled","needs_input"):
                    item = db.execute("SELECT state,reply FROM feedback WHERE id=? AND deck=?", (e["id"], deck)).fetchone()
                    if item:
                        evt["feedback"] = dict(item)
                events.append(evt)
        return dict(revision=revision, options={k: options[k] for k in PREFERENCES}, seq=seq, events=events,
                    inbox=agent_inbox.view(db, deck, room, profile),
                    jobs=[j for j in jobs if j["active"] or j["age"] < 20])


def _owner(db, deck, room, task):
    import session_link
    session_link.validate_room(room)
    row = _row(db, deck, task)
    if row["link"]:
        check(db.execute("SELECT 1 FROM session_links WHERE id=? AND deck=? AND room=?",
                         (row["link"], deck, room)).fetchone(), "此任务属于其他窗口")
    return row


def cancel(store, deck, room, task):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        return cancel_locked(store, db, deck, room, task)


def cancel_locked(store, db, deck, room, task, *, priority=""):
    import agent_stops
    row = _owner(db, deck, room, task)
    revision = _revision(db, deck)
    if _public(row, revision, time.time())["active"]:
        check(store.workspace_options(connection=db)["allowAgentInterrupt"], "已在设置中关闭打断")
        if row["link"]:
            import agent_inbox
            agent_inbox.hold_legacy_queue(db,deck,row["link"],task,priority)
            agent_stops.begin(db, row["link"], task, priority)
            note = "旧任务写入已拦截，等待客户端停止" if agent_stops.pending(db, row["link"]) else "已取消该留言"
            changed = db.execute("""UPDATE session_messages SET state='cancelled',reply=?
                 WHERE link=? AND id=? AND state IN ('queued','offered','received')""", (note, row["link"], task))
            check(changed.rowcount, "会话状态已变化，请刷新后重试")
            db.execute("UPDATE session_links SET version=version+1 WHERE id=?", (row["link"],))
        elif row["kind"] in ("api", "feedback"):
            changed = db.execute("""UPDATE feedback SET state='cancelled',reply='已打断'
                 WHERE deck=? AND id=? AND state='pending'""", (deck, task))
            check(changed.rowcount, "反馈状态已变化，请刷新后重试")
        transition(db, deck, task, "cancelled")
    result = _public(_row(db, deck, task), revision, time.time())
    if row["link"]:
        result["stop"] = agent_stops.public(db, row["link"])
    return result


def undo(store, deck, room, task, base):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = _owner(db, deck, room, task)
        meta = db.execute("SELECT * FROM decks WHERE id=?", (deck,)).fetchone()
        if row["phase"] == "undone":
            return {"revision": meta["revision"]}
        if type(base) is not int or meta["revision"] != base or not _undoable(row, base):
            raise Conflict("文稿已有其他变化，无法单独撤销本次任务。请查看操作历史。")
        stack = json.loads(meta["undo"])
        if stack[-row["steps"]:] != [[n-1, n] for n in range(base-row["steps"]+1, base+1)]:
            raise Conflict("历史步骤已变化，未撤销")
        result = store.transact(deck, dict(op="history", actor="撤销 Agent 编辑", request=uid(), base=base,
                                           position=len(stack)-row["steps"]), connection=db)
        db.execute("UPDATE agent_runs SET phase='undone',updated=? WHERE deck=? AND id=?", (time.time(), deck, task))
        _record(db, deck, task)
        return result


def check_pending(store, deck, task, *, heartbeat=False):
    with store.db() as db:
        if heartbeat:
            db.execute("BEGIN IMMEDIATE")
        row = _row(db, deck, task)
        _active(row)
        if heartbeat:
            db.execute("UPDATE agent_runs SET updated=? WHERE deck=? AND id=?", (time.time(), deck, task))


def preparing(store, deck, task, *, api=False):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if api:
            db.execute("UPDATE agent_runs SET kind='api' WHERE deck=? AND id=? AND kind='feedback'", (deck, task))
        transition(db, deck, task, "processing")


def interrupt_visible(store, deck, room, task):
    """Credit only a live editor's rendered stop button, never time spent queued."""
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = _owner(db, deck, room, task)
        if (row["phase"] != "processing" or row["kind"] not in ("session", "api", "feedback")
                or not store.workspace_options(connection=db)["allowAgentInterrupt"]):
            return {"recorded": False}
        lease = db.execute("""SELECT client FROM editor_room_leases
                              WHERE deck=? AND room=? AND seen>?""",
                           (deck, room, time.time()-45)).fetchone()
        if not lease:
            return {"recorded": False}
        db.execute("""INSERT INTO agent_interrupt_window(deck,id,room,client,shown)
                    VALUES(?,?,?,?,?)
                    ON CONFLICT(deck,id,room) DO UPDATE SET client=excluded.client,shown=excluded.shown
                    WHERE client<>excluded.client""",
                   (deck, task, room, lease[0], time.monotonic()))
        return {"recorded": True}


def _review_delay(store, db, deck, row):
    if not store.workspace_options(connection=db)["allowAgentInterrupt"]:
        return 0
    live = db.execute("""SELECT count(*),min(w.shown) FROM editor_room_leases e
                 LEFT JOIN agent_interrupt_window w ON w.deck=e.deck AND w.room=e.room
                     AND w.client=e.client AND w.id=?
                 WHERE e.deck=? AND e.seen>?
                 AND (?='' OR e.room=(SELECT room FROM session_links WHERE id=?))""",
                      (row["id"], deck, time.time()-45, row["link"], row["link"])).fetchone()
    if not live[0]:
        return 0
    elapsed = max(0, time.monotonic() - live[1]) if live[1] is not None else 0
    return max(0, REVIEW_SECONDS - elapsed)


def _review(store, deck, task, delay):
    # A one-shot write still gets its full cancellation window outside the lock.
    # A visible running task may already have offered that window during generation.
    if delay > 0:
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            time.sleep(min(.12, max(0, deadline-time.monotonic())))
            with store.db() as db:
                row = _row(db, deck, task)
                if row["phase"] == "done":
                    return  # final transaction will return/check the original receipt
                _active(row)


@contextmanager
def reply_transaction(store, deck, task):
    try:
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    except Exception:
        # A conflict rolls back both the revision and the state transition.
        # Let the sender correct the request, without a phantom editing glow.
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT phase FROM agent_runs WHERE deck=? AND id=?", (deck, task)).fetchone()
            if row and row["phase"] == "editing":
                transition(db, deck, task, "waiting")
        raise


def preview(store, deck, task, edits):
    if not edits:
        return
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, deck, task)
        if row["phase"] == "done":
            return  # session_reply retry still needs its original receipt check
        delay = _review_delay(store, db, deck, row)
        transition(db, deck, task, "editing", target=describe(edits))
    _review(store, deck, task, delay)


def finish_feedback(db, deck, cmd, revision):
    phase = {"retry_note": "waiting", "clarify": "needs_input"}.get(cmd["op"], "done")
    edits = cmd.get("edits") if cmd["op"] == "edit" else None
    transition(db, deck, cmd["feedbackId"], phase, target=describe(edits) if edits else None,
               revision=revision if edits else None)


def _request(cmd):
    req = cmd.get("request")
    check(isinstance(req, str) and 0 < len(req) <= 100, "缺少请求 ID")
    return req


def _target(store, db, deck, revision, cmd, context=None):
    slide = cmd.get("slide", "")
    obj = cmd.get("object", "")
    check(isinstance(slide, str) and isinstance(obj, str) and (slide or not obj), "编辑目标无效")
    if slide:
        page = store.version(db, deck, revision)["slides"].get(slide)
        check(page and (not obj or obj in page["elements"]), "目标页面或对象不存在")
        if context is not None:
            check_reply_scope(context, [{"path": ["slides", slide, "title"]}])
    return {"slide": slide, "objects": [obj] if obj else []}


def task_command(store, deck, cmd):
    """Opt-in streaming via the existing studio_edit command envelope."""
    import session_link
    action = cmd.get("action")
    check(action in ("begin", "status", "progress", "step", "finish", "fail"), "未知任务操作")
    total = cmd.get("total")
    check(total is None or type(total) is int and 0 < total <= 100000, "预计步骤数无效")
    with store.db() as db:
        db.execute("BEGIN" if action == "status" else "BEGIN IMMEDIATE")
        revision = _revision(db, deck)
        if action == "begin":
            check(not {"credential", "taskId", "feedbackId", "edits"} & cmd.keys(), "绑定留言请直接使用原任务编号")
            task = "run-" + _hash([deck, _request(cmd)])
            prior = db.execute("SELECT * FROM agent_runs WHERE deck=? AND id=?", (deck, task)).fetchone()
            if prior:
                check(prior["signature"] == _hash(cmd), "请求 ID 已用于其他任务")
                row = prior
            else:
                target = _target(store, db, deck, revision, cmd)
                row = _insert(db, deck, task, "direct", "Agent", "editing" if target["slide"] else "processing",
                              target, signature=_hash(cmd), total=total or 0)
            return dict(taskId=task, revision=revision, job=_public(row, revision, time.time()))
        task = cmd.get("taskId")
        row = _row(db, deck, task)
        context = None
        if row["kind"] == "session":
            binding = session_link.authorize(db, cmd.get("credential"))
            check(row["link"] == binding["id"] and binding["deck"] == deck, "此任务不属于绑定会话")
            message = db.execute("SELECT * FROM session_messages WHERE id=? AND link=?",
                                 (task, row["link"])).fetchone()
            check(message, "留言不存在")
            context = json.loads(message["context"])
        else:
            check(row["kind"] == "direct" and "credential" not in cmd, "请使用原编辑入口")
        if action == "status":
            return dict(taskId=task, revision=revision, job=_public(row, revision, time.time()))
        if action == "step":
            request = _request(cmd)
            signature = _hash({k: v for k, v in cmd.items() if k != "credential"})
            prior = db.execute("SELECT * FROM agent_receipts WHERE deck=? AND id=? AND request=?",
                               (deck, task, request)).fetchone()
            if prior:
                check(prior["signature"] == signature, "步骤编号已经使用")
                return json.loads(prior["response"])
        else:
            check("edits" not in cmd, "只有 step 可以提交编辑")
        if action in ("finish", "fail"):
            check(not context, "绑定任务请通过 studio_session_reply 结束")
            phase = "done" if action == "finish" else "failed"
            if row["phase"] == phase:
                return dict(taskId=task, revision=revision, job=_public(row, revision, time.time()))
        _active(row)
        if context:
            check(message["state"] == "received", "请先确认领取该留言")
        if action == "progress":
            target = _target(store, db, deck, revision, cmd, context) if "slide" in cmd or "object" in cmd else json.loads(row["target"])
            transition(db, deck, task, "editing" if target.get("slide") else "processing", target=target, total=total)
        elif action == "step":
            edits = cmd.get("edits")
            if context:
                check_reply_scope(context, edits)
                session_link.check_title_target(message["message"], edits)
            check(type(cmd.get("base")) is int, "请提供本步骤所依据的版本")
            op = dict(op="edit", actor=row["actor"], base=cmd["base"], request="step-"+uid(), edits=edits)
            result = store.transact(deck, op, connection=db, authored=True)
            transition(db, deck, task, "editing", target=describe(edits), revision=result["revision"], total=total)
            result.update(taskId=task, steps=row["steps"]+1)
            db.execute("INSERT INTO agent_receipts VALUES(?,?,?,?,?)",
                       (deck, task, request, signature, json.dumps(result)))
            return result
        else:
            transition(db, deck, task, phase)
        return dict(taskId=task, revision=revision, job=_public(_row(db, deck, task), revision, time.time()))


def edit(store, deck, cmd):
    check(isinstance(cmd, dict), "编辑命令无效")
    if cmd.get("op") == "task":
        return task_command(store, deck, cmd)
    check("taskId" not in cmd and "credential" not in cmd, "分步编辑请使用 op=task 及 action=step")
    if cmd.get("op") not in ("edit", "undo", "redo", "history"):
        return store.transact(deck, cmd, authored=True)
    req = _request(cmd)
    task = cmd.get("feedbackId") if "feedbackId" in cmd else "once-" + _hash([deck, req])
    edits = cmd.get("edits") if cmd["op"] == "edit" else None
    label = {"history": "调整历史步骤", "undo": "撤销操作", "redo": "重做操作"}.get(cmd["op"], "调整内容")
    target = describe(edits) if edits else {"label": label}
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        _revision(db, deck)
        if db.execute("SELECT 1 FROM requests WHERE deck=? AND id=?", (deck, req)).fetchone():
            return store.transact(deck, cmd, connection=db, authored=True)
        if "feedbackId" in cmd:
            row = _row(db, deck, task)
            check(row["kind"] in ("api", "feedback"), "绑定留言请使用 studio_session_reply")
            _active(row)
            delay = _review_delay(store, db, deck, row)
            transition(db, deck, task, "editing", target=target)
        else:
            row = _insert(db, deck, task, "legacy", "Agent", "editing", target, signature=_hash(cmd))
            check(row["signature"] == _hash(cmd), "请求 ID 已用于其他操作")
            _active(row)
            delay = _review_delay(store, db, deck, row)
    try:
        _review(store, deck, task, delay)
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM requests WHERE deck=? AND id=?", (deck, req)).fetchone():
                return store.transact(deck, cmd, connection=db, authored=True)
            _active(_row(db, deck, task))
            result = store.transact(deck, cmd, connection=db, authored=True)
            if "feedbackId" not in cmd:
                transition(db, deck, task, "done", revision=result["revision"] if edits else None)
            return result
    except Exception:
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT phase FROM agent_runs WHERE deck=? AND id=?", (deck, task)).fetchone()
            if row and row["phase"] in ACTIVE:
                transition(db, deck, task, "waiting" if "feedbackId" in cmd else "failed")
        raise

class ApiView:
    """Window-local, best-effort display. Never put these objects into feedback or ACP history."""
    def __init__(self, notify=None):
        self.lock = threading.Lock()
        self.traces = {}
        self.notify = notify

    def start(self, task):
        trace = _Trace(self.notify)
        with self.lock:
            self.traces[task] = trace
            if len(self.traces) > 6:
                del self.traces[next(iter(self.traces))]
        return trace

    def render(self, status, args):
        if not status["options"]["showAgentEdits"]:
            return {}
        cursors = args.get("viewSince")
        page = args.get("draftPage")
        result = {}
        for job in status["jobs"]:
            task = job["id"]
            with self.lock:
                trace = self.traces.get(task)
            if not trace or job["kind"] != "api":
                continue
            live = job["phase"] in ("processing","editing")
            if page is not None:
                if live and args.get("task") == task:
                    return trace.slide(args.get("batch"),page)
                continue
            since = cursors.get(task) if isinstance(cursors,dict) else None
            result[task] = trace.read(since,live)
        return result


class _Trace:
    # The producer only appends short records or swaps a validated immutable document.
    # Rendering, projecting one slide and serializing happen on a separate HTTP thread.
    def __init__(self, notify=None):
        self.lock = threading.Lock()
        self.notify = notify
        self.events = deque()
        self.seq = self.chars = 0
        self.draft = None
        self.id = uid()
        self.closed = False
        self.generating = ""

    def _append(self, kind, text):
        if self.closed or not text:
            return
        self.generating = ""
        self.seq += 1
        self.events.append((self.seq,kind,text))
        self.chars += len(text)
        while len(self.events)>4096 or self.chars>196608:
            self.chars -= len(self.events.popleft()[2])
        if self.notify:
            self.notify()

    def count(self, size, tools):
        with self.lock:
            if not self.closed:
                self.generating = ("正在生成工具参数" if tools else "正在生成答复")+f" · {size:,} 字符"
                if self.notify:
                    self.notify()

    def thought(self, text):
        with self.lock:
            if isinstance(text,str):
                self._append("thought",text[-196608:])

    def event(self, label, kind="step"):
        with self.lock:
            self._append(kind,label[:180])

    def staged(self, doc, edits, batch, direct=False):
        try:
            paths = [e["path"] for e in edits]
            pid = next((p[1] for p in reversed(paths) if len(p)>1 and p[0]=="slides"),None)
            with self.lock:
                if not self.closed:
                    self.draft = (batch,doc,pid,edits if direct else None)
                    action = describe(edits)["label"]
                    location = f"第 {doc['order'].index(pid)+1} 页 · " if pid in doc["order"] else ""
                    state = "准备核对" if direct else f"已暂存第 {batch} 批"
                    self._append("draft",f"{state} · {location}{action}（{len(edits)} 项）")
        except Exception:
            pass

    def close(self):
        with self.lock:
            self.draft = None
            self.closed = True
            if self.notify:
                self.notify()

    def read(self, cursor, live):
        with self.lock:
            seq = self.seq
            current = cursor == [self.id,seq]
            rows = [] if current else list(self.events)
            trimmed = bool(self.events and self.events[0][0]>1)
            running = live and not self.closed
            batch = self.draft[0] if running and self.draft else None
            generating = self.generating if running else ""
        offset = cursor[1] if (isinstance(cursor,list) and len(cursor)==2 and cursor[0]==self.id
                               and type(cursor[1]) is int and 0<=cursor[1]<=seq) else 0
        first = rows[0][0] if rows else 1
        if offset<first-1:
            offset=0
        events = []
        for index,kind,text in rows:
            if index<=offset:
                continue
            if events and kind=="thought" and events[-1][0]==kind:
                events[-1][1].append(text)
            else:
                events.append((kind,[text]))
        return dict(cursor=[self.id,seq],reset=not offset,partial=trimmed,running=running,
                    batch=batch,generating=generating,events=[[kind,"".join(lines)] for kind,lines in events])

    def slide(self, batch, index):
        with self.lock:
            snapshot=self.draft
        if not snapshot or snapshot[0]!=batch or type(index) is not int:
            return {}
        _,doc,pid,edits=snapshot
        if edits is not None:
            from copy import deepcopy
            from deck import apply_edits
            from agent_worker import _restore_layout
            copied=deepcopy(edits)
            _restore_layout(doc,copied)
            doc=apply_edits(doc,doc,copied,authored=True)
        order=doc["order"]
        if index==-1:
            index=order.index(pid) if pid in order else 0
        if not 0<=index<len(order):
            return {}
        page=doc["slides"][order[index]]
        slide={k:page[k] for k in ("title","background","backdrop","pptTile","pptBackground","order") if k in page}
        if len(page["order"])>500:
            return {"skip":True}
        slide["elements"]={}
        for key in page["order"]:
            item=page["elements"][key]
            if item["type"] in ("component","audio","video"):
                item={k:item[k] for k in ("x","y","w","h","type","rotation","opacity","name","poster") if k in item}
            slide["elements"][key]=item
        if len(json.dumps(slide,ensure_ascii=False))>1500000:
            return {"skip":True}
        with self.lock:
            if snapshot is not self.draft:
                return {}
        return dict(index=index,count=len(order),width=doc["width"],height=doc["height"],
                    web=bool(page.get("webPage")),slide=slide)
