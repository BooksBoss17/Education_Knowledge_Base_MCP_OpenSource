"""Editor message scheduling. Keep the actual text and attachments in the
existing inboxes. Only the head of a channel can be received by a worker.
All changes to a queue and the task it interrupts share a write transaction.
"""
import json
import time

import agent_activity as activity
import session_link
import agent_stops
from deck import Conflict, check, uid


def destination(db, deck, room, profile=""):
    if profile:
        return "api:" + profile
    link = session_link.current_link(db, deck, room)
    if link and link["state"] == "bound":
        return "session:" + link["id"]
    return "feedback"


def _messages(db, deck, channel):
    if channel.startswith("session:"):
        return db.execute("""SELECT id,state,context,substr(message,1,180) summary
            FROM session_messages WHERE link=? AND state IN ('queued','offered','received','scheduled')
            ORDER BY rowid""", (channel[8:],)).fetchall()
    profile = channel[4:] if channel.startswith("api:") else ""
    return db.execute("""SELECT id,state,context,substr(message,1,180) summary FROM feedback
        WHERE deck=? AND state IN ('pending','scheduled')
        AND coalesce(json_extract(context,'$.apiProfile'),'')=? ORDER BY rowid""",
        (deck, profile)).fetchall()


def _head(db, deck, channel, messages):
    first = next((m["id"] for m in messages if m["state"] != "scheduled"), None)
    if first or channel != "feedback":
        return first
    # Standalone MCP clients can read the next request from studio_feedback.
    row = db.execute("""SELECT id FROM agent_runs WHERE deck=? AND kind IN ('direct','legacy')
        AND phase IN ('editing','processing','waiting') AND updated>? ORDER BY updated DESC LIMIT 1""",
        (deck, time.time() - activity.EXPIRY)).fetchone()
    return row["id"] if row else None


def view(db, deck, room, profile=""):
    channel = destination(db, deck, room, profile)
    messages = _messages(db, deck, channel)
    head = _head(db, deck, channel, messages)
    stop = agent_stops.public(db, channel[8:]) if channel.startswith("session:") else None
    if stop and stop["blocked"]:
        messages.sort(key=lambda item: item["id"] != stop["priority"])
    def waiting_item(m):
        ctx = json.loads(m["context"])
        return dict(id=m["id"], text=m["summary"], slide=ctx["slide"],
                    scope=ctx.get("scope","page"), adaptive=bool(ctx.get("adaptive")))
    return dict(channel=channel, head=head, stop=stop,
                current=next((m["summary"] for m in messages if m["id"] == head), ""),
                waiting=[waiting_item(m) for m in messages if m["state"] == "scheduled"])


def _set(db, deck, channel, item, phase, note="", *, base=None, context=None):
    """Leave a non-receivable queue state. Never wake an invalid or removed job."""
    task = item["id"]
    paired = channel.startswith("session:")
    state = {"queued": "queued" if paired else "pending", "removed": "cancelled",
             "needs_input": "needs_input"}[phase]
    packed = json.dumps(context, ensure_ascii=False) if context is not None else item["context"]
    if paired:
        changed = db.execute("""UPDATE session_messages SET state=?,reply=?,context=?,base=coalesce(?,base),
                wake='ready',retry_at=0 WHERE link=? AND id=? AND state='scheduled'""",
                (state, note, packed, base, channel[8:], task))
        session_link.touch(db, channel[8:])
    else:
        changed = db.execute("""UPDATE feedback SET state=?,reply=?,context=?
                WHERE deck=? AND id=? AND state='scheduled'""", (state, note, packed, deck, task))
    check(changed.rowcount == 1, "排队消息已变化，请重新选择")
    run = db.execute("""UPDATE agent_runs SET phase=?,updated=? WHERE deck=? AND id=? AND phase='scheduled'""",
                     (phase, time.time(), deck, task))
    check(run.rowcount == 1, "排队任务已变化，请刷新")
    activity._record(db, deck, task)


def _activate(db, deck, channel, item, *, immediate=False, validate_only=False):
    # Freeze the target on enqueue, but process the latest committed document.
    # Never redirect a deleted selection to the whole page or to another slide.
    base = activity._revision(db, deck)
    ctx = json.loads(item["context"])
    slide = ctx["slide"]
    row = db.execute("""SELECT body FROM versions WHERE deck=? AND revision=?""", (deck, base)).fetchone()
    doc = json.loads(row["body"])
    page = doc["slides"].get(slide)
    if not page or any(k not in page["elements"] for k in ctx["selection"]):
        reason = "排队时选择的页面或对象已删除，请重新选择后再发送。"
        if immediate:
            raise Conflict(reason)
        _set(db, deck, channel, item, "needs_input", reason)
        return False
    if validate_only:
        return True
    if channel.startswith("session:"):
        ctx["pageNumber"] = doc["order"].index(slide)+1
    else:
        ctx["base"] = base
    _set(db, deck, channel, item, "queued", context=ctx, base=base)
    return True


def advance(db, deck, row):
    """Unblock the next valid message only after the previous transaction wrote its revision."""
    if not db.execute("SELECT 1 FROM agent_runs WHERE deck=? AND phase='scheduled' LIMIT 1", (deck,)).fetchone():
        return
    if row["link"]:
        channel = "session:" + row["link"]
    else:
        info = db.execute("SELECT json_extract(context,'$.apiProfile') FROM feedback WHERE deck=? AND id=?",
                          (deck, row["id"])).fetchone()
        channel = "api:" + info[0] if info and info[0] else "feedback"
    _drain(db, deck, channel)


def hold_legacy_queue(db, deck, link, task, priority):
    """Older session/send callers could leave several receivable rows on one link.

    Withdrawing the head must not expose a later row to legacy receivers or
    notification workers while a stop is in flight. Preserve the original rowids.
    """
    items = db.execute("""SELECT id,state,wake FROM session_messages WHERE link=? AND id<>?
                          AND state IN ('queued','offered','received') ORDER BY rowid""",
                       (link, priority)).fetchall()
    if len(items) < 2 or items[0]["id"] != task:
        return
    for item in items[1:]:
        if item["state"] != "queued" or item["wake"] not in ("ready", "busy", "unavailable"):
            raise Conflict("本会话有其他正在投递的任务，请等客户端确认后再打断")
        db.execute("""UPDATE session_messages SET state='scheduled',wake='ready',retry_at=0
                      WHERE id=? AND link=?""", (item["id"],link))
        row = db.execute("""UPDATE agent_runs SET phase='scheduled',updated=?
                            WHERE deck=? AND link=? AND id=? AND phase='queued'""",
                         (time.time(),deck,link,item["id"]))
        check(row.rowcount == 1, "排队任务已变化，请刷新")
        activity._record(db, deck, item["id"])


def _drain(db, deck, channel, *, priority=""):
    if channel.startswith("session:") and agent_stops.pending(db, channel[8:]):
        return
    messages = _messages(db, deck, channel)
    if priority:
        messages.sort(key=lambda item: item["id"] != priority)
    if _head(db, deck, channel, messages):
        return
    for item in messages:
        if item["state"] == "scheduled" and _activate(db, deck, channel, item):
            break


def recover(store, deck):
    # A direct client can expire without ever making a finish call.
    with store.db() as db:
        if not db.execute("""SELECT 1 FROM agent_runs WHERE deck=? AND kind='feedback'
                           AND phase='scheduled' LIMIT 1""", (deck,)).fetchone():
            return
        if _head(db, deck, "feedback", _messages(db, deck, "feedback")):
            return
        db.execute("BEGIN IMMEDIATE")
        _drain(db, deck, "feedback")


def submit(store, data, profile=""):
    deck, room, channel = data["deck"], data["room"], data["channel"]
    session_link.validate_room(room)
    request = activity._request(data)
    action = data.get("action", "send")
    check(action in ("send", "promote", "remove"), "未知消息操作")
    digest = activity._hash(data)
    scope = "inbox:" + room
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        seen = db.execute("SELECT signature,response FROM agent_receipts WHERE deck=? AND id=? AND request=?",
                          (deck, scope, request)).fetchone()
        if seen:
            check(seen["signature"] == digest, "请求编号已用于其他消息")
            return json.loads(seen["response"])
        revision = activity._revision(db, deck)
        session_link.expire(db)
        if channel != destination(db, deck, room, profile):
            raise Conflict("接收会话已变更，请确认后重新发送")
        messages = _messages(db, deck, channel)
        head = _head(db, deck, channel, messages)
        interrupt = data.get("interrupt")
        if interrupt is not None:
            check(action != "remove" and isinstance(interrupt, str) and interrupt, "无效打断请求")
            check(store.workspace_options(connection=db)["allowAgentInterrupt"], "已在设置中关闭打断")
            if interrupt != head:
                raise Conflict("当前任务已切换，未打断其他任务。请重新确认。")
        paired = channel.startswith("session:")
        blocked = paired and agent_stops.pending(db, channel[8:])
        hold = bool(interrupt and paired and agent_stops.needs_stop(db, channel[8:], interrupt))
        if blocked and (interrupt or action == "promote"):
            raise Conflict("正在等待旧回合停止，新消息可继续排队")
        deferred = bool(hold or blocked or (head and interrupt is None))
        if action == "send":
            base = data["base"]
            check(type(base) is int and 0 <= base <= revision, "无效基础版本")
            if interrupt or (data.get("afterCurrent") and not head):
                base = revision
            text = data["message"]
            ctx = data["context"]
            check(isinstance(ctx, dict) and "apiProfile" not in ctx and "profileRevision" not in ctx and "nativeResult" not in ctx, "无效的发送上下文")
            check(profile or "apiEffort" not in ctx, "请先连接 API 模型")
            if "documentAttachments" in ctx:
                check(profile and channel=="api:"+profile,"文件附件仅可在连接 API 后发送。")
                from model_profiles import verified
                spec=db.execute("SELECT options,verified FROM model_profiles WHERE id=?",(profile,)).fetchone()
                check(verified(spec),"请先在「配置 API」中测试识图能力。")
                from native_attachments import validate_files
                validate_files(db,ctx["documentAttachments"])
            if channel.startswith("session:"):
                result = session_link.send_locked(db, store, deck, room, channel[8:], uid(), text, base, ctx,
                                                  deferred=deferred)
                task = result["id"]
            else:
                command = dict(op="comment", request=uid(), actor=data.get("actor","编辑者"),
                               message=text, base=base, context=dict(ctx))
                if profile:
                    command["context"]["apiProfile"] = profile
                    model=db.execute("SELECT revision,model,endpoint,options FROM model_profiles WHERE id=?",(profile,)).fetchone()
                    if model:
                        import reasoning
                        config=reasoning.normalize(dict(endpoint=model["endpoint"],model=model["model"],**json.loads(model["options"])))
                        command["context"]["profileRevision"]=model["revision"]
                        command["context"]["apiEffort"]=reasoning.validate(config,ctx.get("apiEffort",config["effort"]))
                    else:
                        check("apiEffort" not in ctx,"API 配置已删除")
                else:
                    command["dockRoom"] = room
                result = store.transact(deck, command, connection=db, deferred=deferred)
                task = result["feedbackId"]
        else:
            task = data["task"]
            item = next((m for m in messages if m["id"] == task and m["state"] == "scheduled"), None)
            if not item:
                raise Conflict("该消息已离开队列，未改动当前任务")
            if action == "remove":
                _set(db, deck, channel, item, "removed", "已从队列移除")
                if blocked and blocked["priority"] == task:
                    db.execute("UPDATE client_stops SET priority='' WHERE task=?", (blocked["task"],))
            else:
                check(not head or interrupt, "请先确认要打断的任务")
                _activate(db, deck, channel, item, immediate=True, validate_only=hold)
        # Install the replacement *before* retiring the previous job. Rollback
        # covers both actions. The older waiting messages stay in FIFO order.
        if interrupt:
            outcome = activity.cancel_locked(store, db, deck, room, interrupt, priority=task)
            if outcome["phase"] != "cancelled":
                raise Conflict("该任务已结束，请刷新后重新发送")
        result = dict(id=task, deferred=action=="send" and deferred, interrupted=interrupt, awaitingStop=hold,
                      revision=activity._revision(db, deck))
        db.execute("INSERT INTO agent_receipts VALUES(?,?,?,?,?)",
                   (deck, scope, request, digest, json.dumps(result)))
        return result
