"""Claude Code Monitor source. Only queued heads are signalled, without message content.

The watch is launched by the paired chat with its own tool permissions. It
has no MCP credential. Only session_receive can claim work. Run with -I so
a file in the current project cannot shadow a standard-library import.
"""
import hashlib
import hmac
from pathlib import Path
import secrets
import shlex
import sqlite3
import sys
import time

STALE = 10
BEAT = 2
CHECK = .6
NOTICE_GRACE = 60
# One recovery signal if the client did not claim the same queued head.
RECHECK = 60
RENEW = 28 * 60


def ticket(token_hash):
    return hashlib.sha256(("keye-notify-v1:" + token_hash).encode("ascii")).hexdigest()


def offer(store, link, credential):
    # This command is always produced from local paths, never from slide data.
    paths = [Path(sys.executable).resolve(), Path(__file__).resolve(), store.path.resolve()]
    if any("\n" in str(p) or "\r" in str(p) for p in paths):
        return None
    python, script, db = (p.as_posix() for p in paths)
    return {"command": shlex.join([python, "-I", "-B", "-X", "utf8", script, db, link,
                                    ticket(hashlib.sha256(credential.encode("utf8")).hexdigest())]),
            "timeout_ms": 1800000, "description": "可页新留言 #" + link[:6].upper()}


def active(row, now):
    return bool(row and row["policy"] == "watch" and row["expected"]
                and now - STALE < row["refreshed"] <= now + 1)


def status(row):
    now = time.time()
    if not active(row, now):
        return {"mode": "manual", "reason": "stopped"}
    if row["deadline"] and now >= row["deadline"]:
        return {"mode": "manual", "reason": "delayed"}
    return {"mode": "monitor"}


def attach(db, link, key, owner):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT d.*,l.token_hash FROM chat_delivery d
             JOIN session_links l ON d.link=l.id WHERE d.link=? AND l.state='bound'
             AND l.host='Claude Code' AND l.wake_endpoint=''""", (link,)).fetchone()
        now = time.time()
        if (not row or row["policy"] not in ("once", "watch") or active(row, now)
                or not hmac.compare_digest(ticket(row["token_hash"]), key)):
            return False
        db.execute("""UPDATE chat_delivery SET expected=?,policy='watch',refreshed=?,
                     deadline=0,waiter='',reason='ready' WHERE link=?""", (owner, now, link))
        return True


def detach(db, link, owner):
    with db:
        db.execute("""UPDATE chat_delivery SET policy='once',expected='',refreshed=0,
                    reason='stopped',deadline=0 WHERE link=? AND policy='watch' AND expected=?""",
                   (link, owner))


def head(db, link):
    # Never skip an unacknowledged message or a stop barrier (agent_stops.OPEN).
    job = db.execute("""SELECT id,state FROM session_messages WHERE link=?
            AND state IN ('queued','offered','received')
            AND NOT EXISTS(SELECT 1 FROM client_stops WHERE link=?
                AND phase IN ('requested','running','receipt','manual'))
            ORDER BY rowid LIMIT 1""", (link, link)).fetchone()
    return job["id"] if job and job["state"] == "queued" else None


def watch(db, link, key):
    db.row_factory = sqlite3.Row
    owner = secrets.token_hex(16)
    if not attach(db, link, key, owner):
        return
    label = link[:6].upper()
    started = beat = time.monotonic()
    previous = None
    retry_at = None
    try:
        while True:
            now = time.monotonic()
            # Most ticks are read-only. Recheck ownership and head together
            # under the write lock before notifying, including after sleep.
            current = head(db, link)
            if current != previous or now - beat >= BEAT:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    current = head(db, link)
                    changed = db.execute("""UPDATE chat_delivery SET refreshed=?,
                        deadline=CASE WHEN ? THEN ? ELSE deadline END
                        WHERE link=? AND policy='watch' AND expected=?""",
                        (time.time(), current != previous, time.time()+NOTICE_GRACE if current else 0,
                         link, owner))
                    if not changed.rowcount:
                        return
                beat = now
                # Re-evaluate the current head under the same lock as lease renewal
                # above. A claimed/replaced item never inherits a pending reminder.
                if current != previous:
                    retry_at = now + RECHECK if current else None
                    if current:
                        print("KEYE_MESSAGE #" + label, flush=True)
                elif current and retry_at is not None and now >= retry_at and now-started < RENEW-BEAT:
                    retry_at = None
                    print("KEYE_MESSAGE #" + label, flush=True)
                previous = current
                if now - started >= RENEW:
                    detach(db, link, owner)
                    print("KEYE_RENEW #" + label, flush=True)
                    return
            time.sleep(CHECK)
    finally:
        detach(db, link, owner)


if __name__ == "__main__":
    from contextlib import closing
    path, link, key = sys.argv[1:]
    try:
        with closing(sqlite3.connect(Path(path).as_uri()+"?mode=rw", uri=True, timeout=4)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            watch(db, link, key)
    except (OSError, sqlite3.Error, ValueError):
        sys.exit(1)
