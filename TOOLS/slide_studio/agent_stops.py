"""Durable handoff between cancelling a slide job and stopping its client turn.

The replacement stays scheduled until the matching driver reports an end, or
the user explicitly confirms a manual stop. No external I/O under a DB lock.
"""
import time

from deck import Conflict, check, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS client_private(
 link TEXT PRIMARY KEY, endpoint TEXT NOT NULL, seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS client_turns(
 task TEXT PRIMARY KEY, link TEXT NOT NULL, thread TEXT NOT NULL, endpoint TEXT NOT NULL,
 turn TEXT NOT NULL DEFAULT '', started REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS client_stops(
 task TEXT PRIMARY KEY, link TEXT NOT NULL, host TEXT NOT NULL, priority TEXT NOT NULL,
 phase TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', lease TEXT NOT NULL DEFAULT '',
 deadline REAL NOT NULL, updated REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_stop_per_link ON client_stops(link)
 WHERE phase IN ('requested','running','receipt','manual');
CREATE INDEX IF NOT EXISTS stop_worker ON client_stops(phase,deadline);
CREATE INDEX IF NOT EXISTS stop_history ON client_stops(link,updated DESC);
CREATE TRIGGER IF NOT EXISTS drop_client_controls AFTER DELETE ON session_links BEGIN
 DELETE FROM client_private WHERE link=OLD.id;
 DELETE FROM client_turns WHERE link=OLD.id;
 DELETE FROM client_stops WHERE link=OLD.id;
END;
"""
OPEN = "phase IN ('requested','running','receipt','manual')"
CLIENTS = ("Codex", "WorkBuddy", "DSH", "Claude Code")
REASONS = {
    "unavailable": "无法连接到原客户端，请打开已绑定的聊天后重试。",
    "manual": "这个聊天没有可验证的停止通道，请在客户端停止旧任务。",
    "mismatch": "当前回合与原任务不符，已保留新消息，未操作其他回合。",
    "observe_idle": "请让原聊天保持打开，输入框留空。确认空闲后会自动继续。",
    "observe_minimized": "WorkBuddy 已最小化。请还原原聊天，确认空闲后会自动继续，无需重发。",
    "idle_unknown": "未能确认原聊天空闲。请打开原聊天后重新检查，或在确认旧任务结束后手动继续。",
    "timeout": "还没有收到停止确认，请检查客户端。",
    "uncertain": "无法确认旧回合是否已结束，请检查客户端。",
    "offline": "专用会话连接已中断，请检查客户端或重新连接。",
}


def online(db, link):
    return bool(db.execute("""SELECT 1 FROM client_private WHERE link=? AND seen>?""",
                           (link, time.time() - 30)).fetchone())


def pending(db, link):
    return db.execute(f"SELECT * FROM client_stops WHERE link=? AND {OPEN}", (link,)).fetchone()


def public(db, link):
    row = db.execute("""SELECT * FROM client_stops WHERE link=? ORDER BY updated DESC,rowid DESC LIMIT 1""",
                     (link,)).fetchone()
    if not row:
        return None
    phase = row["phase"]
    blocked = phase in ("requested", "running", "receipt", "manual")
    if not blocked and time.time() - row["updated"] > 15:
        return None
    return dict(task=row["task"], host=row["host"], priority=row["priority"], phase=phase,
                blocked=blocked, retry=row["reason"] not in ("manual", "offline"),
                checkingIdle=row["reason"] in ("observe_idle","observe_minimized"),
                checkOnly=row["reason"] in ("observe_idle","observe_minimized","idle_unknown"),
                reason=REASONS.get(row["reason"], ""))


def needs_stop(db, link, task):
    """A notification in flight may already have started the turn, even before ack."""
    m = db.execute("""SELECT l.host,m.state,m.wake FROM session_messages m JOIN session_links l
                      ON m.link=l.id WHERE m.link=? AND m.id=? AND l.state='bound'""", (link, task)).fetchone()
    return bool(m and m["host"] in CLIENTS and (m["state"] in ("offered", "received")
                or m["wake"] in ("dispatching", "sent", "uncertain")))


def bind_turn(db, item, turn=""):
    db.execute("""INSERT OR REPLACE INTO client_turns(task,link,thread,endpoint,turn,started)
                  VALUES(?,?,?,?,?,?)""", (item["id"], item["link"], item["thread"],
                                           item["wake_endpoint"], turn, time.time()))


def begin(db, link, task, priority=""):
    if not needs_stop(db, link, task):
        return
    check(not pending(db, link), "正在等待客户端停止上一条任务")
    row = db.execute("SELECT host,wake_endpoint FROM session_links WHERE id=?", (link,)).fetchone()
    now = time.time()
    auto = bool(row["wake_endpoint"])
    sending = db.execute("""SELECT 1 FROM session_messages WHERE link=? AND id=?
                            AND state='queued' AND wake='dispatching'""", (link, task)).fetchone()
    reason = "manual" if not auto else "sending" if sending else ""
    db.execute("""INSERT INTO client_stops(task,link,host,priority,phase,reason,deadline,updated)
                  VALUES(?,?,?,?,?,?,?,?)""", (task, link, row["host"], priority,
                   "requested" if auto else "manual", reason, now + 18, now))


def abandon(db, link):
    db.execute(f"UPDATE client_stops SET phase='abandoned',lease='',updated=? WHERE link=? AND {OPEN}",
               (time.time(), link))


def _finish(db, row, phase):
    import agent_inbox
    import session_link
    check(phase in ("interrupted", "ended", "confirmed", "withdrawn"), "无效的停止回执")
    binding = db.execute("SELECT deck FROM session_links WHERE id=? AND state='bound'", (row["link"],)).fetchone()
    if not binding:
        abandon(db, row["link"])
        return
    db.execute("UPDATE client_stops SET phase=?,lease='',reason='',updated=? WHERE task=?",
               (phase, time.time(), row["task"]))
    note = {"interrupted":"客户端已停止旧任务", "ended":"旧回合已结束",
            "confirmed":"已手动确认停止", "withdrawn":"已撤回未送达的留言"}[phase]
    db.execute("UPDATE session_messages SET reply=? WHERE link=? AND id=? AND state='cancelled'",
               (note, row["link"], row["task"]))
    agent_inbox._drain(db, binding["deck"], "session:" + row["link"], priority=row["priority"])
    session_link.touch(db, row["link"])


def resolve(store, deck, room, link, task, action):
    """Require the owner of this exact, still-blocked item. Never confirm a racing stop."""
    import session_link
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        session_link.require_owner(db, deck, room, link)
        row = pending(db, link)
        if not row or row["task"] != task or row["phase"] != "manual":
            raise Conflict("停止状态已经变化，请刷新后确认")
        if action == "confirm":
            _finish(db, row, "confirmed")
        else:
            check(action == "retry", "无效的停止操作")
            check(store.workspace_options(connection=db)["allowAgentInterrupt"], "已在设置中关闭打断")
            now = time.time()
            db.execute("""UPDATE client_stops SET phase='requested',reason='',lease='',updated=?,deadline=?
                          WHERE task=?""", (now, now + 18, task))
            session_link.touch(db, link)
    return {}


def receipt(store, task, lease, result):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM client_stops WHERE task=? AND phase='running' AND lease=?",
                         (task, lease)).fetchone()
        if not row:
            return
        if result in ("interrupted", "ended", "withdrawn"):
            _finish(db, row, result)
        else:
            reason = result if result in REASONS else "uncertain"
            now=time.time()
            db.execute("""UPDATE client_stops SET phase='manual',lease='',reason=?,updated=?,deadline=?
                          WHERE task=?""", (reason, now, now, task))


def _claim(store):
    now = time.time()
    # DSH and private sessions take their own leases in their owning processes.
    query = """SELECT s.*,l.thread,l.wake_endpoint,l.proof_hash,l.label,m.wake,
          t.thread AS origin,t.endpoint,t.turn,t.started FROM client_stops s
          JOIN session_links l ON l.id=s.link JOIN session_messages m ON m.id=s.task AND m.link=s.link
          LEFT JOIN client_turns t ON t.task=s.task AND t.link=s.link
          WHERE l.state='bound' AND (s.phase='receipt' OR
            (s.phase IN ('requested','running') AND s.deadline<=?) OR
            (s.phase='requested' AND s.reason='sending' AND m.wake IN ('busy','unavailable')) OR
            (s.phase='requested' AND l.wake_endpoint NOT LIKE 'private:%'
             AND l.wake_endpoint NOT LIKE 'dsh:%' AND m.wake!='dispatching'))
          ORDER BY s.updated LIMIT 1"""
    with store.db() as db:
        if not db.execute(query, (now,)).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(query, (time.time(),)).fetchone()
        if not row:
            return
        if row["phase"] == "requested" and row["reason"] == "sending" and row["wake"] in ("busy","unavailable"):
            # The client refused to start the notification while the user was cancelling.
            # Never target its unrelated running turn.
            _finish(db, row, "withdrawn")
            return
        if row["phase"] == "receipt" and row["reason"] in ("interrupted", "ended"):
            _finish(db, row, row["reason"])
            return
        if row["deadline"] <= time.time() or row["phase"] == "receipt":
            db.execute("UPDATE client_stops SET phase='manual',lease='',reason='timeout',updated=? WHERE task=?",
                       (time.time(), row["task"]))
            return
        lease = uid()
        db.execute("UPDATE client_stops SET phase='running',lease=?,deadline=? WHERE task=?",
                   (lease, time.time()+15, row["task"]))
        return dict(row, lease=lease)


# The WorkBuddy pairing protocol allows thread to be empty. In that case
# never target a stop button. Recover legacy mismatch rows only if the
# binding, cancelled task and originating window driver still agree.
_OBSERVE = """SELECT s.*,l.proof_hash,m.wake FROM client_stops s
    JOIN session_links l ON l.id=s.link AND l.host=s.host
    JOIN session_messages m ON m.id=s.task AND m.link=s.link
    LEFT JOIN client_turns t ON t.task=s.task
    WHERE s.host='WorkBuddy' AND s.phase='manual' AND s.reason IN ('observe_idle','observe_minimized','mismatch')
    AND l.state='bound' AND l.thread='' AND l.wake_endpoint='workbuddy:window'
    AND m.state='cancelled' AND (t.task IS NULL OR
        (t.link=s.link AND t.thread=l.thread AND t.endpoint=l.wake_endpoint))
    AND EXISTS (SELECT 1 FROM session_messages q WHERE q.link=s.link AND q.state='scheduled')"""


def _observe_idle(store):
    import chat_delivery
    import codex_notify
    import session_link
    due = _OBSERVE + " AND s.deadline<=? ORDER BY s.deadline LIMIT 1"
    with store.db() as db:
        if not db.execute(due, (time.time(),)).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        row = db.execute(due, (now,)).fetchone()
        if not row:
            return
        age = now - row["updated"]
        if not 0 <= age < 900:
            db.execute("UPDATE client_stops SET reason='idle_unknown',lease='' WHERE task=?", (row["task"],))
            session_link.touch(db,row["link"])
            return
        lease = uid()
        db.execute("""UPDATE client_stops SET reason=CASE WHEN reason='mismatch' THEN 'observe_idle' ELSE reason END,
                      lease=?,deadline=? WHERE task=?""",
                   (lease,now+15,row["task"]))
        if row["reason"]=="mismatch":
            session_link.touch(db,row["link"])

    # Never send or change focus from a probe. The regular delivery path
    # revalidates the destination, draft and queue before it can type.
    proofs = [session_link.digest(chat_delivery.window_marker(row["link"]))]
    if row["wake"]=="sent":
        proofs.append(session_link.digest(row["task"]))
    if row["proof_hash"]:
        proofs.append(row["proof_hash"])
    result = codex_notify.workbuddy("idle", ",".join(proofs), row["task"])
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        current = db.execute(_OBSERVE + " AND s.task=? AND s.link=? AND s.lease=? AND s.deadline>?",
                             (row["task"],row["link"],lease,now)).fetchone()
        if not current or current["proof_hash"]!=row["proof_hash"]:
            return
        if result=="idle":
            _finish(db,current,"ended")
        else:
            delay = 3 if age<30 else 8 if age<120 else 20
            reason="observe_minimized" if result=="window_minimized" else "observe_idle"
            db.execute("UPDATE client_stops SET reason=?,lease='',deadline=? WHERE task=?", (reason,now+delay,row["task"]))
            if reason!=current["reason"]:
                session_link.touch(db,current["link"])


def dispatch_one(store):
    import codex_notify
    row = _claim(store)
    if not row:
        return _observe_idle(store)
    result = "manual"
    try:
        endpoint = row["wake_endpoint"]
        if (row["host"]=="WorkBuddy" and endpoint=="workbuddy:window" and not row["thread"]
                and (row["origin"] is None or (row["origin"]=="" and row["endpoint"]==endpoint))):
            result = "observe_idle"
        elif row["origin"] != row["thread"] or row["endpoint"] != endpoint:
            result = "mismatch"
        elif row["host"] == "Codex" and endpoint == codex_notify.endpoint() and row["turn"]:
            result = codex_notify.invoke("stop", row["thread"], task=row["task"], turn=row["turn"])
        elif row["host"] == "WorkBuddy" and endpoint == "workbuddy:window":
            result = codex_notify.stop_workbuddy(store, row)
    except Exception:
        result = "uncertain"
    receipt(store, row["task"], row["lease"], result)


def watch(store, stop, incoming):
    while not stop.is_set():
        incoming.wait(.55)
        incoming.clear()
        if stop.is_set():
            return
        try:
            dispatch_one(store)
        except Exception:
            # A locked library or a crashed owner cannot release a replacement.
            # The persisted deadline recovers an abandoned lease.
            if stop.wait(1):
                return
