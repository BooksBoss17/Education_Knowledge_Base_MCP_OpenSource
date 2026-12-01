"""Durable host-side handoff for one Codex session. Input and output are JSON."""
import argparse
import json
import re
import sqlite3
import sys
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    token TEXT PRIMARY KEY, task TEXT NOT NULL, capture TEXT NOT NULL,
    batch TEXT NOT NULL, work_key TEXT NOT NULL, stage TEXT NOT NULL,
    host_ref TEXT, exited INTEGER NOT NULL DEFAULT 0,
    receipt TEXT, retirement TEXT, created_at REAL NOT NULL, launch_at REAL,
    started_at REAL, delivered_at REAL, exit_at REAL, retired_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS open_batch ON attempts(task,batch)
    WHERE retirement IS NULL;
CREATE INDEX IF NOT EXISTS unexited ON attempts(stage)
    WHERE exited=0 AND retirement IS NULL;
CREATE TABLE IF NOT EXISTS stops (
    task TEXT NOT NULL, capture TEXT NOT NULL, PRIMARY KEY(task,capture)
);
"""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("expected a task, capture or lease UUID in lowercase hex")
    return value


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
        raise ValueError("invalid batch or work key")
    return value.strip()


def host_name(token):
    return "ekb_" + token


def admission(db, req, needs_lease):
    managed = req["managed"]
    if managed["state"] != "OPEN" or db.execute(
        "SELECT 1 FROM stops WHERE task=? AND capture=?", (req["task"], req["capture"])
    ).fetchone():
        return "stopped"
    if managed.get("task_run_id") != req["task"] or managed.get("capture_id") != req["capture"]:
        return "inspect_task"
    agents = managed["agents"]
    if needs_lease and agents["available"] <= 0:
        return "wait_lease"
    active = req.get("host_active")
    limit = req.get("host_limit")
    if not isinstance(active, list) or type(limit) is not int or limit < 0:
        return "inspect_host"
    occupied = {label(name).removeprefix("/root/") for name in active if name != "/root"}
    for row in db.execute(
        "SELECT token,host_ref FROM attempts WHERE stage IN ('launching','started') "
        "AND exited=0 AND retirement IS NULL"
    ):
        name = host_name(row["token"])
        ref = (row["host_ref"] or "").removeprefix("/root/")
        if name not in occupied and ref not in occupied:
            occupied.add(name)
    if len(occupied) >= min(3, limit, agents["limit"]):
        return "wait_host"
    return None


def dispatch(db, req):
    task = identifier(req["task"])
    capture = identifier(req["capture"])
    op = req["op"]
    if op == "stop":
        db.execute("INSERT OR IGNORE INTO stops VALUES(?,?)", (task, capture))
        return {"action": "stopped"}
    if op == "status":
        rows = db.execute("SELECT * FROM attempts WHERE task=? AND retirement IS NULL "
                          "AND (receipt IS NULL OR exited=0) ORDER BY rowid", (task,))
        return {"attempts": [dict(row) for row in rows],
                "stopped": bool(db.execute("SELECT 1 FROM stops WHERE task=? AND capture=?",
                                           (task, capture)).fetchone())}
    if op == "intent":
        batch = label(req["batch"])
        key = label(req["work_key"]).casefold()
        row = db.execute("SELECT * FROM attempts WHERE task=? AND batch=? AND retirement IS NULL",
                         (task, batch)).fetchone()
        if row:
            if row["work_key"] != key:
                raise ValueError("batch identity changed")
            if row["receipt"]:
                return {"action": "sealed", "receipt_sha256": row["receipt"]}
            if row["stage"] != "intent" or row["capture"] != capture:
                return {"action": "reconcile", "attempt": dict(row)}
            # An earlier claim may have succeeded even if its reply was lost.
            # Re-query the same token even when that claim occupied the last lease.
            reason = admission(db, req, False)
            return {"action": reason or "claim", "token": row["token"], "host_name": host_name(row["token"])}
        reason = admission(db, req, True)
        if reason:
            return {"action": reason}
        token = uuid.uuid4().hex
        db.execute("INSERT INTO attempts(token,task,capture,batch,work_key,stage,created_at) "
                   "VALUES(?,?,?,?,?,'intent',?)", (token,task,capture,batch,key,time.time()))
        return {"action": "claim", "token": token, "host_name": host_name(token)}

    token = identifier(req["token"])
    row = db.execute("SELECT * FROM attempts WHERE token=? AND task=? AND capture=?",
                     (token,task,capture)).fetchone()
    if not row:
        raise ValueError("unknown attempt for this task and capture")
    if row["retirement"]:
        return {"action": "retired", "reason": row["retirement"]}
    if op == "launch":
        if row["stage"] != "intent":
            return {"action": "reconcile", "attempt": dict(row)}
        lease = req["lease"]
        if (lease["id"], lease["work_key"], lease["state"]) != (token,row["work_key"],"ACTIVE"):
            return {"action": "inspect_lease"}
        if lease["expires"] <= time.time():
            return {"action": "inspect_lease"}
        reason = admission(db,req,False)
        if reason:
            return {"action": reason}
        db.execute("UPDATE attempts SET stage='launching',launch_at=? WHERE token=?", (time.time(),token))
        return {"action": "spawn", "host_name": host_name(token), "token": token}
    if op in ("started", "exit", "delivered"):
        if row["stage"] not in ("launching","started"):
            raise ValueError("attempt has not been launched")
        if op == "started":
            ref = label(req["host_ref"])
            if row["host_ref"] and row["host_ref"] != ref:
                raise ValueError("conflicting host identity")
            db.execute("UPDATE attempts SET stage='started',host_ref=?,started_at=COALESCE(started_at,?) "
                       "WHERE token=?", (ref,time.time(),token))
        elif op == "exit":
            db.execute("UPDATE attempts SET exited=1,exit_at=COALESCE(exit_at,?) WHERE token=?", (time.time(),token))
        else:
            digest = req["receipt_sha256"]
            if not re.fullmatch("[a-f0-9]{64}",digest) or row["receipt"] not in (None,digest):
                raise ValueError("invalid or conflicting receipt")
            db.execute("UPDATE attempts SET receipt=?,delivered_at=COALESCE(delivered_at,?) "
                       "WHERE token=?", (digest,time.time(),token))
        return {"action": "recorded"}
    if op == "retire":
        lease = req["lease"]
        if lease is None:
            # An unlaunched intent can survive a pause before the first claim.
            # A completed capture cannot admit a late claim for this attempt.
            observed = req["managed"]
            if not (row["stage"]=="intent" and observed["task_run_id"]==task
                    and observed["state"] in ("PAUSED","CANCELLED","COMPLETED")
                    and observed["capture_id"]==capture and observed["agent_lease"] is None):
                raise ValueError("verify the capture ended without a lease")
        elif lease["id"] != token or lease["work_key"] != row["work_key"] or lease["state"] not in ("EXPIRED","RELEASED"):
            raise ValueError("terminal lease proof required")
        if row["receipt"] or (row["stage"] != "intent" and not row["exited"]
                              and not (row["stage"]=="launching" and req.get("spawn_rejected") is True)):
            raise ValueError("reconcile the host and result before retry")
        db.execute("UPDATE attempts SET retirement=?,retired_at=? WHERE token=?",
                   (label(req["reason"]),time.time(),token))
        return {"action": "retired"}
    raise ValueError("unknown operation")


@contextmanager
def journal(path):
    """Open once per coordinating process; commit each decision before returning it."""
    with closing(sqlite3.connect(path, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        # Busy handling applies only before opening the dispatch transaction.
        deadline = time.monotonic() + 10
        delay = .005
        while True:
            try:
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    db.execute("PRAGMA journal_mode=WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                remaining = deadline - time.monotonic()
                if (getattr(exc, "sqlite_errorcode", 0) & 255) != sqlite3.SQLITE_BUSY or remaining <= 0:
                    raise
                time.sleep(min(delay, remaining))
                delay = min(.05, delay * 2)
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript(SCHEMA)
        yield db


def handle(database, request):
    if isinstance(database, sqlite3.Connection):
        # Host observations can be reconstructed from the durable launch intent and host
        # handle after power loss. Keep ownership, pause and content receipts fully synced.
        mode = "NORMAL" if request["op"] in ("started", "exit", "status") else "FULL"
        database.execute("PRAGMA synchronous=" + mode)
        with database:
            database.execute("BEGIN IMMEDIATE")
            return dispatch(database, request)
    with journal(database) as db:
        return handle(db, request)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal",type=Path)
    parser.add_argument("--stream",action="store_true",help="process one JSON request per line")
    args=parser.parse_args()
    with journal(args.journal) as db:
        requests = (json.loads(line) for line in sys.stdin) if args.stream else [json.load(sys.stdin)]
        for request in requests:
            print(json.dumps(handle(db, request), ensure_ascii=False), flush=True)

