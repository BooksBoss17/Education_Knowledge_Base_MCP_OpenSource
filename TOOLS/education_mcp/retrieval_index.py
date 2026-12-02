"""Per-category transactional index builder. Invoke with --workspace and one or more --scope."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

from retrieval_sources import CATEGORIES, IMAGE, INDEX_DIR, digest, encode, inputs, inside, source_root, units

FORMAT="ekb-search-v1.3"
SINGLE=frozenset("力功热场波核光质量速度能电磁气压频氢氦熵秒米牛伏安瓦Ωαβγθλμρφωπ")
WORDS=re.compile(r"[\u3400-\u9fff]+|[^\W_]+",re.UNICODE)
def tokens(text):
    cleaned=IMAGE.sub(" ",text)
    result=[]
    for part in WORDS.findall(unicodedata.normalize("NFKC",cleaned).casefold()):
        if "\u3400"<=part[0]<="\u9fff":
            result.extend(part[i:i+2] for i in range(len(part)-1))
            result.extend(ch for ch in part if ch in SINGLE)
        else:
            result.append(part)
    return result

def scope_list(value):
    if value is None:
        return list(CATEGORIES)
    values=[value] if isinstance(value,str) else value
    if not isinstance(values,list) or not values or any(not isinstance(v,str) or v not in CATEGORIES for v in values):
        raise ValueError("Expected one or more of: "+", ".join(CATEGORIES))
    return list(dict.fromkeys(values))

def index_root(ws):
    return inside(ws,INDEX_DIR)

def shard(root,scope):
    if scope not in CATEGORIES:
        raise ValueError("Unknown scope")
    return inside(root,scope+".sqlite3")

def named_row(scope,unit):
    key=unit["key"] if scope=="questions" else digest(unit["key"].encode())[:32]
    return scope+":"+key

def field_text(unit):
    meta=unit["meta"]
    fields=[t["path"].split("/")[-1] for t in meta.get("tags",[])]
    fields.extend(dict.fromkeys(s["name"] for s in meta.get("sources",[]) if s["role"] in {"stem","options"}))
    return " ".join(fields)

DDL="""
CREATE TABLE IF NOT EXISTS catalog(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS units(id TEXT UNIQUE NOT NULL,title TEXT,body TEXT,solution TEXT,meta TEXT,kind TEXT,document TEXT,has_image INTEGER);
CREATE INDEX IF NOT EXISTS units_kind ON units(kind);
CREATE VIRTUAL TABLE IF NOT EXISTS public_fts USING fts5(title,body,labels);
CREATE VIRTUAL TABLE IF NOT EXISTS solution_fts USING fts5(body);
CREATE TABLE IF NOT EXISTS tags(unit INTEGER,path TEXT,importance TEXT,scope TEXT);
CREATE INDEX IF NOT EXISTS tags_path ON tags(path,importance,unit);
CREATE TABLE IF NOT EXISTS refs(unit INTEGER,name TEXT,number TEXT);
CREATE INDEX IF NOT EXISTS refs_name ON refs(name,number,unit);
"""

def signature(base,files):
    parts=[]
    for p in files:
        st=p.stat()
        parts.append([p.relative_to(base).as_posix(),st.st_size,st.st_mtime_ns])
        if p.suffix==".sqlite3":
            wal=p.with_name(p.name+"-wal")
            if wal.exists():
                info=wal.stat()
                parts.append([wal.name,info.st_size,info.st_mtime_ns])
    reader_version={"PPT":"keye-v1","STUDY_NOTES_AND_KNOWLEDGE_CHECKLISTS":"active-checklists-v1"}.get(base.name)
    identity=[FORMAT,parts]
    if reader_version:
        identity.append(reader_version)
    return digest(encode(identity).encode())

def build(ws,root,scope,force=False,publication_seq=0):
    base=source_root(ws,scope)
    if not base.is_dir():
        raise FileNotFoundError("Published category directory unavailable: "+str(base))
    root.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(shard(root,scope),timeout=120)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(DDL)
        with db:
            db.execute("BEGIN IMMEDIATE")
            files=inputs(base,scope)
            mark=signature(base,files)
            previous=dict(db.execute("SELECT key,value FROM catalog"))
            if not force and previous.get("signature")==mark and int(previous.get("publication_seq",0))>=publication_seq:
                return {"scope":scope,"units":int(previous["count"]),"version":previous["version"],"changed":False}
            for table in ("public_fts","solution_fts","units","tags","refs"):
                db.execute("DELETE FROM "+table)
            fingerprint=hashlib.sha256(FORMAT.encode())
            count=0
            for count,unit in enumerate(units(base,scope,files),1):
                uid=named_row(scope,unit)
                meta=unit["meta"]
                data=encode(meta)
                values=(uid,unit["title"],unit["body"],unit["solution"],data,meta["kind"],meta.get("document",""),int(bool(meta["images"])))
                fingerprint.update(encode(values).encode()+b"\n")
                db.execute("INSERT INTO units(rowid,id,title,body,solution,meta,kind,document,has_image) VALUES(?,?,?,?,?,?,?,?,?)",(count,*values))
                db.execute("INSERT INTO public_fts(rowid,title,body,labels) VALUES(?,?,?,?)",
                           (count,*(" ".join(tokens(v)) for v in (unit["title"],unit["body"],field_text(unit)))))
                if unit["solution"]:
                    db.execute("INSERT INTO solution_fts(rowid,body) VALUES(?,?)",(count," ".join(tokens(unit["solution"]))))
                db.executemany("INSERT INTO tags VALUES(?,?,?,?)",[(count,t["path"],t["importance"],t["scope"]) for t in meta.get("tags",[])])
                db.executemany("INSERT INTO refs VALUES(?,?,?)",{(count,s["name"],s["number"]) for s in meta.get("sources",[]) if s["role"]=="stem"})
            if signature(base,inputs(base,scope))!=mark:
                raise ValueError("Source changed during build. Retry this category.")
            version=fingerprint.hexdigest()
            db.executemany("INSERT OR REPLACE INTO catalog VALUES(?,?)",{"signature":mark,"version":version,"count":str(count),"format":FORMAT,
                           "publication_seq":str(max(publication_seq,int(previous.get("publication_seq",0))))}.items())
        return {"scope":scope,"units":count,"version":version,"changed":True}

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace",type=Path,required=True)
    parser.add_argument("--scope",nargs="+",choices=CATEGORIES)
    parser.add_argument("--index-root",type=Path)
    parser.add_argument("--force",action="store_true")
    args=parser.parse_args()
    for category in scope_list(args.scope):
        print(encode(build(args.workspace,args.index_root or index_root(args.workspace),category,args.force)),flush=True)
