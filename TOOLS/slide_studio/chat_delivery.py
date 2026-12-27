"""Directed notifications and bounded, client-initiated receipt in an existing chat.

A pairing is not evidence of a live receiver. A pending receive is a unique
lease. It can expire or be withdrawn without revoking the chat credential.
"""
import time

import claude_watch

from deck import Conflict, check, uid

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_delivery(
 link TEXT PRIMARY KEY, policy TEXT NOT NULL, expected TEXT NOT NULL DEFAULT '',
 reason TEXT NOT NULL DEFAULT '', waiter TEXT NOT NULL DEFAULT '',
 deadline REAL NOT NULL DEFAULT 0, refreshed REAL NOT NULL DEFAULT 0,
 max_wait INTEGER NOT NULL DEFAULT 45
);
-- One bounded diagnostic per queued notification. No credentials, paths or chat content.
CREATE TABLE IF NOT EXISTS chat_notices(
 task TEXT PRIMARY KEY REFERENCES session_messages(id) ON DELETE CASCADE,
 failures INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL, updated REAL NOT NULL
);
-- A foreground search is single-use even after the rolling diagnostics expire.
CREATE TABLE IF NOT EXISTS chat_notice_refresh(
 task TEXT PRIMARY KEY REFERENCES session_messages(id) ON DELETE CASCADE
);
CREATE TRIGGER IF NOT EXISTS done_notice_refresh AFTER UPDATE OF state ON session_messages
 WHEN NEW.state NOT IN ('queued','offered','received','scheduled') BEGIN
 DELETE FROM chat_notice_refresh WHERE task=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS drop_notice_refresh AFTER DELETE ON session_messages BEGIN
 DELETE FROM chat_notice_refresh WHERE task=OLD.id;
END;
-- Preserve recent handoffs independently from the replaceable scheduling row.
-- No message text, credentials, titles, window handles or third-party error strings.
CREATE TABLE IF NOT EXISTS chat_notice_attempts(
 seq INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES session_messages(id) ON DELETE CASCADE,
 started REAL NOT NULL, finished REAL, stage TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS notice_attempt_task ON chat_notice_attempts(task,seq);
CREATE TRIGGER IF NOT EXISTS drop_notice_attempts AFTER DELETE ON session_messages BEGIN
 DELETE FROM chat_notice_attempts WHERE task=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS drop_chat_notice AFTER DELETE ON session_messages BEGIN
 DELETE FROM chat_notices WHERE task=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS drop_chat_delivery AFTER DELETE ON session_links BEGIN
 DELETE FROM chat_delivery WHERE link=OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS retire_chat_delivery AFTER UPDATE OF state ON session_links
 WHEN NEW.state IN ('expired','revoked') BEGIN
 DELETE FROM chat_delivery WHERE link=NEW.id;
END;
"""
# The standard tool contract is unchanged. Only a managed Codex service with
# its own verified, longer tool deadline can advertise the extended range.
STANDARD = 45
EXTENDED = 600
MAX_WAIT = STANDARD
STALE = 8
HANDOFF = 12
NOTICE_LIMIT = 4
# Only proven pre-input failures of a WorkBuddy window enter low-frequency recovery.
RECOVERY_MIN = 6
NOTICE_GRACE = 30
RECEIPT_CHECK = 60
BUSY = "本会话已有接收请求，请等待它完成，不要重复取件。"
DISPLAY = (
    "请在原聊天的用户可见回复中简述本次提问，完整展示本条答复，保留段落、列表、公式及必要说明。"
    "仅问建议时不改稿。不要仅报告已回传，不显示凭据、工具参数或内部日志。"
)
TIMEOUT_NOTE = (
    "本次等候结束，停止取件，不要循环调用。若本轮已有答复，请在最终回复保留各条答复全文，"
    "不要只给状态摘要。再次需要接收时，用户可说「继续接收可页留言」。"
)


def get(db, link):
    return db.execute("SELECT * FROM chat_delivery WHERE link=?", (link,)).fetchone()


def request(db, link):
    import codex_notify
    db.execute("""INSERT INTO chat_delivery(link,policy,expected,reason)
                  VALUES(?,'auto',?,'checking')""", (link, codex_notify.endpoint()))


def verify_in_editor(store):
    """Only the editor that issued the code may have the local transport settings.
    Never copy socket paths or service addresses into the database or client text.
    """
    import codex_notify
    query="""SELECT l.id,l.thread,l.proof_hash FROM chat_delivery d JOIN session_links l ON l.id=d.link
        WHERE d.reason='editor' AND d.policy='auto' AND d.expected=? AND d.deadline>?
        AND l.state='bound' AND l.host='Codex' AND l.wake_endpoint='' LIMIT 1"""
    route=codex_notify.endpoint()
    with store.db() as db:
        if not db.execute(query,(route,time.time())).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        row=db.execute(query,(route,time.time())).fetchone()
        if not row:
            return
        db.execute("UPDATE chat_delivery SET reason='verifying' WHERE link=?",(row["id"],))
    negotiate(store,row["id"],row["thread"],row["proof_hash"],editor=True)


def wait_for_editor(store,link):
    import session_link
    until=time.monotonic()+11
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE chat_delivery SET reason='editor',max_wait=?,deadline=?
                      WHERE link=? AND policy='auto' AND reason='checking'""",(MAX_WAIT,time.time()+11,link))
        session_link.touch(db,link)
    while time.monotonic()<until:
        with store.db() as db:
            row=get(db,link)
            if not row or row["reason"] not in ("editor","verifying"):
                return bool(row and row["reason"]=="verified")
        time.sleep(.10)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE chat_delivery SET reason='unavailable',deadline=0
                    WHERE link=? AND reason IN ('editor','verifying')""",(link,))
        session_link.touch(db,link)
        row=get(db,link)
        return bool(row and row["reason"]=="verified")


def negotiate(store, link, thread, proof, *, editor=False):
    """Check the original thread without a model turn or an open write lock."""
    import codex_notify
    import re
    import session_link
    route = codex_notify.endpoint()
    if not editor:
        with store.db() as db:
            policy=get(db,link)
        if policy and policy["expected"]!=route:
            return wait_for_editor(store,link)
    result = "no_thread"
    if re.fullmatch(r"[0-9a-fA-F-]{36}", thread):
        try:
            result = codex_notify.invoke("verify",thread,proof)
        except (ValueError, OSError, RuntimeError):
            result = "unavailable"
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = get(db,link)
        if not row or row["policy"] != "auto" or row["reason"] != ("verifying" if editor else "checking"):
            return False
        if route != row["expected"] or (editor and row["deadline"]<time.time()):
            result = "unavailable"
        if result == "verified" and not row["waiter"]:
            change=db.execute("""UPDATE session_links SET wake_endpoint=?
                   WHERE id=? AND thread=? AND proof_hash=? AND state='bound' AND host='Codex'
                     AND wake_endpoint=''""", (route,link,thread,proof))
            if change.rowcount != 1:
                result = "unavailable"
        else:
            result = result if result in ("no_thread","no_proof","not_loaded") else "unavailable"
        db.execute("UPDATE chat_delivery SET reason=?,max_wait=?,deadline=? WHERE link=?",
                   (result,row["max_wait"] if editor else MAX_WAIT,
                    0 if result=="verified" else time.time()+HANDOFF,link))
        session_link.touch(db,link)
        return result == "verified"


def live(row):
    now=time.time()
    return bool(row and row["waiter"] and row["deadline"] > now and
                now - STALE < row["refreshed"] <= now + 1)


def begin_handoff(db, link):
    # The agent can receive the first request in the same turn as the pairing.
    # Reserve a short interval before a fallback notifier may take the head.
    db.execute("""INSERT INTO chat_delivery(link,policy,reason,deadline)
                  VALUES(?,'bridge','starting',?)""",(link,time.time()+HANDOFF))


def notice(db, binding):
    """Expose delivery of this binding's queued head only, never a prior room."""
    item=db.execute("""SELECT m.id,m.state,m.wake,r.updated AS enqueued,t.started,
                   n.stage,n.updated,n.failures FROM session_messages m
                   LEFT JOIN agent_runs r ON r.deck=? AND r.id=m.id
                   LEFT JOIN client_turns t ON t.link=m.link AND t.task=m.id
                   LEFT JOIN chat_notices n ON n.task=m.id
                   WHERE m.link=? AND m.state IN ('queued','offered','received')
                   ORDER BY m.rowid LIMIT 1""",(binding["deck"],binding["id"])).fetchone()
    if not item or item["state"]!="queued":
        return {}
    wake=item["wake"]
    elapsed=time.time()-(item["updated"] or item["started"] or item["enqueued"] or 0)
    if (wake=="sent" and binding["host"]=="WorkBuddy" and
        (item["stage"]=="checking_receipt" or (item["stage"]=="sent" and elapsed>=NOTICE_GRACE))):
        reason="checking_receipt"
    elif wake=="uncertain":
        reason="uncertain"
    elif (item["failures"] or 0)>=NOTICE_LIMIT and wake=="unavailable":
        reason="unavailable"
    elif wake in ("sent","dispatching","ready","unavailable") and elapsed>=NOTICE_GRACE:
        reason="delayed"
    elif wake=="unavailable":
        reason="retrying"
    else:
        reason=wake
    value={"reason":reason,"task":item["id"]}
    if reason=="unavailable" and binding["host"]=="WorkBuddy" and binding["wake_endpoint"]=="workbuddy:window":
        value["autoRetry"]=True
    if item["stage"]:
        value["stage"]=item["stage"]
    return value


def describe(db, binding):
    endpoint=binding["wake_endpoint"]
    if endpoint.startswith("private:"):
        return {"mode":"private"}
    row=get(db,binding["id"])
    if row and row["policy"]=="bridge" and (not endpoint or endpoint=="workbuddy:window"):
        if live(row):
            return {"mode":"listening","until":row["deadline"],"seconds":row["max_wait"]}
        if row["reason"] in ("starting","resuming") and row["deadline"]>time.time():
            return {"mode":"starting","reason":row["reason"]}
    if endpoint:
        if binding["host"]=="Codex":
            import codex_notify
            if endpoint!=codex_notify.endpoint():
                return {"mode":"manual","reason":"unavailable"}
        return {"mode":"notify",**notice(db,binding)}
    if not row:
        return {"mode":"manual"}
    if row["policy"]=="watch":
        return claude_watch.status(row)
    if live(row):
        return {"mode":"listening","until":row["deadline"],"seconds":row["max_wait"]}
    if row["policy"]=="once":
        if binding["host"]=="Claude Code" and not row["reason"]:
            # Authorization or Monitor startup can outlive the first 45s.
            return {"mode":"manual","reason":"awaiting_monitor"}
        return {"mode":"manual"}
    if row["policy"]=="auto":
        reason=row["reason"]
        if reason in ("no_thread","no_proof","not_loaded","unavailable") and row["deadline"]>time.time():
            return {"mode":"starting","reason":"starting"}
        if reason=="resuming" and row["deadline"]<=time.time():
            reason="ended"
        if reason in ("checking","editor","verifying"):
            reason="checking" if row["deadline"]>time.time() else "unavailable"
        return {"mode":"waiting","reason":reason,"seconds":row["max_wait"]}
    return {"mode":"manual","reason":"paused","seconds":row["max_wait"]}


def set_policy(store,deck,room,link,enabled):
    import session_link
    import agent_stops
    check(type(enabled) is bool, "接收开关无效")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        binding=session_link.require_owner(db,deck,room,link)
        if binding["host"]=="Claude Code" and binding["state"]=="bound" and not binding["wake_endpoint"]:
            if enabled:
                db.execute("""UPDATE chat_delivery SET policy='once',reason='ready'
                           WHERE link=? AND policy='paused'""",(link,))
            else:
                db.execute("""UPDATE chat_delivery SET policy='paused',reason='paused',expected='',
                           waiter='',deadline=0,refreshed=0 WHERE link=?""",(link,))
            session_link.touch(db,link)
            return {}
        check(binding["host"]=="Codex" and binding["state"]=="bound" and not binding["wake_endpoint"],
              "请先确认当前 Codex 原聊天的通知方式")
        old=get(db,link)
        if enabled:
            check(not agent_stops.pending(db,link),"请先核对旧回合的停止状态")
            if old and old["policy"]=="auto":
                return {}
        db.execute("""INSERT INTO chat_delivery(link,policy,reason) VALUES(?,?,?)
                    ON CONFLICT(link) DO UPDATE SET policy=excluded.policy,reason=excluded.reason,
                    waiter='',deadline=0,refreshed=0""",
                    (link,"auto" if enabled else "paused","ready" if enabled else "paused"))
        session_link.touch(db,link)
    return {}


def wait_instructions(seconds):
    return ("先在本聊天显示本次结果，然后使用原 credential 调用 studio_session_receive，timeout="+str(seconds)+
            "，等下一条留言。等候期间不反复调用模型。仅在收到 message 并回复后再次等候。"
            "收到 timeout、cancelled、interrupted 或出错时立即结束等候，不要重试。"
            "若结束时有多条答复，在最终回复按提问顺序保留各条正文，不要仅报告完成。")


MONITOR = (
    "仅在本聊天保管 credential。请用本聊天的 Monitor 工具启动返回的 monitor 参数（可用 ToolSearch 查找）。"
    "原样使用 command、timeout_ms、description，不添加凭据或留言。按客户端正常授权，不用前台命令、后台 Bash 或轮询替代。"
    "启动成功后告知用户，结束本轮并保留 Monitor。已排队的留言也由此接收。此后本任务输出 KEYE_MESSAGE 及对应编号时，"
    "按最初配对约定用该编号的 credential 调用 studio_session_receive（timeout=0）。"
    "只有收到 message 才确认并回复，同一 feedbackId 不重复处理。其他状态结束。仅收到该任务的 KEYE_RENEW 时用同一参数续开一次。"
    "工具不可用、被拒绝、断开或用户叫停时不重启，也不更改权限。"
)


def window_marker(link_id):
    # Public, binding-specific receipt. Do not reuse the secret code or the short UI label.
    return link_id[:6].upper()+"-"+link_id[6:16].upper()


def window_receipt(link_id):
    # WorkBuddy virtualizes the conversation. Keep a proof within the latest
    # visible answer, including when the agent summarizes after a receive timeout.
    return ("在原聊天最新回复末尾单独保留一行「可页已配对 #"+window_marker(link_id)+
            "」。早先显示过也要保留在最新回复，便于长对话自动接收。只在原聊天显示，不写入文稿或回传正文。")


def pair_result(auto,notify,*,claude=False,monitor=None,bridge="",link_id=""):
    if bridge:
        first=("先在原聊天显示配对编号，告诉用户可以直接在可页留言。"
               "在本轮立即用本次 credential 调用 studio_session_receive（timeout=45）等候首条留言，"
               "无需用户再发领取提示。只处理 status=message，先确认再回复。"
               "超时、取消、打断或出错即结束，勿轮询或重新配对。")
        if bridge=="WorkBuddy" and link_id:
            first=("在原聊天单独一行显示「可页已配对 #"+window_marker(link_id)+"」，"+first.removeprefix("先在原聊天显示配对编号，"))
        if bridge=="DSH":
            first=("仅在本聊天保管 credential。先用该凭据调用 keye_enable_delivery。成功后报告配对编号并结束本轮，"
                   "由插件通知取件，不并行等候。仅当本聊天没有该插件时才按下列方式操作。"+first)
        return {"delivery":"receive","waitSeconds":STANDARD,"next":first+DISPLAY}
    if claude:
        return {"delivery":"receive","waitSeconds":STANDARD,"monitor":monitor,
                "next":MONITOR+" 启动成功后只等事件，勿另开接收。仅在缺少 Monitor 时，告知用户只能限时接收，"
                f"并调用 studio_session_receive（timeout={STANDARD}），超时即结束。"+DISPLAY}
    if notify:
        return {"delivery":"notify","next":"原聊天通知通道已核对。保管凭据，告知用户后结束本轮，收到通知再领取。"+DISPLAY}
    if auto:
        return {"delivery":"receive","waitSeconds":MAX_WAIT,
                "next":"仅将凭据留在当前聊天。这里没有后台唤醒。说明限时接收方式。"+wait_instructions(MAX_WAIT)+DISPLAY}
    return {"delivery":"mcp_wait","next":"仅在本聊天保管凭据。先告知配对结果并结束本轮，收到提醒时领取、确认并回写。"+DISPLAY}


def reply_hint(db,binding,queued):
    if binding["wake_endpoint"].startswith("private:"):
        return ""
    following=""
    row=get(db,binding["id"])
    if not row and binding["host"]=="WorkBuddy" and binding["wake_endpoint"]=="workbuddy:window":
        # Upgrade an existing binding only after its original client really answered.
        begin_handoff(db,binding["id"])
        row=get(db,binding["id"])
    if row and row["policy"]=="bridge" and binding["wake_endpoint"] in ("","workbuddy:window"):
        # Never let the window compete with a receive being opened after a reply.
        following=wait_instructions(STANDARD)
        if binding["host"]=="WorkBuddy":
            following=window_receipt(binding["id"])+following
        db.execute("""UPDATE chat_delivery SET reason='resuming',deadline=?
                      WHERE link=? AND waiter=''""",(time.time()+HANDOFF,binding["id"]))
    elif not binding["wake_endpoint"]:
        if row and row["policy"]=="auto":
            following=wait_instructions(MAX_WAIT)
            # The answer is already stored. The agent may still be presenting
            # it before issuing the next receive. Do not signal "online" yet.
            db.execute("""UPDATE chat_delivery SET reason='resuming',deadline=?,max_wait=?
                      WHERE link=? AND policy='auto' AND waiter=''""",
                       (time.time()+10,MAX_WAIT,binding["id"]))
        elif row and row["policy"]=="watch" and claude_watch.active(row,time.time()):
            following="保留原 Monitor，展示答复后结束本轮。后续留言由原 Monitor 提醒，不再主动取件。"
        elif queued and (not row or row["policy"] in ("once","watch")):
            following="有排队消息。展示答复后使用原凭据调用 studio_session_receive（timeout=0）。"
        elif row and row["policy"]=="once" and binding["host"]=="Claude Code":
            following=wait_instructions(STANDARD)
    if not following and queued and binding["wake_endpoint"]:
        following="展示答复后结束本轮，等待下一次通知。"
    return DISPLAY+following


class Wait:
    def __init__(self,store,timeout,stop):
        self.store=store
        self.timeout=timeout
        self.stop=stop
        self.key=None
        self.link=None
        self.next_beat=0
        self.window=False

    def open(self,db,binding):
        if not self.timeout:
            return True
        row=get(db,binding["id"]) if binding["wake_endpoint"] in ("","workbuddy:window") else None
        if not row and binding["host"]=="WorkBuddy" and binding["wake_endpoint"]=="workbuddy:window":
            begin_handoff(db,binding["id"])
            row=get(db,binding["id"])
        self.window=binding["host"]=="WorkBuddy" and binding["wake_endpoint"]=="workbuddy:window"
        if row and row["policy"]=="paused":
            return False
        if not row or row["policy"]!="auto":
            check(self.timeout<=STANDARD,"本会话未启用延长接收")
            if not row or row["policy"] not in ("once","bridge"):
                return True
        if live(row):
            raise Conflict(BUSY)
        import session_link
        self.key,self.link=uid(),binding["id"]
        now=time.time()
        db.execute("""UPDATE chat_delivery SET waiter=?,deadline=?,refreshed=?,max_wait=?,reason='waiting'
                  WHERE link=?""",(self.key,now+self.timeout,now,MAX_WAIT if row["policy"]=="auto" else self.timeout,self.link))
        self.next_beat=time.monotonic()+2
        session_link.touch(db,self.link)
        return True

    def valid(self,db,binding,*,claim=False):
        if self.stop is not None and self.stop.is_set():
            return False
        if not self.key:
            if binding["host"] in ("Codex","Claude Code","DSH","WorkBuddy"):
                row=get(db,binding["id"])
                if self.timeout and row and row["policy"]=="paused":
                    return False
                if claim and live(row):
                    raise Conflict(BUSY)
            return True
        row=get(db,self.link)
        if (not row or binding["id"]!=self.link or
                (binding["wake_endpoint"] and not (row["policy"]=="bridge" and binding["wake_endpoint"]=="workbuddy:window")) or
                row["waiter"]!=self.key or not live(row)):
            return False
        if not claim and time.monotonic()>=self.next_beat:
            changed=db.execute("""UPDATE chat_delivery SET refreshed=? WHERE link=? AND waiter=?""",
                               (time.time(),self.link,self.key))
            self.next_beat=time.monotonic()+2
            if not changed.rowcount:
                return False
        return True

    def end(self,db,reason):
        if not self.key:
            return
        import session_link
        gone=db.execute("""UPDATE chat_delivery SET waiter='',deadline=0,refreshed=0,reason=?
                 WHERE link=? AND waiter=?""",(reason,self.link,self.key))
        if gone.rowcount:
            session_link.touch(db,self.link)
        self.key=None
