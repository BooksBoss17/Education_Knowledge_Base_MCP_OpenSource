"""Version-bound Qwen vectors. Full enumeration is a CPU-side exact inner product."""
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from retrieval_sources import IMAGE,digest,encode,inside,reader
from retrieval_index import CATEGORIES,shard

PROGRAM="knowledge-embedding"
CONFIG="qwen3-last-token-bf16-sdpa-512-d2560-v1"
QUERY_PREFIX="Instruct: Retrieve Chinese secondary-school teaching materials matching the requested physics principle, conditions, and question.\nQuery: "

def recipe(model_path):
    from embedding_api import settings
    conf=settings(model_path)
    if conf.get("endpoint"):
        return digest(encode(["api-v1",CONFIG,conf["endpoint"],conf.get("model","Qwen3-Embedding-4B"),conf["revision"]]).encode())
    manifest=inside(model_path,"MODEL_MANIFEST.json").read_bytes()
    if json.loads(manifest)["model_id"]!="qwen3-embedding-4b":
        raise ValueError("Unexpected embedding model")
    if conf.get("device")=="cuda-desktop":
        return digest(manifest+encode(["api-desktop-v1",CONFIG,"full-cuda",1,0.15]).encode())
    return digest(manifest+encode(["api-v1-half-cuda-layers",CONFIG,conf.get("device","cpu"),2]).encode())

def vector_path(root,scope):
    if scope not in CATEGORIES:
        raise ValueError("Unknown scope")
    return inside(root,scope+".vectors.sqlite3")

def available(root,scope,version,identity):
    path=vector_path(root,scope)
    if not path.is_file():
        return False
    with closing(reader(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='published'").fetchone():
            return False
        return bool(db.execute("SELECT 1 FROM published WHERE version=? AND recipe=?",(version,identity)).fetchone())

def embedding_text(text):
    return IMAGE.sub(" ",text).strip()

def build_vectors(root,scope,identity,encode_batch,budget=None,*,expected_version=None,yield_checkpoint=None):
    source=shard(root,scope)
    with closing(reader(source)) as db, closing(sqlite3.connect(vector_path(root,scope),timeout=60)) as out:
        version=db.execute("SELECT value FROM catalog WHERE key='version'").fetchone()[0]
        if expected_version is not None and version!=expected_version:
            return dict(scope=scope,version=version,encoded=0,superseded=True,complete=False)
        out.execute("PRAGMA journal_mode=WAL")
        out.executescript("""
        CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY,vec BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS mapping(version TEXT,recipe TEXT,unit INTEGER,part TEXT,k TEXT,
            PRIMARY KEY(version,recipe,unit,part));
        CREATE TABLE IF NOT EXISTS published(version TEXT,recipe TEXT,PRIMARY KEY(version,recipe));
        """)
        if out.execute("SELECT 1 FROM published WHERE version=? AND recipe=?",(version,identity)).fetchone():
            return dict(scope=scope,version=version,encoded=0,reused=True,complete=True)
        pending={}
        mapping=[]
        encoded=0
        def flush():
            nonlocal encoded
            if pending:
                vectors=encode_batch(list(pending.values()))
                out.executemany("INSERT OR IGNORE INTO cache VALUES(?,?)",
                                [(key,vec.astype("<f4").tobytes()) for key,vec in zip(pending,vectors,strict=True)])
                encoded+=len(pending)
                pending.clear()
            if mapping:
                out.executemany("INSERT OR REPLACE INTO mapping VALUES(?,?,?,?,?)",mapping)
                mapping.clear()
            out.commit()
        # Checkpoints are committed in ascending lexical row order; resume the last (possibly split) row.
        cursor=out.execute("SELECT coalesce(max(unit),0) FROM mapping WHERE version=? AND recipe=?",
                           (version,identity)).fetchone()[0]
        for row in db.execute("SELECT rowid,title,body,solution FROM units WHERE rowid>=? ORDER BY rowid",(cursor,)):
            title=row["title"]
            for part,body in (("body",row["body"]),("solution",row["solution"])):
                if not body:
                    continue
                text=title+"\n"+embedding_text(body)
                k=digest((identity+"\0"+text).encode())
                if not out.execute("SELECT 1 FROM cache WHERE k=?",(k,)).fetchone():
                    if budget is not None and encoded+len(pending)>=budget and k not in pending:
                        flush()
                        return dict(scope=scope,version=version,encoded=encoded,reused=False,complete=False)
                    pending.setdefault(k,text)
                mapping.append((version,identity,row[0],part,k))
                if len(pending)>=8 or len(mapping)>=256:
                    flush()
                    if yield_checkpoint and yield_checkpoint(encoded):
                        return dict(scope=scope,version=version,encoded=encoded,complete=False)
        flush()
        out.execute("INSERT OR IGNORE INTO published VALUES(?,?)",(version,identity))
        out.commit()
        return dict(scope=scope,version=version,encoded=encoded,reused=False,complete=True)

# One process-local matrix, never a second on-disk index. A cold query still streams.
_BATCH = 800
_CHUNK = 256
_DIM = 2560
_MIB = 1024 * 1024
_IDLE_SECONDS = 180
_SELECT = """SELECT m.unit,c.vec,m.part FROM mapping m JOIN cache c ON c.k=m.k
             WHERE m.version=? AND m.recipe=?"""


def file_stamp(path):
    """Detect replacement/updates in addition to the logical index identity."""
    def stamp(p):
        st = p.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns
    try:
        main = stamp(path)
        try:
            wal = stamp(path.with_name(path.name+"-wal"))
        except FileNotFoundError:
            wal = None
        # A first read may create a zero-byte WAL. It contains no committed frames
        # and must not make the first and second reads look like different revisions.
        return main, wal if wal and wal[2] else None
    except OSError:
        return None


def _budget():
    """An optional cache must yield to other tasks. Unknown memory means streaming."""
    try:
        cap = min(256, int(os.environ.get("EKB_SEARCH_CACHE_MIB", "192"))) * _MIB
        if cap <= 0:
            return 0
        import psutil
        vm = psutil.virtual_memory()
        free = vm.available
        if os.name == "nt":
            import ctypes
            # MEMORYSTATUSEX: two DWORDs, then seven DWORDLONGs.
            status = (ctypes.c_uint64 * 8)()
            status[0] = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return 0
            free = min(free, status[4])  # ullAvailPageFile (commit headroom)
        return max(0, min(cap, vm.total//32, (free - 2048*_MIB)//8))
    except (ImportError, ValueError, OSError, AttributeError, MemoryError, NotImplementedError):
        return 0


class _HotIndex:
    """Serialize admission only. Concurrent callers can always stream independently."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pair = None
        self.timer = None
        self.recent = {}
        self.last = None

    def clear(self):
        self.pair = None
        self.recent.clear()
        self.last = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def expire(self):
        with self.lock:
            if self.timer is not threading.current_thread():
                return
            self.timer = None
            if self.pair is not None and self.deadline > time.monotonic():
                self.arm()
            else:
                self.clear()

    def arm(self):
        if not self.timer:
            try:
                self.timer = threading.Timer(max(.1, self.deadline-time.monotonic()), self.expire)
                self.timer.daemon = True
                self.timer.start()
            except (RuntimeError, MemoryError):
                self.clear()

    def lookup(self, key, budget):
        now = time.monotonic()
        if self.pair is not None:
            old, matrix, rows = self.pair
            if matrix.nbytes + len(rows)*256 > budget or self.deadline <= now or (
                    old[:2] == key[:2] and old[2:-1] != key[2:-1]):
                self.clear()
            elif old == key:
                self.deadline = now + _IDLE_SECONDS
                self.last = key
                return (matrix, rows), False
        # Repeated multi-scope searches must not rebuild every shard in turn.
        # Once warm, only two consecutive reads of another shard may replace it.
        may_replace = self.pair is None or self.last == key
        self.last = key
        last = self.recent.get(key)
        if len(self.recent) >= 16:
            self.recent.pop(next(iter(self.recent)))
        self.recent[key] = now
        return None, may_replace and last is not None and now-last <= _IDLE_SECONDS


_hot = _HotIndex()


def _matrix(db, path, key, sql, args, body_only, np):
    """Called under the single admission lock. Do not cache an incomplete join."""
    budget = _budget()
    cached, promote = _hot.lookup(key, budget)
    if cached is not None or not promote or not budget:
        return cached
    count = db.execute("SELECT count(*) FROM mapping WHERE version=? AND recipe=?"+
                       (" AND part='body'" if body_only else ""), args).fetchone()[0]
    if not count or count * (_DIM*4+256) > budget:
        return None
    _hot.pair = None
    data = np.empty((count, _DIM), dtype="<f4")
    names = []
    cursor = db.execute(sql, args)
    while batch := cursor.fetchmany(_CHUNK):
        data[len(names):len(names)+len(batch)] = _array(batch, np)
        names.extend((t[0],t[2]) for t in batch)
    if len(names) != count or file_stamp(path) != key[-2]:
        return None
    data.flags.writeable = False
    _hot.pair = key, data, names
    _hot.deadline = time.monotonic() + _IDLE_SECONDS
    _hot.arm()
    return data, names


def _array(rows, np):
    return np.frombuffer(b"".join(r[1] for r in rows), dtype="<f4").reshape(len(rows),_DIM)


def _score(matrix, names, q, scores, np):
    # Do not start a desktop-wide BLAS pool. Preserve first part on exact ties.
    for (uid,part),dot in zip(names,np.einsum("ij,j->i",matrix,q,optimize=False)):
        if uid not in scores or dot > scores[uid][0]:
            scores[uid] = (float(dot),part)


def _queries(db, sql, args, allowed, unit_count):
    if allowed is None or len(allowed)*2 > unit_count:
        yield db.execute(sql,args), allowed
        return
    ids = sorted(allowed)
    size = _BATCH
    if hasattr(db, "getlimit"):
        size = min(size, db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)-len(args))
    if size <= 0:
        yield db.execute(sql,args), allowed
        return
    for start in range(0,len(ids),size):
        batch = ids[start:start+size]
        marks = ",".join("?" for _ in batch)
        yield db.execute(sql+" AND m.unit IN ("+marks+")",(*args,*batch)), None


def rank(root,scope,version,identity,query_vector,allowed,teacher,limit,*,unit_count=None):
    import numpy as np
    q = np.asarray(query_vector,dtype=np.float32)
    if q.shape!=(_DIM,) or not np.isfinite(q).all():
        raise ValueError("Invalid query vector")
    if allowed is not None and not allowed:
        return [], {}
    scores = {}
    path = vector_path(root,scope)
    args = (version,identity)
    sql = _SELECT + ("" if teacher else " AND m.part='body'")
    with closing(reader(path)) as db:
        cached = False
        if allowed is None and _hot.lock.acquire(blocking=False):
            try:
                stamp = file_stamp(path)
                if stamp is not None:
                    key = (path.resolve(),scope,version,identity,stamp,bool(teacher))
                    try:
                        block = _matrix(db,path,key,sql,args,not teacher,np)
                    except MemoryError:
                        _hot.clear()
                        block = None
                    if block is not None:
                        _score(*block,q,scores,np)
                        del block
                        cached = True
            finally:
                _hot.lock.release()
        if not cached:
            for cur,restrict in _queries(db,sql,args,allowed,unit_count if unit_count is not None else limit):
                while rows := cur.fetchmany(_CHUNK):
                    chosen = rows if restrict is None else [t for t in rows if t[0] in restrict]
                    if chosen:
                        _score(_array(chosen,np), ((t[0],t[2]) for t in chosen), q,scores,np)
    return sorted(scores,key=lambda uid:(-scores[uid][0],uid))[:limit],scores
