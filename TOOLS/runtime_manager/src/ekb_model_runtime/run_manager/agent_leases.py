"""Host-agent reservations. The host owns the agents; the task manager owns their leases."""
import json
import re
import time

from .common import RunManagerError
from .process import process_identity

TTL_SECONDS = 300
MAX_AGENTS = 3
DDL = """
CREATE TABLE IF NOT EXISTS agent_leases(
 id TEXT PRIMARY KEY, task TEXT NOT NULL, workspace TEXT NOT NULL, work_key TEXT NOT NULL,
 state TEXT NOT NULL, expires REAL NOT NULL, updated REAL NOT NULL, reason TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS agent_work_owner ON agent_leases(workspace, work_key)
 WHERE state IN ('ACTIVE','DRAINING');
CREATE INDEX IF NOT EXISTS agent_task_state ON agent_leases(task,state);
CREATE INDEX IF NOT EXISTS agent_state_expiry ON agent_leases(state,expires);
CREATE TABLE IF NOT EXISTS agent_calls(call TEXT PRIMARY KEY, lease TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS agent_calls_by_lease ON agent_calls(lease);
CREATE TRIGGER IF NOT EXISTS forget_agent_call AFTER DELETE ON task_calls
 BEGIN DELETE FROM agent_calls WHERE call=OLD.id; END;
"""


def reap(db, now):
    """A timed-out agent cannot reacquire ownership while its last call is writing."""
    candidates = db.execute("""SELECT id,state FROM agent_leases
        WHERE state='DRAINING' OR (state='ACTIVE' AND expires<=?)""", (now,)).fetchall()
    for lease in candidates:
        active = False
        for call in db.execute("""SELECT c.id,c.identity FROM task_calls c
                JOIN agent_calls a ON a.call=c.id WHERE a.lease=?""", (lease["id"],)).fetchall():
            previous = json.loads(call["identity"])
            current = process_identity(previous["pid"])
            if current is None or (current.get("created") and current["created"] != previous["created"]):
                db.execute("DELETE FROM task_calls WHERE id=?", (call["id"],))
            else:
                active = True
        if not active:
            end_state = "RELEASED" if lease["state"] == "DRAINING" else "EXPIRED"
            db.execute("UPDATE agent_leases SET state=?,updated=? WHERE id=?", (end_state, now, lease["id"]))


def capacity(manager):
    if manager.registry.get("adaptive_dispatch") is True:
        return manager.capacity()
    return {"suggested_agent_limit": MAX_AGENTS, "reasons": ["LEGACY_AGENT_LIMIT"]}


def summary(db, task, workspace, budget):
    active = db.execute("""SELECT id,work_key,state,expires FROM agent_leases
        WHERE task=? AND state IN ('ACTIVE','DRAINING') ORDER BY updated""", (task,)).fetchall()
    last = db.execute("""SELECT id,work_key,state,updated,reason FROM agent_leases WHERE task=?
        AND state IN ('EXPIRED','RELEASED') ORDER BY updated DESC LIMIT 3""", (task,)).fetchall()
    total, local = db.execute("""SELECT count(*),count(CASE WHEN workspace=? THEN 1 END)
        FROM agent_leases WHERE state IN ('ACTIVE','DRAINING')""", (workspace,)).fetchone()
    limit = max(0, min(MAX_AGENTS, budget["suggested_agent_limit"]))
    return {"limit": limit, "global_active": total, "workspace_active": local, "available": max(0, limit-total),
            "active": [dict(row) for row in active], "recent_closed": [dict(row) for row in last],
            "lease_seconds": TTL_SECONDS, "capacity": budget}


def validate_token(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise RunManagerError("INVALID_AGENT_LEASE_ID")
    return value


def key_for(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 256 or not value.isprintable():
        raise RunManagerError("INVALID_AGENT_WORK_KEY")
    return value.strip().casefold()


def operation(manager, task_row, action, args):
    token = validate_token(args.get("agent_lease_id"))
    task, workspace = task_row["id"], task_row["workspace"]
    budget = capacity(manager) if action == "claim_agent" and task_row["state"] == "OPEN" else None
    now = time.time()
    with manager.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        reap(db, now)
        prior = db.execute("SELECT * FROM agent_leases WHERE id=?", (token,)).fetchone()
        if prior and prior["task"] != task:
            raise RunManagerError("AGENT_LEASE_TASK_MISMATCH")
        if action == "claim_agent":
            key = key_for(args.get("work_key"))
            if task_row["state"] != "OPEN":
                return {"granted": False, "reason": "TASK_RUN_NOT_OPEN"}
            if prior:
                if prior["work_key"] != key:
                    raise RunManagerError("AGENT_LEASE_KEY_MISMATCH")
                if prior["state"] != "ACTIVE" or prior["expires"] <= now:
                    return {"granted": False, "reason": "AGENT_LEASE_FINISHED"}
            else:
                owner = db.execute("""SELECT 1 FROM agent_leases WHERE workspace=? AND work_key=?
                    AND state IN ('ACTIVE','DRAINING')""", (workspace,key)).fetchone()
                if owner:
                    return {"granted": False, "reason": "WORK_KEY_BUSY"}
                slots = summary(db, task, workspace, budget)
                if not slots["available"]:
                    return {"granted": False, "reason": "AGENT_CAPACITY", "agents": slots}
                db.execute("INSERT INTO agent_leases VALUES(?,?,?,?,'ACTIVE',?,?,NULL)",
                           (token,task,workspace,key,now+TTL_SECONDS,now))
        elif not prior:
            raise RunManagerError("UNKNOWN_AGENT_LEASE")
        elif action == "heartbeat_agent":
            if prior["state"] != "ACTIVE" or task_row["state"] != "OPEN" or prior["expires"] <= now:
                raise RunManagerError("AGENT_LEASE_NOT_RENEWABLE")
            db.execute("UPDATE agent_leases SET expires=?,updated=? WHERE id=?", (now+TTL_SECONDS, now, token))
        elif action == "release_agent" and prior["state"] == "ACTIVE":
            reason = args.get("reason")
            if reason is not None and (not isinstance(reason,str) or len(reason)>512):
                raise RunManagerError("INVALID_AGENT_RELEASE_REASON")
            db.execute("UPDATE agent_leases SET state='DRAINING',updated=?,reason=? WHERE id=?", (now, reason, token))
            reap(db, now)
        row = db.execute("SELECT id,work_key,state,expires FROM agent_leases WHERE id=?", (token,)).fetchone()
        return {"granted": row["state"] == "ACTIVE", "lease": dict(row)}


def attach_call(db, task, call_id, lease_id, work_key=None):
    token = validate_token(lease_id)
    now = time.time()
    lease = db.execute("SELECT * FROM agent_leases WHERE id=? AND task=?", (token,task)).fetchone()
    if not lease or lease["state"] != "ACTIVE" or lease["expires"] <= now:
        raise RunManagerError("AGENT_LEASE_EXPIRED_OR_UNKNOWN")
    if work_key is not None and key_for(work_key) != lease["work_key"]:
        raise RunManagerError("AGENT_LEASE_KEY_MISMATCH")
    db.execute("INSERT INTO agent_calls VALUES(?,?)", (call_id,token))
    db.execute("UPDATE agent_leases SET expires=?,updated=? WHERE id=?", (now+TTL_SECONDS,now,token))
