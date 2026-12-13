"""Read only the ending of the paired WorkBuddy transcript, never search other chats."""
import json
from pathlib import Path
import re
import time


def transcript(thread):
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", thread):
        return
    root = Path.home() / ".workbuddy" / "projects"
    if not root.is_dir() or root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        return
    root = root.resolve()
    matches = []
    for project in root.iterdir():
        if project.is_symlink() or getattr(project, "is_junction", lambda: False)():
            continue
        f = project / (thread + ".jsonl")
        if f.is_file() and not f.is_symlink() and f.resolve().parent.parent == root:
            matches.append(f)
    if len(matches) == 1:
        return matches[0]


def inspect(path, row):
    if not path or not row["started"]:
        return "mismatch"
    expected = "可页有新留言（" + row["task"] + "）。请按本会话的绑定取件、确认并提交修改，完成后结束本轮。"
    status = "mismatch"
    try:
        # Bound the amount of local history read, including long tool results.
        with path.open("rb") as f:
            offset = max(0, f.seek(0, 2) - 8 * 1024 * 1024)
            f.seek(offset)
            if offset:
                f.readline(8 * 1024 * 1024)
            tail = f.read(8 * 1024 * 1024 + 1)
        if len(tail) > 8 * 1024 * 1024:
            return "uncertain"
        for line in tail.splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("type") == "message" and entry.get("role") == "user":
                status = "mismatch"
                if entry.get("sessionId") != row["thread"] or entry.get("timestamp", 0) / 1000 < row["started"] - 3:
                    continue
                parts = entry.get("content")
                if not isinstance(parts, list) or not parts:
                    continue
                value = parts[-1].get("text", "").strip()
                if value in (expected, "<user_query>" + expected + "</user_query>"):
                    status = "running"
            elif entry.get("type") == "acp-terminal-state" and status == "running":
                reason = entry.get("stopReason")
                if reason in ("cancelled", "canceled", "aborted", "interrupted", "user_cancelled"):
                    status = "interrupted"
                elif reason in ("end_turn", "max_tokens", "refusal", "error"):
                    status = "ended"
                else:
                    status = "uncertain"
    except (OSError, TypeError, ValueError, AttributeError):
        return "uncertain"
    return status


def stop(store, row, invoke):
    """Verify the latest user turn again just before invoking a specific stop button."""
    path = transcript(row["thread"])
    def verify():
        status = inspect(path, row)
        if status != "running":
            return status
        with store.db() as db:
            current = db.execute("""SELECT 1 FROM client_stops s JOIN session_links l ON l.id=s.link
                WHERE s.task=? AND s.lease=? AND s.phase='running' AND s.deadline>?
                AND l.thread=? AND l.wake_endpoint='workbuddy:window' AND l.state='bound'""",
                (row["task"], row["lease"], time.time(), row["thread"])).fetchone()
        return "running" if current else "mismatch"

    status = verify()
    if status != "running":
        return status
    result = invoke(verify)
    if result not in ("invoked", "idle", "uncertain"):
        return result
    deadline = time.monotonic() + 2.5
    while True:
        state = inspect(path, row)
        if state in ("ended", "interrupted", "mismatch"):
            return state
        if time.monotonic() >= deadline:
            # An observed transition from Stop to an idle composer is a second
            # source of completion evidence. A click on its own is not.
            return "ended" if result == "idle" and state == "running" else "uncertain"
        time.sleep(.12)
