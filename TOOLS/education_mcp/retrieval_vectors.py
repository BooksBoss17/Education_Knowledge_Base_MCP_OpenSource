"""Version-bound Qwen vectors. Full enumeration is a CPU-side exact inner product."""
import json
import sqlite3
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

def rank(root,scope,version,identity,query_vector,allowed,teacher,limit):
    import numpy as np
    q=np.asarray(query_vector,dtype=np.float32)
    if q.shape!=(2560,) or not np.isfinite(q).all():
        raise ValueError("Invalid query vector")
    scores={}
    with closing(reader(vector_path(root,scope))) as db:
        sql="""SELECT m.unit,c.vec,m.part FROM mapping m JOIN cache c ON c.k=m.k
               WHERE version=? AND recipe=?"""
        if not teacher:
            sql+=" AND part='body'"
        cur=db.execute(sql,(version,identity))
        while rows:=cur.fetchmany(256):
            selected=[r for r in rows if allowed is None or r[0] in allowed]
            if not selected:
                continue
            matrix=np.frombuffer(b"".join(r[1] for r in selected),dtype="<f4").reshape(len(selected),2560)
            # Small exact scans should not start a desktop-wide BLAS thread pool.
            for row,score in zip(selected,np.einsum("ij,j->i",matrix,q,optimize=False)):
                if row[0] not in scores or score>scores[row[0]][0]:
                    scores[row[0]]=(float(score),row[2])
    return sorted(scores,key=lambda uid:(-scores[uid][0],uid))[:limit],scores
