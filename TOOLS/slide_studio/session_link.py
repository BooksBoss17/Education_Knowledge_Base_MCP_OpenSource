"""Single-use pairing and durable, directed feedback for a Keye conversation dock."""
import agent_activity
import agent_stops
import hashlib
import json
import math
import os
import re
import secrets
import stat
import time

from deck import Conflict, check, uid
from authoring import DECISION, brief, check_reply_scope, scope_of
from component_resources import instructions as resource_instructions

SCHEMA = """
CREATE TABLE IF NOT EXISTS session_links(
 id TEXT PRIMARY KEY, deck TEXT NOT NULL, room TEXT NOT NULL, state TEXT NOT NULL,
 code_hash TEXT UNIQUE, expires INTEGER NOT NULL, token_hash TEXT UNIQUE,
 host TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '', thread TEXT NOT NULL DEFAULT '',
 version INTEGER NOT NULL DEFAULT 1, proof_hash TEXT, wake_endpoint TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS one_live_dock ON session_links(deck,room)
 WHERE state IN ('pairing','bound');
CREATE INDEX IF NOT EXISTS link_workspace ON session_links(deck,room);
CREATE TABLE IF NOT EXISTS model_connection_rooms(deck TEXT PRIMARY KEY, room TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS editor_room_leases(deck TEXT,room TEXT,client TEXT,pid INTEGER,seen REAL,PRIMARY KEY(deck,room));
CREATE TABLE IF NOT EXISTS session_messages(
 id TEXT PRIMARY KEY, link TEXT NOT NULL REFERENCES session_links(id), request TEXT NOT NULL,
 payload_hash TEXT NOT NULL, message TEXT NOT NULL, context TEXT NOT NULL, base INTEGER NOT NULL,
 state TEXT NOT NULL, reply TEXT NOT NULL DEFAULT '', reply_hash TEXT, result TEXT,
 wake TEXT NOT NULL DEFAULT 'ready', retry_at REAL NOT NULL DEFAULT 0, UNIQUE(link,request)
);
CREATE INDEX IF NOT EXISTS message_queue ON session_messages(link,state);
""" + agent_stops.SCHEMA
HOSTS = ("Codex", "WorkBuddy", "DSH", "Claude Code", "其他 MCP 客户端")
ACTIVE = "state IN ('pairing','bound')"
TTL = 600


def digest(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def validate_room(room):
    check(isinstance(room, str) and re.fullmatch(r"[0-9a-f]{32}", room), "无效的对话框标识")


def expire(db):
    db.execute("UPDATE session_links SET state='expired', code_hash=NULL, version=version+1 "
               "WHERE state='pairing' AND expires<=?", (int(time.time()),))


def current_link(db, deck, room):
    return db.execute(f"SELECT * FROM session_links WHERE deck=? AND room=? AND {ACTIVE}",
                      (deck, room)).fetchone()


def editor_room(store, deck, client=None, previous=None):
    """Reopen a saved binding without diverting a second open window's messages."""
    if client is not None: validate_room(client)
    if previous: validate_room(previous)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        check(db.execute("SELECT 1 FROM decks WHERE id=?", (deck,)).fetchone(), "幻灯片不存在")
        row = db.execute("SELECT room FROM model_connection_rooms WHERE deck=?", (deck,)).fetchone()
        prior = [r[0] for r in db.execute("SELECT room FROM session_links WHERE deck=? AND state='bound' ORDER BY rowid DESC", (deck,))]
        if row:
            room=row[0]
        else:
            room=prior[0] if len(prior)==1 else secrets.token_hex(16)
            db.execute("INSERT INTO model_connection_rooms VALUES(?,?)", (deck, room))
        if client:
            now=time.time()
            db.execute("DELETE FROM editor_room_leases WHERE seen<?",(now-180,))
            occupied={r[0] for r in db.execute("SELECT room FROM editor_room_leases WHERE deck=? AND client<>?",(deck,client))}
            available=[item for item in prior if item not in occupied]
            choices=[previous, available[0] if len(available)==1 else None, room]
            room=next((x for x in choices if x and x not in occupied),None) or secrets.token_hex(16)
            db.execute("INSERT OR REPLACE INTO editor_room_leases VALUES(?,?,?,?,?)",(deck,room,client,os.getpid(),now))
        return {"room": room}

def room_lease(store,deck,room,client,release=False):
    validate_room(room);validate_room(client)
    with store.db() as db:
        if release:
            db.execute("DELETE FROM editor_room_leases WHERE deck=? AND room=? AND client=?",(deck,room,client))
        else:
            db.execute("UPDATE editor_room_leases SET seen=? WHERE deck=? AND room=? AND client=?",(time.time(),deck,room,client))
        return {}

def release_editor_rooms(store):
    with store.db() as db:
        db.execute("DELETE FROM editor_room_leases WHERE pid=?",(os.getpid(),))


def require_owner(db, deck, room, link):
    validate_room(room)
    row = current_link(db, deck, room)
    if not row or row["id"] != link:
        raise Conflict("连接已变更，请刷新对话框")
    return row


def authorize(db, credential):
    check(isinstance(credential, str) and 24 <= len(credential) <= 128, "无效或已撤销的会话凭据")
    row = db.execute("SELECT * FROM session_links WHERE token_hash=? AND state='bound'",
                     (digest(credential),)).fetchone()
    check(row is not None, "无效或已撤销的会话凭据")
    return row


def issue(store, deck, room, notify_host="", target=""):
    validate_room(room)
    check(not target or target in HOSTS, "未知的配对软件")
    check(notify_host in ("","workbuddy"),"不支持的窗口通知方式")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        check(db.execute("SELECT 1 FROM decks WHERE id=?", (deck,)).fetchone(), "幻灯片不存在")
        expire(db)
        prior = current_link(db, deck, room)
        check(not prior or prior["state"] == "pairing", "请先断开已绑定的会话")
        if prior:
            db.execute("UPDATE session_links SET state='revoked',code_hash=NULL,version=version+1 WHERE id=?", (prior["id"],))
        raw = secrets.token_hex(6).upper()
        code = "CP-" + "-".join(raw[i:i+4] for i in range(0, 12, 4))
        key, deadline = uid(), int(time.time()) + TTL
        db.execute("INSERT INTO session_links(id,deck,room,state,code_hash,expires,wake_endpoint,host) VALUES(?,?,?,'pairing',?,?,?,?)",
                   (key, deck, room, digest(code), deadline,"workbuddy:window" if notify_host else "",target))
        return {"link": key, "code": code, "expires": deadline}


def pair(store, code, host, label="", thread=""):
    check(isinstance(code, str) and len(code) <= 32, "无效的配对码")
    check(host in HOSTS and isinstance(label, str) and len(label) <= 80, "无效的宿主或聊天名称")
    check(isinstance(thread, str) and len(thread) <= 160, "无效的聊天标识")
    token = secrets.token_urlsafe(32)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id,deck FROM session_links WHERE code_hash=? AND state='pairing' AND expires>?",
                         (digest(code.strip().upper()), int(time.time()))).fetchone()
        check(row, "配对码已使用、过期、作废或不属于此工作区")
        db.execute("""UPDATE session_links SET state='bound',proof_hash=code_hash,code_hash=NULL,token_hash=?,host=?,label=?,thread=?,
                   wake_endpoint=CASE WHEN ?='WorkBuddy' THEN wake_endpoint ELSE '' END,version=version+1 WHERE id=?""",
                   (digest(token), host, label.strip(), thread.strip(),host,row["id"]))
        return {"link": row["id"], "deck": row["deck"], "credential": token, "delivery": "mcp_wait",
                "next": "Keep the credential in this chat. Finish this turn. On a Keye notification, receive once with timeout 0, acknowledge, then reply with any edits."}


def disconnect(store, deck, room, link):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        require_owner(db, deck, room, link)
        revoke(db,link)
    return {}


def revoke(db,link):
    db.execute("""UPDATE session_links SET state='revoked',token_hash=NULL,code_hash=NULL,
               proof_hash=NULL,wake_endpoint='',version=version+1 WHERE id=?""", (link,))
    db.execute("UPDATE session_messages SET state='cancelled' WHERE link=? AND state IN ('queued','offered','received','scheduled')", (link,))
    db.execute("DELETE FROM client_private WHERE link=?", (link,))
    agent_stops.abandon(db, link)
    agent_activity.revoke(db, link)


def revoke_host(db,host):
    links=db.execute(f"SELECT id FROM session_links WHERE host=? AND {ACTIVE}", (host,)).fetchall()
    for row in links:
        revoke(db,row[0])
    return len(links)

def disconnect_saved(store,deck,link):
    with store.db() as db:
        row=db.execute("SELECT room FROM session_links WHERE deck=? AND id=? AND state='bound'",(deck,link)).fetchone()
    check(row is not None,"这条会话已断开")
    return disconnect(store,deck,row[0],link)


def recover(store, deck, room, link):
    validate_room(room)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        expire(db)
        check(not current_link(db, deck, room), "请先断开本对话框现有连接")
        changed = db.execute("UPDATE session_links SET room=?,version=version+1 WHERE id=? AND deck=? AND state='bound'",
                             (room, link, deck))
        check(changed.rowcount == 1, "此会话已断开或幻灯片不匹配")
    return {}


def status(store, deck, room, since=None, include_recoverable=False):
    validate_room(room)
    with store.db() as db:
        db.execute("BEGIN")
        rows = db.execute("SELECT id,state,expires,host,label,thread,version,wake_endpoint FROM session_links WHERE deck=? AND room=? ORDER BY rowid",
                          (deck, room)).fetchall()
        live = next((r for r in reversed(rows) if r["state"] == "bound" or
                     (r["state"] == "pairing" and r["expires"] > time.time())), None)
        marker = f"{sum(r['version'] for r in rows)}:{live['id'] if live else '-'}"
        private = bool(live and live["wake_endpoint"].startswith("private:"))
        if private:
            online = agent_stops.online(db, live["id"])
            marker += ":on" if online else ":off"
        result = {"marker": marker, "link": None if not live else {
            k: live[k] for k in ("id","state","expires","host","label","thread")}}
        if private:
            result["link"].update(private=True, online=online)
        if live:
            result["link"]["wakeEnabled"] = bool(live["wake_endpoint"]) and (live["wake_endpoint"]!="workbuddy:window" or live["host"]=="WorkBuddy")
        if marker != since:
            messages = db.execute("""
                SELECT m.id,m.state,m.message,m.reply,m.context,m.base,m.wake,l.host,l.label FROM session_messages m
                JOIN session_links l ON m.link=l.id WHERE l.deck=? AND l.room=? ORDER BY m.rowid DESC LIMIT 100
            """, (deck,room))
            result["messages"] = [{**dict(m), "context": json.loads(m["context"])} for m in messages]
        if include_recoverable:
            result["recoverable"] = [dict(x) for x in db.execute(
                "SELECT id,host,label FROM session_links WHERE deck=? AND room<>? AND state='bound' ORDER BY rowid DESC",
                (deck, room))]
        return result


def selection_enabled(db):
    option = db.execute("SELECT enabled FROM workspace_options WHERE name='sendSelection'").fetchone()
    return option is None or bool(option[0])


def message_context(db, context):
    """Freeze the library preference in the same transaction as the message."""
    scope = scope_of(context)
    if "adaptive" in context:
        check(scope == "deck" and type(context["adaptive"]) is bool, "无效的自适应范围")
    if not selection_enabled(db):
        return {**context, "selection": []}
    return context


def send(store, deck, room, link, request, message, base, context):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        pending = db.execute("""SELECT 1 FROM session_messages WHERE link=?
                AND state IN ('queued','received','offered','scheduled') LIMIT 1""", (link,)).fetchone()
        return send_locked(db, store, deck, room, link, request, message, base, context, deferred=bool(pending))


def send_locked(db, store, deck, room, link, request, message, base, context, *, deferred=False):
    check(isinstance(request,str) and 0<len(request)<=100, "缺少发送请求标识")
    check(isinstance(message,str) and 0<len(message.strip())<=8000, "留言为空或过长")
    check(type(base) is int and base >= 0 and isinstance(context,dict), "无效的发送上下文")
    key_hash = digest(packed([message,base,context]))
    row = require_owner(db, deck, room, link)
    check(row["state"] == "bound", "聊天尚未完成绑定")
    old = db.execute("SELECT id,payload_hash FROM session_messages WHERE link=? AND request=?", (link,request)).fetchone()
    if old:
        check(old["payload_hash"] == key_hash, "请求 ID 已用于其他留言")
        return {"id":old["id"]}
    context = message_context(db, context)
    doc = store.version(db,deck,base)
    slide_id = context.get("slide")
    check(isinstance(slide_id,str), "无效的页面标识")
    page = doc["slides"].get(slide_id)
    selected = context.get("selection")
    step = context.get("step",0)
    region = context.get("region")
    check(page is not None and isinstance(selected,list) and len(selected)<=len(page["elements"])
          and all(isinstance(i,str) and i in page["elements"] for i in selected)
          and len(set(selected))==len(selected), "选区已失效")
    check(type(step) is int and step >= 0, "无效的播放步")
    check(region is None or (isinstance(region,list) and len(region)==4 and all(type(n) in (int,float) and math.isfinite(n) for n in region) and min(region[2:])>=0), "无效的框选坐标")
    ctx = {"slide":slide_id,"selection":selected,"step":step,"region":region,"pageNumber":doc["order"].index(slide_id)+1}
    scope = scope_of(context)
    if scope != "page":
        ctx["scope"] = scope
    if context.get("adaptive"):
        ctx["adaptive"] = True
    fid = uid()
    phase = "scheduled" if deferred or agent_stops.pending(db, link) else "queued"
    db.execute("INSERT INTO session_messages(id,link,request,payload_hash,message,context,base,state,retry_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 (fid,link,request,key_hash,message,packed(ctx),base,phase,time.time()+(0 if row["wake_endpoint"] else 2)))
    agent_activity.enqueue(db, deck, fid, ctx, row, phase)
    touch(db,link)
    return {"id":fid}


def touch(db, link):
    db.execute("UPDATE session_links SET version=version+1 WHERE id=?", (link,))


MAX_EDIT_BYTES = 16 * 1024 * 1024


def _draft_path(store, feedback_id):
    # Never accept a path from the client. The directory belongs to this
    # library, and the random file name belongs to one authorised message.
    check(re.fullmatch("[a-f0-9]{32}", feedback_id), "留言标识无效")
    root = store.path.parent.resolve()
    folder = root / "session-drafts"
    if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
        raise ValueError("草稿目录不能是链接")
    folder.mkdir(mode=0o700, exist_ok=True)
    check(folder.resolve() == folder, "无效草稿目录")
    return folder / (feedback_id + ".json")


def _read_draft(path, expected):
    check(path.is_file() and not path.is_symlink() and path.resolve() == path, "请先写入本条留言的专用草稿")
    meta = path.lstat()
    check(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= MAX_EDIT_BYTES,
          "草稿需要普通文件，最多 16 MiB")
    with path.open("rb") as f:
        opened = os.fstat(f.fileno())
        check(os.path.samestat(meta, opened) and opened.st_nlink == 1, "草稿在读取前发生变化")
        data = f.read(MAX_EDIT_BYTES + 1)
    check(len(data)<=MAX_EDIT_BYTES and hashlib.sha256(data).hexdigest()==expected, "草稿摘要不匹配，请重新核对最终文件")
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError("草稿应为 UTF-8 JSON edits 数组") from None
    check(isinstance(value,list) and value and all(isinstance(op,dict) for op in value),
          "草稿只包含非空 edits 数组，不要包 command 或整份回复")
    return value


def receive(store, credential, timeout=20, stop=None):
    check(type(timeout) is int and 0<=timeout<=45, "等待时长须为 0–45 秒")
    deadline=time.monotonic()+timeout
    generation = None
    def crossed_stop(db, binding):
        nonlocal generation
        last = db.execute("SELECT max(rowid) FROM client_stops WHERE link=?", (binding["id"],)).fetchone()[0] or 0
        if generation is None:
            generation = last
        return generation != last or agent_stops.pending(db, binding["id"])
    stopped = {"status":"interrupted", "next":"旧任务已撤销。立即结束当前回合，不要重试取件或继续修改。"}
    while True:
        with store.db() as db:
            binding = authorize(db,credential)
            if crossed_stop(db, binding):
                return stopped
            m = db.execute("SELECT id FROM session_messages WHERE link=? AND state IN ('queued','offered','received') ORDER BY rowid LIMIT 1",
                           (binding["id"],)).fetchone()
        if m:
            with store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                binding = authorize(db,credential)
                if crossed_stop(db, binding):
                    return stopped
                m = db.execute("SELECT * FROM session_messages WHERE link=? AND state IN ('queued','offered','received') ORDER BY rowid LIMIT 1",
                               (binding["id"],)).fetchone()
                if not m:
                    continue
                if m["state"] == "queued":
                    db.execute("UPDATE session_messages SET state='offered' WHERE id=?", (m["id"],))
                    agent_activity.transition(db, binding["deck"], m["id"], "processing")
                    touch(db,binding["id"])
                doc = store.version(db,binding["deck"],m["base"])
                ctx = json.loads(m["context"])
                page = doc["slides"][ctx["slide"]]
                ids = ctx["selection"] or ([] if ctx["region"] is not None else page["order"])
                summary = []
                from richtext import GUIDE, summary as rich_summary
                for i in ids[:64]:
                    obj = page["elements"][i]
                    data = {k:obj[k] for k in ("name","type","x","y","w","h","playbackMode","localPlayback","rememberState") if k in obj}
                    summary.append({"id":i,**data,"text":obj.get("text","")[:2000]})
                    if obj.get("dependencies"):
                        summary[-1]["dependencies"] = [ref["id"] for ref in obj["dependencies"]]
                    if "richText" in obj:
                        summary[-1]["richText"]=rich_summary(obj["richText"],8000 if ctx["selection"] else 2400)
                authoring = {}
                if any("richText" in item for item in summary):
                    authoring["richTextEditing"]=GUIDE
                scope = scope_of(ctx)
                if scope != "page":
                    authoring["authoring"] = brief(doc, scope, adaptive=ctx.get("adaptive", False))
                else:
                    authoring["componentGuidance"] = DECISION + "\n" + resource_instructions()
                if scope == "deck":
                    authoring["pages"] = [{"id":i,"title":doc["slides"][i]["title"]} for i in doc["order"]]
                try:
                    local = {"localDraft":{"path":str(_draft_path(store,m["id"])),
                            "usage":"本地长内容可把 edits 数组原样写入此临时 JSON，提交文件字节的 draft_sha256 代替 edits。不要写入凭据。成功后会清理草稿。"}}
                except (OSError, ValueError):
                    local = {}  # Read-only clients can still submit inline edits.
                return {"status":"message","feedbackId":m["id"],"message":m["message"],
                        "next":"先调用 studio_session_ack，feedback_id 取本条 feedbackId。确认后只在此绑定内处理。多步编辑用 liveEditing 逐步提交，最后 studio_session_reply 简短回复，不重复已写入步骤。单次修改也可直接用 studio_session_reply。已打断则立即结束本轮。正常回复后按回执 next 操作。不要另建文稿。",
                        "liveEditing":{"tool":"studio_edit","id":binding["deck"],
                            "command":{"op":"task","action":"progress","taskId":m["id"],"credential":"<本次凭据>","slide":ctx["slide"]},
                            "usage":"开始编辑时报告 progress，可加 object 和 total。每步用相同 taskId 和 credential，改 action=step，提供 base、唯一 request、edits，以返回的 revision 作为下一步的 base。status 可查任务。"},
                        **local,
                        "link":binding["id"],"deck":binding["deck"],
                        "title":doc["title"],"revision":m["base"],"pageTitle":page["title"],
                        "canvas":[doc["width"],doc["height"]],"context":ctx,"objects":summary,
                        "objectCount":len(ids),"redelivery":m["state"]!="queued",**authoring}
        remaining = deadline-time.monotonic()
        if remaining<=0: return {"status":"timeout"}
        interval=min(.25,remaining)
        if stop is None: time.sleep(interval)
        elif stop.wait(interval): return {"status":"cancelled"}


def ack(store, credential, feedback_id):
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        b=authorize(db,credential)
        m=db.execute("SELECT state FROM session_messages WHERE link=? AND id=?", (b["id"],feedback_id)).fetchone()
        if m and m["state"]=="cancelled":
            raise Conflict("此任务已打断，请立即结束旧回合，不要重试确认、取件或写入。")
        check(m and m["state"] not in {"queued","scheduled"}, "此会话尚未领取该留言")
        if m["state"]=="offered":
            db.execute("UPDATE session_messages SET state='received' WHERE id=?", (feedback_id,))
            agent_activity.transition(db, b["deck"], feedback_id, "processing")
            touch(db,b["id"])
        return {"feedbackId":feedback_id,"state":"received" if m["state"]=="offered" else m["state"]}


def reply(store, credential, feedback_id, reply, outcome="resolved", edits=None, base=None, draft_sha256=None):
    check(isinstance(reply,str) and 0<len(reply.strip())<=16000 and outcome in {"resolved","needs_input"}, "回复或结果无效")
    if draft_sha256 is not None:
        check(edits is None and isinstance(draft_sha256,str) and
              re.fullmatch("[a-fA-F0-9]{64}",draft_sha256) and outcome=="resolved",
              "长内容只传 draft_sha256，不同时传 edits")
        draft_sha256=draft_sha256.lower()
    if edits is None: edits=[]
    check(isinstance(edits,list) and (not edits or outcome=="resolved"), "编辑与回复状态不匹配")
    signature=digest(packed([reply,outcome,edits if not draft_sha256 else {"draft":draft_sha256},base]))
    def authorize_reply(db):
        binding = authorize(db, credential)
        message = db.execute("SELECT * FROM session_messages WHERE id=? AND link=?", (feedback_id,binding["id"])).fetchone()
        check(message, "此留言不属于绑定会话")
        if message["reply_hash"]:
            if message["reply_hash"] != signature:
                raise Conflict("此留言已经以另一回执完成")
        elif message["state"] == "cancelled":
            if db.execute("SELECT 1 FROM client_stops WHERE task=? AND link=?", (feedback_id, binding["id"])).fetchone():
                raise Conflict("此任务已打断，请立即结束旧回合，不要重试取件或写入。")
            following = db.execute("SELECT 1 FROM session_messages WHERE link=? AND state='queued' LIMIT 1",
                                   (binding["id"],)).fetchone()
            hint = "。请调用 studio_session_receive（timeout=0）领取新留言" if following else ""
            raise Conflict("此任务已打断，不能继续写入" + hint)
        else:
            check(message["state"] in {"offered","received"}, "请先领取该留言")
        return binding, message

    with store.db() as db:
        db.execute("BEGIN")
        b, m = authorize_reply(db)
        if m["reply_hash"]:
            return json.loads(m["result"])
        if draft_sha256:
            path=_draft_path(store,m["id"])
            edits=_read_draft(path,draft_sha256)
        check_reply_scope(json.loads(m["context"]), edits)
    agent_activity.preview(store, b["deck"], feedback_id, edits)
    with agent_activity.reply_transaction(store, b["deck"], feedback_id) as db:
        b, m = authorize_reply(db)
        if m["reply_hash"]:
            return json.loads(m["result"])
        revision=db.execute("SELECT revision FROM decks WHERE id=?", (b["deck"],)).fetchone()[0]
        if edits:
            cmd=dict(op="edit",actor=b["label"] or b["host"],base=m["base"] if base is None else base,
                     request="bound-"+feedback_id,edits=edits)
            change=store.transact(b["deck"],cmd,connection=db,authored=True)
            revision=change["revision"]
        result={"feedbackId":feedback_id,"state":outcome,"revision":revision}
        if edits and change.get("animationReview"):
            result["animationReview"]=change["animationReview"]
        db.execute("UPDATE session_messages SET state=?,reply=?,reply_hash=?,result=? WHERE id=?",
                   (outcome,reply,signature,packed(result),feedback_id))
        agent_activity.transition(db, b["deck"], feedback_id, "done" if outcome == "resolved" else "needs_input",
                                  target=agent_activity.describe(edits) if edits else None,
                                  revision=revision if edits else None)
        if db.execute("SELECT 1 FROM session_messages WHERE link=? AND state='queued' LIMIT 1", (b["id"],)).fetchone():
            result["next"]=("有排队消息。请结束本轮，等待下一次客户端通知。" if b["wake_endpoint"] else
                            "有排队消息。继续使用原凭据调用 studio_session_receive（timeout=0）。")
            db.execute("UPDATE session_messages SET result=? WHERE id=?", (packed(result),feedback_id))
        touch(db,b["id"])
    if draft_sha256:
        # Only consume this accepted temporary payload after commit.
        try:
            _read_draft(path,draft_sha256)
            path.unlink()
        except (OSError, ValueError):
            pass
    return result
