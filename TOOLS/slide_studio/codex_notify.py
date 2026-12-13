"""Optional notification for an explicitly verified live Codex app-server thread."""
import json
import os
from pathlib import Path
import re
import client_runtime
import subprocess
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
        link.require_owner(db,deck,room,link_id)
        check(not row["wake_endpoint"].startswith("private:"), "专用会话不使用窗口通知")
        check(not agent_stops.pending(db,link_id), "请先确认原客户端停止")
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
    return ",".join([first]+[link.digest(r["id"]) for r in rows])

def workbuddy(mode, proof, message_id, label=""):
    helper=Path(__file__).with_name("WorkBuddyDelivery.exe")
    if not helper.is_file() or not proof:
        return "unavailable"
    try:
        with subprocess.Popen([str(helper),mode,proof,message_id,label],stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="ascii",
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as child:
            try:
                if mode=="notify" and os.name=="nt":
                    import ctypes
                    ctypes.windll.user32.AllowSetForegroundWindow(child.pid)
                output,_=child.communicate("ready\n",timeout=10)
                return output.strip() if child.returncode==0 else "uncertain"
            finally:
                if child.poll() is None:child.kill();child.communicate()
    except (OSError,subprocess.TimeoutExpired):
        return "uncertain" if mode=="notify" else "unavailable"


def stop_workbuddy(store, row):
    import threading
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


def dispatch_one(store):
    now=time.time()
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        item=db.execute("""
            SELECT m.id,m.link,l.thread,l.host,l.proof_hash,l.label,l.wake_endpoint FROM session_messages m JOIN session_links l ON l.id=m.link
             WHERE l.state='bound' AND (l.wake_endpoint=? OR (l.host='WorkBuddy' AND l.wake_endpoint='workbuddy:window')) AND m.state='queued'
               AND m.wake IN ('ready','busy','unavailable') AND m.retry_at<=?
               AND NOT EXISTS (SELECT 1 FROM session_messages prior WHERE prior.link=m.link
                     AND prior.rowid<m.rowid AND prior.state IN ('queued','received','offered'))
             ORDER BY m.rowid LIMIT 1
        """,(endpoint(),now)).fetchone()
        if not item:return
        db.execute("UPDATE session_messages SET wake='dispatching' WHERE id=?",(item["id"],))
        agent_stops.bind_turn(db, item)
        link.touch(db,item["link"])
    receipt = {}
    if item["host"]=="WorkBuddy":
        proof=window_proofs(store,item["link"],item["proof_hash"])
        outcome=workbuddy("notify",proof,item["id"],item["label"])
    else:
        outcome=invoke("notify",item["thread"],task=item["id"],receipt=receipt)
    if outcome=="not_loaded":outcome="unavailable"
    if outcome not in {"sent","busy","unavailable","uncertain"}:outcome="uncertain"
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if receipt.get("turn"):
            db.execute("UPDATE client_turns SET turn=? WHERE task=? AND link=?",
                       (receipt["turn"],item["id"],item["link"]))
        db.execute("UPDATE session_messages SET wake=?,retry_at=? WHERE id=? AND wake='dispatching'",
                   (outcome,now+(5 if item["host"]=="WorkBuddy" else 12 if outcome=="busy" else 40),item["id"]))
        link.touch(db,item["link"])


def watch(store, stop, incoming=None):
    while not stop.is_set():
        if incoming is None:
            if stop.wait(1.5):return
        else:
            incoming.wait(1.5)
            incoming.clear()
            if stop.is_set():return
        try:
            # Most workspaces never enable wake-up. Keep their shared DB read-only when idle.
            with store.db() as db:
                enabled=db.execute("""SELECT 1 FROM session_messages m JOIN session_links l ON m.link=l.id
                    WHERE m.state='queued' AND m.retry_at<=? AND l.state='bound'
                    AND (l.wake_endpoint=? OR (l.host='WorkBuddy' AND l.wake_endpoint='workbuddy:window')) LIMIT 1""",
                    (time.time(),endpoint())).fetchone()
            if enabled:dispatch_one(store)
        except Exception:
            # A pending message remains readable through MCP even if the notification fails.
            if stop.wait(3):return
