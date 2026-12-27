"""Optional notification for an explicitly verified live Codex app-server thread."""
import json
import os
from pathlib import Path
import re
import client_runtime
import chat_delivery
import subprocess
import threading
import time

from deck import check
import session_link as link
import agent_stops


def endpoint():
    return link.digest(os.environ.get("CLASSPAGE_CODEX_WS") or os.environ.get("CLASSPAGE_CODEX_SOCKET") or "default-local-codex-proxy")


def invoke(mode, thread, proof=None, *, task=None, turn=None, receipt=None):
    node = client_runtime.node_path()
    if not node: return "unavailable"
    command = [node, str(Path(__file__).with_name("codex_wake.cjs"))]
    try:
        res = subprocess.run(command, input=json.dumps({"action":mode,"thread":thread,"proof":proof,"task":task,
                                                               "turn":turn,"codex":client_runtime.codex_path()}),
                             capture_output=True,text=True,encoding="utf8",timeout=9,
                             creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        result = json.loads(res.stdout)
        if receipt is not None and isinstance(result.get("turn"), str):
            receipt["turn"] = result["turn"]
        return result["status"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return "uncertain" if mode=="notify" else "unavailable"


def configure(store, deck, room, link_id, enabled):
    check(type(enabled) is bool, "唤醒开关无效")
    with store.db() as db:
        row = link.require_owner(db,deck,room,link_id)
        check(row["state"]=="bound" and row["host"] in ("Codex","WorkBuddy"), "请选择支持通知的已绑定会话")
    if enabled and row["host"]=="WorkBuddy":
        check(workbuddy("verify",window_proofs(store,link_id,row["proof_hash"]),"verify")=="verified","请打开已配对的 WorkBuddy 聊天，使连接指令或上次取件提醒可见")
    elif enabled:
        check(re.fullmatch(r"[0-9a-fA-F-]{36}",row["thread"]), "配对时需提供当前 Codex 线程的准确 ID")
        outcome=invoke("verify",row["thread"],row["proof_hash"])
        if outcome!="verified":
            reasons={"no_proof":"目标线程最近用户消息中未找到本次配对提示词","not_loaded":"该线程没有在共享服务中运行"}
            raise ValueError(reasons.get(outcome,"无法验证同一 Codex 共享服务；连接继续使用 MCP 等待"))
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        current=link.require_owner(db,deck,room,link_id)
        check(current["state"]=="bound" and current["thread"]==row["thread"] and
              current["wake_endpoint"]==row["wake_endpoint"], "原聊天已变化，请重新检查")
        check(not chat_delivery.live(chat_delivery.get(db,link_id)),"请先暂停原聊天在线接收")
        check(not row["wake_endpoint"].startswith("private:"), "专用会话不使用窗口通知")
        check(not agent_stops.pending(db,link_id), "请先确认原客户端停止")
        db.execute("DELETE FROM chat_delivery WHERE link=?", (link_id,))
        db.execute("UPDATE session_links SET wake_endpoint=?,version=version+1 WHERE id=?",
                   (("workbuddy:window" if row["host"]=="WorkBuddy" else endpoint()) if enabled else "",link_id))
    return {"enabled":enabled}

def window_proofs(store,link_id,first):
    # Chromium can virtualize the old pairing message. Only previously acknowledged
    # notifications for this binding are eligible as replacement window proofs.
    with store.db() as db:
        rows=db.execute("""SELECT m.id FROM session_messages m WHERE m.link=? AND m.wake='sent'
            AND (m.state IN ('received','resolved','needs_input') OR (m.state='cancelled' AND EXISTS(
             SELECT 1 FROM client_stops s WHERE s.link=m.link AND s.task=m.id AND s.phase IN ('interrupted','ended'))))
            ORDER BY m.rowid DESC LIMIT 4""",(link_id,)).fetchall()
    marker=link.digest(chat_delivery.window_marker(link_id))
    return ",".join([first,marker]+[link.digest(r["id"]) for r in rows])

class WindowProbe:
    """Owned by one editor watcher. Keep a busy preflight, never a sent input."""
    def __init__(self):
        self.child=None
        self.command=None
        self.until=0

    def close(self):
        child,self.child=self.child,None
        if child is not None:
            with child:
                if child.poll() is None:
                    child.kill()
                child.communicate()

    def expire(self):
        if self.child and (time.monotonic()>=self.until or self.child.poll() is not None):
            self.close()

    def take(self,command):
        self.expire()
        if self.command!=command:
            self.close()
        child,self.child=self.child,None
        return child

    def keep(self,command,child):
        self.command=command
        self.child=child
        self.until=time.monotonic()+12


def workbuddy(mode, proof, message_id, label="", confirm=None, probe=None):
    refresh = mode == "refresh"
    if refresh:
        if confirm is None or not confirm():
            return "busy"
        mode = "notify"
        probe = None  # The foreground check is single-use, even if the editor is busy.
    helper=Path(__file__).with_name("WorkBuddyDelivery.exe")
    try:
        if not helper.is_file() or not proof:
            return "unavailable"
        command=[str(helper),mode,proof,message_id,label]
        reuse=probe is not None and mode=="notify" and confirm is not None
        child=probe.take(command) if reuse else None
        if child is None:
            child=subprocess.Popen(command,stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="ascii",
                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except OSError as error:
        # No child was created. The dispatcher must recheck the original queue
        # before every retry. Never repeat communicate() with an input payload.
        if mode!="notify":return "unavailable"
        return "locked" if getattr(error,"winerror",None) in (32,33) else "launch_failed"
    try:
        if mode=="notify" and os.name=="nt":
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(child.pid)
        if confirm is not None and mode=="notify":
            result=_prepared_delivery(child,confirm,reuse,refresh=refresh)
            if reuse and result=="busy_wait":
                probe.keep(command,child)
                child=None
                return "busy"
            return result
        # Verification and legacy notifications are single-use. Do not
        # communicate a second time with a process after a timed-out send.
        process,child=child,None
        with process as once:
            try:
                output,_=once.communicate("ready\n",timeout=10)
                return output.strip() if once.returncode==0 else "uncertain"
            finally:
                if once.poll() is None:
                    once.kill()
    except (OSError,UnicodeError,subprocess.TimeoutExpired):
        return "uncertain" if mode=="notify" else "unavailable"
    finally:
        if child is not None:
            with child:
                if child.poll() is None:
                    child.kill()
                    child.communicate()


def _prepared_delivery(child,confirm,reuse=False,*,refresh=False):
    # The helper may inspect the window, but cannot type until its one-use grant.
    timer=threading.Timer(10,child.kill)
    timer.daemon=True
    timer.start()
    granted=False
    try:
        child.stdin.write("refresh\n" if refresh else "probe\n" if reuse else "prepare\n")
        child.stdin.flush()
        stage=child.stdout.readline().strip()
        if stage!="confirm":
            return stage or "preflight_failed"
        if not confirm():
            return "busy"
        granted=True
        child.stdin.write("deliver\n")
        child.stdin.flush()
        return child.stdout.readline().strip() or "uncertain"
    except (OSError,UnicodeError,RuntimeError,ValueError):
        return "uncertain" if granted else "preflight_failed"
    finally:
        timer.cancel()


def stop_workbuddy(store, row):
    import workbuddy_turn
    helper = Path(__file__).with_name("WorkBuddyDelivery.exe")

    def request(verify):
        if not helper.is_file():
            return "unavailable"
        with subprocess.Popen([str(helper), "stop", link.digest(row["task"]), row["task"]],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="ascii",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            timer = threading.Timer(8, child.kill)
            timer.daemon = True
            timer.start()
            try:
                child.stdin.write("ready\n")
                child.stdin.flush()
                result = child.stdout.readline().strip()
                if result == "confirm":
                    state = verify()
                    if state != "running":
                        return state
                    child.stdin.write("stop\n")
                    child.stdin.flush()
                    result = child.stdout.readline().strip()
                return result or "uncertain"
            finally:
                timer.cancel()
                if child.poll() is None:
                    child.kill()
                child.wait()
    return workbuddy_turn.stop(store, row, request)


# A long-polling client and its backup window must never race for a queued
# message. The read-only probe and the locked claim use the same predicates.
_DUE = """SELECT m.id,m.link,l.thread,l.host,l.proof_hash,l.label,l.wake_endpoint,d.policy,m.wake,
                 CASE WHEN m.wake='unavailable' THEN coalesce(n.failures,0) ELSE 0 END AS failures
    FROM session_messages m JOIN session_links l ON l.id=m.link
    LEFT JOIN chat_delivery d ON d.link=m.link
    LEFT JOIN chat_notices n ON n.task=m.id
    WHERE l.state='bound' AND ((l.host='Codex' AND l.wake_endpoint=:route)
        OR (l.host='WorkBuddy' AND l.wake_endpoint='workbuddy:window'))
      AND m.state='queued' AND m.retry_at<=:now
      AND (m.wake IN ('ready','busy','unavailable') OR
           (l.host='WorkBuddy' AND m.wake='sent' AND
            ((n.stage='sent' AND n.updated<=:unclaimed) OR n.stage='checking_receipt')))
      AND (m.wake!='unavailable' OR coalesce(n.failures,0)<:cap
           OR (l.host='WorkBuddy' AND n.updated<=:recover))
      AND coalesce(d.policy,'')!='paused'
      AND NOT (coalesce(d.policy,'')='bridge' AND d.deadline>:now AND
          (d.reason IN ('starting','resuming') OR
          (d.waiter!='' AND d.refreshed>:stale AND d.refreshed<=:now+1)))
      AND NOT EXISTS (SELECT 1 FROM session_messages prior WHERE prior.link=m.link
        AND prior.rowid<m.rowid AND prior.state IN ('queued','received','offered'))
      AND NOT EXISTS (SELECT 1 FROM client_stops s WHERE s.link=m.link
        AND s.phase IN ('requested','running','receipt','manual'))
    ORDER BY m.rowid LIMIT 1"""


def _due(db):
    now=time.time()
    return db.execute(_DUE,dict(route=endpoint(),now=now,cap=chat_delivery.NOTICE_LIMIT,
                                recover=now-chat_delivery.RECOVERY_MIN,stale=now-chat_delivery.STALE,
                                unclaimed=now-chat_delivery.RECEIPT_CHECK)).fetchone()


def _attempt(db,task,stage,now):
    seq=db.execute("INSERT INTO chat_notice_attempts(task,started,stage) VALUES(?,?,?)",
                   (task,now,stage)).lastrowid
    db.execute("""DELETE FROM chat_notice_attempts WHERE task=? AND seq IN
                  (SELECT seq FROM chat_notice_attempts WHERE task=? ORDER BY seq DESC LIMIT -1 OFFSET 24)""",
               (task,task))
    db.execute("DELETE FROM chat_notice_attempts WHERE seq<=?",(seq-512,))
    return seq


def _still_pending(store,item,seq):
    # The window lookup can take seconds. Revalidate ownership after it returns.
    with store.db() as db:
        db.execute("BEGIN")
        row=db.execute("""SELECT l.state,l.wake_endpoint FROM session_links l
            JOIN session_messages m ON m.link=l.id JOIN chat_notice_attempts a ON a.task=m.id
            WHERE l.id=? AND l.host='WorkBuddy' AND m.id=? AND m.state='queued'
                AND m.wake='dispatching' AND a.seq=? AND a.stage='dispatching'""",
            (item["link"],item["id"],seq)).fetchone()
        if not row or row["state"]!="bound" or row["wake_endpoint"]!="workbuddy:window":
            return False
        delivery=chat_delivery.get(db,item["link"])
        return not (agent_stops.pending(db,item["link"]) or chat_delivery.live(delivery)
                    or (delivery and delivery["policy"]=="paused"))


def retry_notice(store, deck, room, link_id, task):
    """Re-arm only a proven unsent notification. Never create a message."""
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        binding=link.require_owner(db,deck,room,link_id)
        check(binding["state"]=="bound" and binding["host"] in ("WorkBuddy","Codex") and
              binding["wake_endpoint"]==("workbuddy:window" if binding["host"]=="WorkBuddy" else endpoint()),
              "原聊天连接已变化，请检查接收设置")
        signal=chat_delivery.notice(db,binding)
        check(signal.get("task")==task and signal.get("reason")=="unavailable" and
              not agent_stops.pending(db,link_id),"接收状态已变化，未重复提醒")
        if binding["host"]=="WorkBuddy":
            _attempt(db,task,"manual_retry",time.time())
        db.execute("DELETE FROM chat_notices WHERE task=?",(task,))
        db.execute("UPDATE session_messages SET wake='ready',retry_at=0 WHERE id=? AND link=?",
                   (task,link_id))
        link.touch(db,link_id)
    return {}


def _refresh_once(db,item):
    # Only the first missed proof on a fresh, unsent queue head. An ambiguous
    # invoke or the delayed follow-up must never trigger an activation.
    if (item["host"]!="WorkBuddy" or item["wake"]!="unavailable" or
            item["policy"]!="bridge" or item["failures"]!=1):
        return False
    # A minimized window couldn't be inspected. Its delay must not consume
    # the short search opportunity after the first real inspection.
    history=db.execute("""SELECT stage,started FROM chat_notice_attempts
                          WHERE task=? AND stage!='window_minimized'
                          ORDER BY seq DESC LIMIT 5""",(item["id"],)).fetchall()
    if not (0<len(history)<5 and history[0]["stage"]=="proof_missing"
            and 0<=time.time()-history[-1]["started"]<30
            and all(row["stage"] in ("busy","locked","launch_failed") for row in history[1:])):
        return False
    # Claim under the same transaction as the queue head, not via the
    # bounded attempt history, which can roll over during a long wait.
    return db.execute("INSERT OR IGNORE INTO chat_notice_refresh(task) VALUES(?)",(item["id"],)).rowcount==1


def dispatch_one(store,probe=None):
    with store.db() as db:
        if not _due(db):return
        db.execute("BEGIN IMMEDIATE")
        item=_due(db)
        if not item:return
        db.execute("UPDATE session_messages SET wake='dispatching' WHERE id=?",(item["id"],))
        agent_stops.bind_turn(db, item)
        refresh=_refresh_once(db,item)
        seq=_attempt(db,item["id"],"dispatching",time.time()) if item["host"]=="WorkBuddy" else None
        db.execute("""INSERT INTO chat_notices(task,stage,updated) VALUES(?,'dispatching',?)
                    ON CONFLICT(task) DO UPDATE SET stage=excluded.stage,updated=excluded.updated""",
                   (item["id"],time.time()))
        link.touch(db,item["link"])
    # A successful Invoke is not a receive. After a full minute with no
    # claim, allow ONE follow-up in the already visible, verified original chat.
    followup=item["wake"]=="sent"
    receipt = {}
    outcome="uncertain"
    try:
        if item["host"]=="WorkBuddy":
            if followup:
                # Only the exact notice in this chat counts, never merely a
                # matching title, receipt from another job or an untrusted draft.
                args=("notify",link.digest(item["id"]),item["id"],"")
            else:
                proof=window_proofs(store,item["link"],item["proof_hash"])
                args=("refresh" if refresh else "notify",proof,item["id"],item["label"])
            if followup or item["policy"]=="bridge" or item["failures"]>=chat_delivery.NOTICE_LIMIT:
                args+= (lambda:_still_pending(store,item,seq),)
                if probe is not None:
                    args+=(probe,)
            outcome=workbuddy(*args)
        else:
            outcome=invoke("notify",item["thread"],task=item["id"],receipt=receipt)
    except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
        # An exception after dispatch cannot establish non-delivery.
        pass
    safe={"locked","launch_failed","window_missing","not_loaded","unavailable"}
    if item["host"]=="WorkBuddy":
        safe.update(("proof_missing","controls_missing","preflight_failed"))
    diagnostic=None
    if refresh and outcome in {"refresh_no_pane","refresh_no_range","refresh_no_scroll",
                               "refresh_not_foreground","refresh_not_found"}:
        diagnostic=outcome
        outcome="proof_missing"
    minimized=item["host"]=="WorkBuddy" and outcome=="window_minimized"
    if minimized:
        # No input was possible. Never downgrade an earlier submitted notice.
        diagnostic="window_minimized"
        outcome="busy"
    stage=outcome if outcome in safe | {"sent","busy","uncertain"} else "uncertain"
    wake="unavailable" if stage in safe else stage
    failures=item["failures"]+1 if wake=="unavailable" else 0
    delay=(1,3,6,12)[min(3,failures-1)] if failures else (3 if item["host"]=="WorkBuddy" else 5)
    if item["host"]=="WorkBuddy" and failures>=chat_delivery.NOTICE_LIMIT:
        # Retry the same head without polling the model. Cap activity during long outages.
        delay=chat_delivery.RECOVERY_MIN if failures<=8 else (15 if failures<=12 else 30)
    result_stage="window_minimized" if minimized else stage
    if followup:
        if stage=="sent":
            result_stage="followup_sent"
        elif stage=="busy" or stage in safe:
            # Do not downgrade the first notice or allow a blind normal retry.
            result_stage,wake,failures,delay="checking_receipt","sent",0,10
        stage="followup_"+stage
        if minimized:diagnostic="followup_minimized"
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if receipt.get("turn"):
            db.execute("UPDATE client_turns SET turn=? WHERE task=? AND link=?",
                       (receipt["turn"],item["id"],item["link"]))
        now=time.time()
        if seq is not None:
            db.execute("UPDATE chat_notice_attempts SET stage=?,finished=? WHERE task=? AND seq=?",
                       (diagnostic or stage,now,item["id"],seq))
        changed=db.execute("UPDATE session_messages SET wake=?,retry_at=? WHERE id=? AND wake='dispatching'",
                           (wake,now+delay,item["id"]))
        if changed.rowcount:
            if refresh and minimized:
                db.execute("DELETE FROM chat_notice_refresh WHERE task=?",(item["id"],))
            db.execute("UPDATE chat_notices SET failures=?,stage=?,updated=? WHERE task=?",
                       (failures,result_stage,now,item["id"]))
            link.touch(db,item["link"])


def watch(store, stop, incoming=None):
    probe=WindowProbe()
    try:
        _watch(store,stop,incoming,probe)
    finally:
        probe.close()


def _watch(store,stop,incoming,probe):
    while not stop.is_set():
        if incoming is None:
            if stop.wait(1.5):return
        else:
            incoming.wait(1.5)
            incoming.clear()
            if stop.is_set():return
        try:
            probe.expire()
            chat_delivery.verify_in_editor(store)
            dispatch_one(store,probe)
        except Exception:
            # A pending message remains readable through MCP even if the notification fails.
            if stop.wait(3):return
