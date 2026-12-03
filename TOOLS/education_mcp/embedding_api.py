"""OpenAI-compatible embedding client and scoped lifecycle of the optional local API."""
import json
import errno
import os
from contextlib import contextmanager
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MODEL = "Qwen3-Embedding-4B"

def settings(model_path):
    path = model_path.parent.parent / ".local" / "knowledge-embedding.json"
    conf = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    if conf.keys() - {"endpoint", "token_env", "model", "revision", "device"}:
        raise ValueError("Unsupported knowledge embedding configuration")
    if conf.get("endpoint"):
        u = urlsplit(conf["endpoint"])
        if u.username or u.password or u.query or u.fragment or not u.hostname or not u.path.endswith("/embeddings"):
            raise ValueError("Invalid embedding endpoint")
        if u.scheme != "https" and not (u.scheme=="http" and u.hostname in ("127.0.0.1","::1","localhost")):
            raise ValueError("External embedding endpoint requires TLS")
        if not conf.get("revision"):
            raise ValueError("Pin the deployed API model revision")
    elif conf.get("device","cpu") not in {"cpu","cuda","cuda-desktop"}:
        raise ValueError("Device must be cpu, cuda or cuda-desktop")
    return conf

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        raise ValueError("Embedding endpoint redirected")

class Client:
    def __init__(self,endpoint,model,token=None,timeout=90):
        self.endpoint=endpoint
        self.model=model
        self.token=token
        self.timeout=timeout
        self.opener=build_opener(ProxyHandler({}),NoRedirect())
        self.calls=0

    def encode(self,texts):
        import numpy as np
        headers={"Content-Type":"application/json"}
        if self.token:
            headers["Authorization"]="Bearer "+self.token
        payload={"model":self.model,"input":texts,"encoding_format":"float"}
        req=Request(self.endpoint,json.dumps(payload).encode(),headers)
        with self.opener.open(req,timeout=self.timeout) as response:
            raw=response.read(4*1024*1024+1)
        if len(raw)>4*1024*1024:
            raise ValueError("Oversized embedding response")
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get("model")!=self.model or not isinstance(data.get("data"),list) or len(data["data"])!=len(texts):
            raise ValueError("Unexpected API model or batch length")
        if not all(isinstance(r,dict) and type(r.get("index"))==int and isinstance(r.get("embedding"),list) for r in data["data"]):
            raise ValueError("Malformed embedding rows")
        rows=sorted(data["data"],key=lambda v:v["index"])
        if [r["index"] for r in rows]!=list(range(len(texts))):
            raise ValueError("Unexpected embedding row order")
        vectors=np.asarray([r["embedding"] for r in rows],dtype=np.float32)
        if vectors.shape!=(len(texts),2560) or not np.isfinite(vectors).all():
            raise ValueError("Invalid Qwen embedding vectors")
        norms=np.linalg.norm(vectors,axis=1,keepdims=True)
        if not np.isfinite(norms).all() or (norms<1e-8).any():
            raise ValueError("Invalid Qwen embedding vectors")
        self.calls+=1
        return vectors/norms

@contextmanager
def local_model_slot(wait_seconds=180):
    path=Path(tempfile.gettempdir())/"ekb-qwen3-embedding-4b.lock"
    with path.open("a+b") as lock:
        if lock.tell()==0:
            lock.write(b"1")
            lock.flush()
        lock.seek(0)
        deadline=time.monotonic()+wait_seconds
        while True:
            try:
                if os.name=="nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES,errno.EAGAIN,errno.EDEADLK):
                    raise
                if time.monotonic()>=deadline:
                    raise RuntimeError("Timed out waiting for local embedding API") from exc
                time.sleep(.25)
        yield

@contextmanager
def desktop_watchdog(proc):
    # The server may be blocked in driver/model initialization. Observe it
    # from the owning worker, and terminate only this worker's local server.
    from embedding_server import DesktopGuard
    guard=DesktopGuard()
    stop=threading.Event()
    failures=[]
    def monitor():
        try:
            while not stop.wait(.35):
                guard.check()
        except Exception as exc:
            failures.append(exc)
            if proc.poll() is None:
                proc.terminate()
    thread=threading.Thread(target=monitor,daemon=True)
    try:
        guard.check()
        thread.start()
        yield
    finally:
        stop.set()
        if thread.ident is not None:
            thread.join()
        guard.close()
        if failures:
            raise RuntimeError(f"Desktop protection stopped the embedding server: {failures[0]}") from failures[0]

@contextmanager
def open_api(model_path):
    conf=settings(model_path)
    if conf.get("endpoint"):
        token=os.environ[conf["token_env"]] if conf.get("token_env") else None
        yield Client(conf["endpoint"],conf.get("model",MODEL),token)
        return
    with local_model_slot(), tempfile.TemporaryDirectory(prefix="ekb-embedding-") as folder:
        ready=Path(folder)/"port"
        token=secrets.token_urlsafe(32)
        env={**os.environ,"HF_HUB_OFFLINE":"1","TOKENIZERS_PARALLELISM":"false","OMP_NUM_THREADS":"3","OPENBLAS_NUM_THREADS":"1"}
        proc=subprocess.Popen([sys.executable,"-I","-X","utf8",str(Path(__file__).with_name("embedding_server.py"))],
              stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,env=env,
              creationflags=getattr(subprocess,"BELOW_NORMAL_PRIORITY_CLASS",0)|getattr(subprocess,"CREATE_NO_WINDOW",0))
        try:
            packet=dict(model=str(model_path),device=conf.get("device","cpu"),ready=str(ready),token=token)
            proc.stdin.write(json.dumps(packet).encode()+b"\n")
            proc.stdin.flush()
            deadline=time.monotonic()+90
            while not ready.is_file():
                if proc.poll() is not None or time.monotonic()>deadline:
                    raise RuntimeError("Local embedding API startup unavailable")
                time.sleep(.1)
            api=Client("http://127.0.0.1:"+ready.read_text(encoding="ascii")+"/v1/embeddings",MODEL,token,timeout=240)
            if packet["device"]=="cuda-desktop":
                with desktop_watchdog(proc):
                    yield api
            else:
                yield api
        finally:
            ready.unlink(missing_ok=True)
            proc.stdin.close()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
