"""Opt-in native streaming clients. Each transport belongs to exactly one slide chat."""
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time

from deck import uid


def _installed(root, pattern):
    def version(path):
        return tuple(map(int, re.findall(r"\d+", path.relative_to(root).parts[0])))
    files = (p for p in root.glob(pattern) if p.is_file() and p.resolve().is_relative_to(root.resolve()))
    return max(files, key=version, default=None)


def _codex_app():
    """Resolve the current user's registered Codex package without executing a shell."""
    if os.name != "nt":
        return None
    import ctypes as ct
    count, length = ct.c_uint32(), ct.c_uint32()
    family = "OpenAI.Codex_2p2nqsd0c76g0"
    try:
        lookup = ct.windll.kernel32.GetPackagesByPackageFamily
        locate = ct.windll.kernel32.GetPackagePathByFullName
        if lookup(family, ct.byref(count), None, ct.byref(length), None) != 122:
            return None
        if not 0 < count.value <= 128 or not 0 < length.value <= 65536:
            return None
        names = (ct.c_wchar_p * count.value)()
        buffer = ct.create_unicode_buffer(length.value)
        if lookup(family, ct.byref(count), names, ct.byref(length), buffer):
            return None
        def version(value):
            return tuple(int(n) for n in re.findall(r"\d+",value.split("_")[1]))
        for name in sorted(filter(None, names),key=version,reverse=True):
            size = ct.c_uint32()
            if locate(name, ct.byref(size), None) != 122 or not 0 < size.value <= 32768:
                continue
            path = ct.create_unicode_buffer(size.value)
            if not locate(name, ct.byref(size), path):
                exe = Path(path.value)/"app/resources/codex.exe"
                if exe.is_file():
                    return str(exe)
    except (OSError, AttributeError, IndexError, ValueError):
        return None
    return None


def codex_path():
    return shutil.which("codex.exe" if os.name == "nt" else "codex") or _codex_app()


def node_path():
    node = shutil.which("node.exe" if os.name == "nt" else "node")
    if node or os.name != "nt":
        return node
    # Explorer-launched processes do not inherit a shell's fnm_multishells PATH.
    roaming = Path(os.environ.get("APPDATA") or Path.home()/"AppData/Roaming")
    root = Path(os.environ.get("FNM_DIR") or roaming/"fnm")
    if not root.is_absolute():
        return None
    versions = root/"node-versions"
    preferred = root/"aliases/default/node.exe"
    if preferred.is_file() and preferred.resolve().is_relative_to(versions.resolve()):
        return str(preferred.resolve())
    other = _installed(versions, "v[0-9]*/installation/node.exe")
    return str(other) if other else None


def commands():
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()/"AppData/Local"))
    result = {}
    claude = shutil.which("claude.exe" if os.name == "nt" else "claude")
    if not claude:
        claude = _installed(local/"Claude-3p/claude-code", "*/*/claude.exe")
    if claude:
        result["Claude Code"] = [str(claude)]
    node = node_path()
    if node:
        for root in [Path(os.environ.get("ProgramFiles", "C:/Program Files")), local/"Programs"]:
            cli = _installed(root/"WorkBuddy/versions", "*/resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs")
            if cli:
                result["WorkBuddy"] = [node, str(cli)]
                break
    args = ["-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
            "--no-session-persistence", "--strict-mcp-config", "--tools", "", "--setting-sources", ""]
    result = {host: cmd + args for host, cmd in result.items()}
    codex = codex_path()
    if codex:
        options = ["apps","plugins","hooks","shell_tool","multi_agent","image_generation","unified_exec",
                   "computer_use","browser_use","view_image","code_mode_host","mcp_connection_sharing","goals"]
        result["Codex"] = [codex,"app-server","--stdio","-c",'web_search="disabled"']
        for option in options:
            result["Codex"].extend(["-c","features."+option+"=false"])
    return result


class Offline(Exception):
    pass


class Cancelled(Exception):
    def __init__(self, outcome):
        self.outcome = outcome


class Streaming:
    """Only one caller may send. An interrupt must finish before another prompt starts."""
    require_init = False

    def __init__(self, command, cwd):
        self.events = queue.Queue(maxsize=64)
        self.inputs = queue.Queue(maxsize=8)
        self.closed = threading.Event()
        self.process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.writer = threading.Thread(target=self._write, daemon=True)
        self.writer.start()

    def _use(self, data):
        return data.get("type") in ("result", "control_response", "control_request")

    def _write(self):
        try:
            while not self.closed.is_set():
                try:
                    line = self.inputs.get(timeout=.2)
                except queue.Empty:
                    continue
                self.process.stdin.write(line)
                self.process.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.process.stdin.close()
            except OSError:
                pass

    def _read(self):
        def put(value):
            while not self.closed.is_set():
                try:
                    self.events.put(value, timeout=.2)
                    return
                except queue.Full:
                    continue
        try:
            while not self.closed.is_set():
                line = self.process.stdout.readline(8*1024*1024)
                if not line or not line.endswith(b"\n"):
                    return
                try:
                    data = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(data, dict) and self._use(data):
                    put(data)
        except (OSError, ValueError):
            pass
        finally:
            put(None)

    def _send(self, data):
        try:
            self.inputs.put_nowait((json.dumps(data, ensure_ascii=False)+"\n").encode("utf8"))
        except (queue.Full, ValueError) as exc:
            raise Offline() from exc

    def ask(self, prompt, control):
        if control():
            raise Cancelled("withdrawn")
        self._send({"type":"user", "message":{"role":"user", "content":prompt},
                    "session_id":"", "parent_tool_use_id":None})
        request = None
        accepted = terminal = stopping = False
        ready, session = not self.require_init, None
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            if not stopping and control():
                stopping = True
                deadline = time.monotonic() + 8
            if stopping and ready and not request:
                request = uid()
                self._send({"type":"control_request", "request_id":request, "request":{"subtype":"interrupt"}})
            try:
                event = self.events.get(timeout=.09)
            except queue.Empty:
                continue
            if event is None:
                raise Offline()
            if event["type"] == "system" and event.get("subtype") == "init":
                ready, session = True, event.get("session_id")
            elif event["type"] == "control_request":
                self._send({"type":"control_response","response":{"subtype":"error",
                            "request_id":event.get("request_id"),"error":"No local tools in this chat."}})
            elif event["type"] == "control_response" and request:
                response = event.get("response") or {}
                if response.get("request_id") != request:
                    continue
                if response.get("subtype") != "success":
                    raise Offline()
                info = response.get("response") or {}
                if session and info.get("session_id") and info["session_id"] != session:
                    raise Offline()
                accepted = True
                interrupted = info.get("interrupted")
            elif event["type"] == "result":
                if session and event.get("session_id") and event["session_id"] != session:
                    raise Offline()
                if stopping and not request:
                    raise Cancelled("ended")
                if not request:
                    answer = event.get("result")
                    if event.get("subtype") != "success" or event.get("is_error") or not isinstance(answer, str):
                        raise Offline()
                    return answer.strip()
                terminal = True
                failed = event.get("subtype") != "success" or event.get("is_error")
            if accepted and terminal:
                # WorkBuddy can finish with "success" even after cancelling.
                raise Cancelled("interrupted" if interrupted or failed else "ended")
        raise Offline()

    def close(self):
        self.closed.set()
        try:
            self.process.wait(2)
        except (subprocess.TimeoutExpired, OSError):
            # We own only this stdio process. Never signal a desktop app or process group.
            self.process.kill()
            self.process.wait(3)
        self.writer.join(1)
        self.reader.join(1)
        self.process.stdout.close()


class WorkBuddy(Streaming):
    # The native stream accepts a user frame before its "current" session exists.
    # A control frame sent in that interval fails and the first prompt keeps running.
    require_init = True

    def _use(self, data):
        return super()._use(data) or (data.get("type") == "system" and data.get("subtype") == "init")


class Codex(Streaming):
    """An ephemeral stdio app-server thread. No external or resumed thread is touched."""
    thread = None

    def _use(self, data):
        return "id" in data or data.get("method") in ("turn/completed", "item/completed")

    def _request(self, method, params):
        key = uid()
        self._send(dict(id=key, method=method, params=params))
        return key

    def _event(self):
        try:
            event = self.events.get(timeout=.09)
        except queue.Empty:
            return {}
        if event is None:
            raise Offline()
        if "id" in event and "method" in event:
            self._send(dict(id=event["id"], error=dict(code=-32601,message="No local actions in this chat.")))
            return {}
        return event

    def _setup(self, control):
        def rpc(method, params):
            key = self._request(method, params)
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if control():
                    raise Cancelled("withdrawn")
                event = self._event()
                if event.get("id") == key:
                    if "error" in event:
                        raise Offline()
                    return event["result"]
            raise Offline()
        rpc("initialize", {"clientInfo":{"name":"keye-editor", "version":"1.0"}})
        self._send({"method":"initialized"})
        config = rpc("config/read", {"includeLayers":False})["config"]
        servers = {k:{"enabled":False} for k in config.get("mcp_servers", {})}
        result = rpc("thread/start", {"ephemeral":True,"sandbox":"read-only","approvalPolicy":"never",
            "config":{"mcp_servers":servers, "web_search":"disabled"},
            "baseInstructions":"Only answer with requested slide JSON. Never use tools or read local files."})
        self.thread = result["thread"]["id"]

    def ask(self, prompt, control):
        if not self.thread:
            try:
                self._setup(control)
            except Cancelled:
                self.close()
                raise
        if control():
            raise Cancelled("withdrawn")
        key = self._request("turn/start", {"threadId":self.thread,"input":[{"type":"text","text":prompt}]})
        deadline = time.monotonic() + 15
        turn = answer = None
        stopping = sent = False
        buffered = []
        while time.monotonic() < deadline:
            if not stopping and control():
                stopping = True
                deadline = time.monotonic() + 8
            if stopping and turn and not sent:
                self._request("turn/interrupt", {"threadId":self.thread,"turnId":turn})
                sent = True
            event = buffered.pop(0) if turn and buffered else self._event()
            if event.get("id") == key:
                if "error" in event:
                    raise Offline()
                turn = event["result"]["turn"]["id"]
                if not stopping:
                    deadline = time.monotonic() + 900
                continue
            params = event.get("params", {})
            if params.get("threadId") != self.thread:
                continue
            if not turn:
                if len(buffered) > 48:
                    raise Offline()
                buffered.append(event)
            elif event.get("method") == "item/completed" and params.get("turnId") == turn:
                item = params["item"]
                if item["type"] == "agentMessage":
                    answer = item["text"]
            elif event.get("method") == "turn/completed" and params["turn"]["id"] == turn:
                status = params["turn"]["status"]
                if stopping and status in ("interrupted", "completed", "failed"):
                    raise Cancelled("interrupted" if status == "interrupted" else "ended")
                if status != "completed" or not isinstance(answer, str):
                    raise Offline()
                return answer.strip()
        raise Offline()
