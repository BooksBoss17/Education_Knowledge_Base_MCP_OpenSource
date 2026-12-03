"""Per-category publication journal, async maintenance and checkpoints for the teaching index."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import time
from types import SimpleNamespace

from retrieval_index import FORMAT, build, index_root, scope_list, shard, signature
from retrieval_sources import CATEGORIES, encode, inputs, inside, reader, source_root
import retrieval_vectors as vectors

PROGRAM = "knowledge-index-refresh"
ACTIVE = {"STARTING","QUEUED","WAITING_RESOURCES","RUNNING","CANCEL_REQUESTED"}
TARGETS = {"lexical","vector","both"}
PUBLISHERS = {"exercise_import":["questions","papers"], "checklist_import":["notes"],
              "textbook_import":["textbooks"], "ppt_import":["slides"]}
SCHEMA = {
    "name":"knowledge_index",
    "description":"Inspect or synchronize selected teaching index categories. status is read-only. sync schedules initial, incremental or interrupted work and returns manager job IDs. Background work is independent of import completion.",
    "inputSchema":{"type":"object","additionalProperties":False,"required":["action","scope"],
      "properties":{"action":{"enum":["status","sync"]},"scope":{"oneOf":[{"enum":list(CATEGORIES)},{"type":"array","minItems":1,"uniqueItems":True,"items":{"enum":list(CATEGORIES)}}]},
                    "target":{"enum":sorted(TARGETS)}}}
}

def journal_path(root,scope):
    if scope not in CATEGORIES:
        raise ValueError("Unknown index scope")
    return inside(root,scope+".maintenance.sqlite3")

def journal(root,scope):
    root.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(journal_path(root,scope),timeout=20)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS receipts(seq INTEGER PRIMARY KEY, key TEXT UNIQUE, source TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS progress(id INTEGER PRIMARY KEY CHECK(id=1), acknowledged INTEGER DEFAULT 0);
    INSERT OR IGNORE INTO progress(id,acknowledged) VALUES(1,0);
    CREATE TABLE IF NOT EXISTS jobs(phase TEXT PRIMARY KEY, token TEXT NOT NULL, job_id TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS retired(import_id TEXT PRIMARY KEY);
    """)
    return conn

def mark(root,scope,key,source,supersedes=None):
    with closing(journal(root,scope)) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO receipts(key,source) VALUES(?,?)",(key,source))
        if scope=="notes" and supersedes:
            conn.execute("INSERT OR IGNORE INTO retired VALUES(?)",(supersedes,))

def revisions(root,scope):
    path=journal_path(root,scope)
    if not path.is_file():
        return 0,0,{}
    with closing(reader(path)) as conn:
        # A concurrent creator may not have finished its schema yet.
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
            return 0,0,{}
        rev,ack=conn.execute("SELECT (SELECT coalesce(max(seq),0) FROM receipts), acknowledged FROM progress").fetchone()
        return rev,ack,{r[0]:r[1] for r in conn.execute("SELECT phase,job_id FROM jobs")}

def pending(root,scope):
    rev,ack,_=revisions(root,scope)
    return rev>ack

def source_signature(ws,scope):
    base=source_root(ws,scope)
    return signature(base,inputs(base,scope)) if base.is_dir() else None

def state(ws,root,scope,model=None):
    """Report mapping counts for the requested generation only. Never load a model."""
    sig=source_signature(ws,scope)
    seq,ack,jobs=revisions(root,scope)
    catalog={}
    total=0
    p=shard(root,scope)
    if p.is_file():
        with closing(reader(p)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog'").fetchone():
                catalog=dict(db.execute("SELECT key,value FROM catalog"))
                total=db.execute("SELECT coalesce(sum((body!='')+(solution!='')),0) FROM units").fetchone()[0]
    version=catalog.get("version")
    current=bool(sig and seq==ack and catalog.get("signature")==sig and catalog.get("format")==FORMAT)
    result=dict(scope=scope,lexical="ready" if current else "stale" if version else "missing",
                signature=sig,version=version,units=int(catalog.get("count",0)),source_revision=seq,
                acknowledged=ack,pending_publications=seq-ack,jobs=jobs,parts=total)
    if model is None:
        return result
    if current and not total:
        return {**result,"vector":"ready","mapped":0,"remaining_parts":0}
    try:
        identity=vectors.recipe(model)
    except (OSError,ValueError,KeyError) as exc:
        return {**result,"vector":"unavailable","mapped":None,"remaining_parts":None,"error":str(exc)}
    vp=vectors.vector_path(root,scope)
    mapped=0
    published=False
    if version and vp.is_file():
        with closing(reader(vp)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='published'").fetchone():
                mapped=db.execute("SELECT count(*) FROM mapping WHERE version=? AND recipe=?",(version,identity)).fetchone()[0]
                published=bool(db.execute("SELECT 1 FROM published WHERE version=? AND recipe=?",(version,identity)).fetchone())
    result.update(vector="waiting_for_lexical" if not current else "ready" if published or not total else "pending",
                  mapped=mapped,remaining_parts=max(0,total-mapped) if current else None,recipe=identity)
    return result

def queue(client,ws,root,scope,phase,payload,token):
    with closing(journal(root,scope)) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        old=conn.execute("SELECT token,job_id FROM jobs WHERE phase=?",(phase,)).fetchone()
        retry=None
        if old:
            try:
                job=client.status(old[1],workspace=ws)
            except RuntimeError as exc:
                if "UNKNOWN_JOB" not in str(exc):
                    raise
                # A restored workspace can outlive the local manager database.
                job=client.find_scope(PROGRAM if phase=="lexical" else vectors.PROGRAM,ws,token) or {"state":"missing"}
            existing=job.get("payload",{})
            same_vectors=(phase=="vector" and existing.get("version")==payload.get("version")
                          and existing.get("recipe")==payload.get("recipe")
                          and old[1]!=os.environ.get("EKB_MANAGED_JOB_ID"))
            if job["state"] in ACTIVE and (old[0]==token or same_vectors):
                return job["job_id"]
            if old[0]==token and job["state"]=="INTERRUPTED":
                retry=job["job_id"]
        program=PROGRAM if phase=="lexical" else vectors.PROGRAM
        wait_seconds=3600 if phase=="vector" else 300
        job=client.submit(program,ws,payload,scope_key=token,config_fingerprint=token,
                          retry_of=retry,run_timeout=3600,wait_timeout=wait_seconds)
        if job.get("retry_required"):
            job=client.submit(program,ws,payload,scope_key=token,config_fingerprint=token,
                              retry_of=job["job_id"],run_timeout=3600,wait_timeout=wait_seconds)
        conn.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,?)",(phase,token,job["job_id"]))
        return job["job_id"]

def schedule(client,ws,scope,target,model):
    root=index_root(ws)
    s=state(ws,root,scope,model if target!="lexical" else None)
    if s["signature"] is None:
        raise ValueError("Missing published category: "+scope)
    if s["lexical"]!="ready":
        payload=dict(action="refresh",scope=scope,source_revision=s["source_revision"],signature=s["signature"],target=target)
        phase="lexical"
        if s["lexical"]=="stale" and s["source_revision"]==s["acknowledged"]:
            key="reconcile:"+str(s["version"])+":"+s["signature"]
            mark(root,scope,key,"source inventory")
            payload["source_revision"]=revisions(root,scope)[0]
    elif target!="lexical" and s["vector"]=="unavailable":
        return dict(scope=scope,state="vector_unavailable",error=s["error"])
    elif target!="lexical" and s["vector"]!="ready":
        payload=dict(action="maintain",scope=[scope],version=s["version"],recipe=s["recipe"],offset=s["mapped"],max_new_vectors=64)
        phase="vector"
    else:
        return dict(scope=scope,state="ready",jobs=s["jobs"])
    token=hashlib.sha256(encode(payload).encode()).hexdigest()
    job=queue(client,ws,root,scope,phase,payload,token)
    return dict(scope=scope,state="scheduled",phase=phase,job_id=job)

def refresh(client,ws,payload,model):
    scope=payload["scope"]
    root=index_root(ws)
    seq=revisions(root,scope)[0]
    result=build(ws,root,scope,publication_seq=seq)
    with closing(journal(root,scope)) as conn,conn:
        conn.execute("UPDATE progress SET acknowledged=max(acknowledged,?) WHERE id=1",(seq,))
    if payload["target"]!="lexical" or pending(root,scope):
        result["next"]=schedule(client,ws,scope,payload["target"],model)
    return result

def handoff(ws,scopes,receipt,*,service=None,installation=None,defer=False):
    """Commit receipt independently of job submission. A published source remains authoritative."""
    if receipt.get("disposition")=="no_knowledge" and not receipt.get("supersedes"):
        return {"state":"no_change"}
    ws=Path(ws).resolve()
    key=hashlib.sha256(encode(receipt).encode()).hexdigest()
    try:
        root=index_root(ws)
        for scope in scopes:
            mark(root,scope,key,str(receipt.get("import_id") or receipt.get("output") or receipt.get("directory") or key),receipt.get("supersedes"))
        if defer:
            return {"state":"pending_batch","scope":scopes,"receipt":key}
        if service is None:
            installation=Path(installation or Path(__file__).resolve().parents[2])
            if not (installation/"TOOLS/runtime_manager/bootstrap.py").is_file():
                return {"state":"pending_sync","scope":scopes,"receipt":key}
            service=SimpleNamespace(mcp_root=installation,workspace=ws,allowed=[ws],python=sys.executable)
        result=dispatch(service,"sync",scopes,"both")
        scheduled=any(c["state"]=="scheduled" for c in result["categories"])
        unavailable=any(c["state"]=="vector_unavailable" for c in result["categories"])
        return {**result,"state":"scheduled" if scheduled else "needs_sync" if unavailable else "ready","scope":scopes,"receipt":key}
    except (RuntimeError,OSError,ValueError,sqlite3.Error) as exc:
        return {"state":"needs_sync","scope":scopes,"receipt":key,"detail":str(exc)}

def dispatch(service,action,scope,target="both"):
    from managed_bridge import manager,bootstrap
    if scope is None or action not in {"status","sync"} or target not in TARGETS:
        raise ValueError("Explicit scope and valid maintenance action/target required")
    ws=service.workspace
    scopes=scope_list(scope)
    model=service.mcp_root/"MODELS/Qwen3-Embedding-4B"
    if action=="sync":
        client=manager(service)
        return {"action":action,"categories":[schedule(client,ws,s,target,model) for s in scopes]}
    rows=[]
    for s in scopes:
        row=state(ws,index_root(ws),s,model if target!="lexical" else None)
        details={}
        if row["jobs"]:
            _,_,Client,_,_=bootstrap(service)["runtime"](service.mcp_root)
            for phase,job_id in row["jobs"].items():
                try:
                    job=Client().status(job_id,workspace=ws)
                    details[phase]={"id":job_id,"state":job["state"],"error":job.get("error")}
                except (RuntimeError,OSError,ValueError) as exc:
                    details[phase]={"id":job_id,"state":"unavailable","error":str(exc)}
        row["jobs"]=details
        rows.append(row)
    return {"action":action,"categories":rows}
