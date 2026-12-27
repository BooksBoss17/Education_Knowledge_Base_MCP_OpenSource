"""Explicitly connected, editor-owned chats for native clients with streaming control."""
import json
import secrets
import tempfile
import threading
import time

import agent_activity
import agent_stops
import agent_worker
import client_runtime as runtime
from deck import Conflict, check, uid
import session_link


def _retire(db, deck, link, note):
    """Never automatically repeat a sent request after a crash or disconnect."""
    for row in db.execute("""SELECT id FROM session_messages WHERE link=? AND
                (state IN ('offered','received') OR (state='queued' AND wake='dispatching'))""", (link,)).fetchall():
        db.execute("UPDATE session_messages SET state='needs_input', reply=? WHERE id=?", (note, row["id"]))
        agent_activity.transition(db, deck, row["id"], "needs_input")
    session_link.touch(db, link)


class Manager:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.sessions = {}
        self.closed = threading.Event()

    def connect(self, deck, room, host, link=None):
        session_link.validate_room(room)
        command = runtime.commands().get(host)
        check(command, "未找到支持专用会话的本机客户端")
        endpoint, credential = "private:" + uid(), secrets.token_urlsafe(32)
        with self.lock:
            check(not self.closed.is_set(), "编辑器正在关闭")
            self.sessions = {key:worker for key,worker in self.sessions.items() if worker.is_alive()}
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                check(db.execute("SELECT 1 FROM decks WHERE id=?", (deck,)).fetchone(), "幻灯片不存在")
                session_link.expire(db)
                if link:
                    old = session_link.require_owner(db, deck, room, link)
                    check(old["state"] == "bound" and old["host"] == host and
                          old["wake_endpoint"].startswith("private:"), "请先确认专用会话")
                    check(not agent_stops.online(db, link) and link not in self.sessions, "专用会话仍在运行")
                    _retire(db, deck, link, "上次连接中断，此条没有重发，请检查后再提交。")
                    db.execute("""UPDATE session_links SET wake_endpoint=?,token_hash=?,version=version+1
                                  WHERE id=?""", (endpoint, session_link.digest(credential), link))
                else:
                    check(not session_link.current_link(db, deck, room), "请先断开现有会话或取消配对")
                    link = uid()
                    db.execute("""INSERT INTO session_links(id,deck,room,state,expires,host,label,token_hash,wake_endpoint)
                        VALUES(?,?,?,'bound',0,?,'可页专用会话',?,?)""",
                        (link, deck, room, host, session_link.digest(credential), endpoint))
                db.execute("INSERT OR REPLACE INTO client_private VALUES(?,?,?)", (link, endpoint, time.time()))
            session = Session(self, deck, link, endpoint, credential, command, host)
            self.sessions[link] = session
            session.start()
        return {"link": link}

    def close(self):
        self.closed.set()
        with self.lock:
            workers = list(self.sessions.values())
        deadline = time.monotonic() + 5
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))


class Session(threading.Thread):
    def __init__(self, manager, deck, link, endpoint, credential, command, host):
        super().__init__(daemon=True, name="Keye native client")
        self.store, self.closed = manager.store, manager.closed
        self.deck, self.link, self.endpoint = deck, link, endpoint
        self.credential, self.command = credential, command
        self.driver = {"Codex":runtime.Codex, "WorkBuddy":runtime.WorkBuddy}.get(host, runtime.Streaming)
        self.beat, self.task, self.lease = 0, "", ""
        self.client = None

    def _owns(self, db):
        return db.execute("""SELECT 1 FROM session_links WHERE id=? AND state='bound' AND wake_endpoint=?""",
                          (self.link, self.endpoint)).fetchone()

    def _tick(self, db):
        if self.closed.is_set() or not self._owns(db):
            raise runtime.Offline()
        if time.monotonic() >= self.beat:
            db.execute("UPDATE client_private SET seen=? WHERE link=? AND endpoint=?",
                       (time.time(), self.link, self.endpoint))
            self.beat = time.monotonic() + 4

    def control(self):
        """Only this session can interrupt its single in-flight request."""
        with self.store.db() as db:
            self._tick(db)
            row = agent_stops.pending(db, self.link)
            if not row:
                return False
            if row["task"] != self.task or row["phase"] != "requested":
                raise runtime.Offline()
            lease = uid()
            claim = db.execute("""UPDATE client_stops SET phase='running',lease=?,deadline=?
                WHERE task=? AND phase='requested' AND EXISTS (SELECT 1 FROM client_turns
                WHERE task=? AND link=? AND endpoint=? AND turn=?)""",
                (lease,time.time()+12,self.task,self.task,self.link,self.endpoint,self.task))
            if not claim.rowcount:
                raise runtime.Offline()
            self.lease = lease
            return True

    def next(self):
        with self.store.db() as db:
            self._tick(db)
            if agent_stops.pending(db, self.link):
                return
            query = """SELECT m.id,m.link,l.thread,l.wake_endpoint FROM session_messages m JOIN session_links l
                       ON m.link=l.id WHERE m.link=? AND m.state IN ('queued','offered','received')
                       AND l.state='bound' AND l.wake_endpoint=? ORDER BY m.rowid LIMIT 1"""
            if not db.execute(query, (self.link,self.endpoint)).fetchone():
                return
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            item = db.execute(query, (self.link,self.endpoint)).fetchone()
            if not item or agent_stops.pending(db, self.link):
                return
            claimed = db.execute("""UPDATE session_messages SET wake='dispatching' WHERE id=?
                                  AND state='queued' AND wake='ready'""", (item["id"],))
            if not claimed.rowcount:
                return
            self.task = item["id"]
            agent_stops.bind_turn(db, item, self.task)
            return self.task

    def process(self, cwd):
        msg = session_link.receive(self.store, self.credential, 0)
        if msg.get("feedbackId") != self.task:
            raise runtime.Cancelled("withdrawn")
        session_link.ack(self.store, self.credential, self.task)
        ctx = msg["context"]
        with self.store.db() as db:
            db.execute("UPDATE session_messages SET wake='sent' WHERE id=?", (self.task,))
            doc = self.store.version(db, self.deck, msg["revision"])
        _, _, adaptive, system, initial, content = agent_worker.edit_context(doc, ctx, msg["message"])
        if not self.client:
            self.client = self.driver(self.command, cwd)
        for expansion in (False, True):
            prompt = (system if expansion else initial) + "\n只返回一个 JSON 对象，按本次指令处理，已取消的旧请求不再执行。\n"
            prompt += json.dumps(content, ensure_ascii=False)
            check(len(prompt) <= 2000000, "内容过多，请缩小编辑范围。")
            answer = self.client.ask(prompt, self.control)
            if answer.startswith("```"):
                answer = answer.split("\n",1)[-1].rsplit("```",1)[0]
            data = json.loads(answer)
            check(isinstance(data, dict), "客户端未返回编辑结果")
            if not expansion and adaptive and data.get("needsDeck") is True:
                del content["page"], content["pages"]
                content["deck"] = agent_worker._model_deck(doc)
                continue
            edits = data["edits"]
            boundary = {**ctx, "scope":"page"} if adaptive and not expansion else ctx
            agent_worker.check_reply_scope(boundary, edits)
            agent_worker._restore_layout(doc, edits)
            return session_link.reply(self.store, self.credential, self.task, data["reply"],
                                      edits=edits, base=msg["revision"])

    def run(self):
        error = "专用会话已关闭，此条没有重发，请检查后重新提交。"
        try:
            with tempfile.TemporaryDirectory(dir=self.store.path.parent, ignore_cleanup_errors=True) as cwd:
                try:
                    while not self.closed.is_set():
                        if not self.next():
                            self.closed.wait(.18)
                            continue
                        self.lease = ""
                        outcome = "ended"
                        try:
                            self.process(cwd)
                        except runtime.Cancelled as exc:
                            outcome = exc.outcome
                            if self.client and self.client.closed.is_set():
                                self.client = None
                        except (Conflict, KeyError, ValueError, TypeError, AttributeError):
                            try:
                                session_link.reply(self.store, self.credential, self.task,
                                    "已停止写入。请检查编辑范围、当前版本或客户端返回的格式后重试。", "needs_input")
                            except (Conflict, ValueError):
                                pass
                        # A stop can race a natural completion or the review period.
                        if self.lease or self.control():
                            agent_stops.receipt(self.store, self.task, self.lease, outcome)
                finally:
                    if self.client:
                        self.client.close()
        except Exception as exc:
            if not self.closed.is_set():
                if isinstance(exc, OSError) and not self.client:
                    reason="未能启动本机客户端，请检查安装和运行权限。"
                elif isinstance(exc, runtime.Offline):
                    reason="本机客户端没有返回有效结果，请检查该客户端的登录和模型设置。"
                else:
                    reason="处理留言时发生异常。"
                error = "专用会话中断。"+reason+"请在可页重新连接后再提交。原聊天未绑定。"
        finally:
            if self.lease:
                agent_stops.receipt(self.store, self.task, self.lease, "offline")
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if self._owns(db):
                    db.execute("UPDATE client_private SET seen=0 WHERE link=?", (self.link,))
                    _retire(db, self.deck, self.link, error)
