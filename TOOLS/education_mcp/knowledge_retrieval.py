"""Agent-facing read-only teaching material search and evidence access."""
import base64
import json
import re
import sqlite3
import threading
from collections import OrderedDict,defaultdict
from contextlib import ExitStack,closing,contextmanager
from pathlib import Path

from retrieval_index import CATEGORIES,FORMAT,index_root,scope_list,shard,tokens
from retrieval_sources import IMAGE,VISUAL,digest,inside,reader,source_root
import retrieval_vectors as vectors

_WAL_MIN = 4 * 1024 * 1024
_READER_IDLE = 60
_readers = OrderedDict()
_reader_lock = threading.Lock()


def _discard(path, expected=None):
    with _reader_lock:
        entry = _readers.get(path)
        if entry and (expected is None or expected is entry[2]):
            _readers.pop(path)
            entry[2].cancel()
            entry[1].close()


@contextmanager
def _snapshot(path):
    """Avoid repeated WAL recovery without keeping a read transaction open."""
    stamp = vectors.file_stamp(path)
    if (not stamp or not stamp[1] or stamp[1][2] < _WAL_MIN or not sqlite3.threadsafety
            or not vectors._budget()):
        _discard(path)
        with closing(reader(path)) as db:
            yield db
        return
    with _reader_lock:
        item = _readers.pop(path,None)
    db = None
    if item:
        old,conn,timer = item
        timer.cancel()
        if old == stamp:
            db = conn
        else:
            conn.close()
    try:
        if db is None:
            db = reader(path,shareable=True)
        else:
            db.execute("BEGIN")
        yield db
        db.rollback()
        if vectors.file_stamp(path) == stamp:
            with _reader_lock:
                if path not in _readers and len(_readers)<2:
                    try:
                        timer = threading.Timer(_READER_IDLE,lambda: _discard(path,threading.current_thread()))
                        timer.daemon = True
                        timer.start()
                    except (RuntimeError,MemoryError):
                        return
                    _readers[path] = (stamp,db,timer)
                    db = None
    finally:
        if db is not None:
            db.close()

FILTERS={"kind","document","number","main_tag","has_image","tag_scope","edition","volume","audience"}
MODES=["auto","lexical","semantic","hybrid"]
DETAILS=["full","compact","preview"]
SCOPE={"oneOf":[{"type":"string","enum":list(CATEGORIES)},{"type":"array","minItems":1,
       "uniqueItems":True,"items":{"type":"string","enum":list(CATEGORIES)}}]}
def params(properties,required=()):
    return {"type":"object","properties":properties,"required":list(required),"additionalProperties":False}
STRING={"type":"string"}
VIEW={"enum":["stem","teacher"]}
SCHEMAS=[
    {"name":"knowledge_search","description":"Search selected categories. Each question or document appears once, ranked by its best chunk. For discovery use detail=preview, then open with status[scope].version. Full (default) includes material paths. filters are required matches. For scene or principle searches keep the scene in query, optionally prefer_main_tag instead of restricting main_tag. Use filters.kind=curriculum_standard for official standards. Empty query accepts filters. Semantic/hybrid uses the prepared Qwen index.",
     "inputSchema":params({"query":{"type":"string","maxLength":2048},"scope":SCOPE,"filters":params({k:({"type":"boolean"} if k=="has_image" else {"enum":["student","teacher"]} if k=="audience" else STRING) for k in sorted(FILTERS)}),
                           "view":VIEW,"mode":{"enum":MODES},"limit":{"type":"integer","minimum":1,"maximum":30},
                           "prefer_main_tag":{"type":"string","minLength":1,"maxLength":512,"description":"Optional exact main-tag leaf or path. Boost matching questions without removing other candidates."},
                           "detail":{"enum":DETAILS,"default":"full","description":"compact omits repeated metadata and paths. preview also shortens excerpts. In both, index_version is status[scope].version."}},["scope"])},
    {"name":"knowledge_open","description":"Open a whole document, question or best_chunk at the returned index version. Follow next_offset for the rest of long documents. Teacher view includes question answers. Use returned material paths for full local files or an asset ID for an image.",
     "inputSchema":params({"scope":SCOPE,"unit_id":STRING,"index_version":STRING,"view":VIEW,"asset":STRING,
                           "include_reading":{"type":"boolean","description":"Attach matching reading version IDs in teacher view, or the visible question ID. No HTML, origin URL or image is attached."},
                           "part":{"enum":["full","stem","options","answer","explanation"]},
                           "offset":{"type":"integer","minimum":0},"length":{"type":"integer","minimum":1,"maximum":20000}},["scope","unit_id","index_version"])}
]

def check_filters(filters):
    if not isinstance(filters,dict) or filters.keys()-FILTERS:
        raise ValueError("Unknown or invalid filters")
    for key,val in filters.items():
        if key=="has_image":
            if type(val)!=bool:
                raise ValueError("has_image must be boolean")
        elif not isinstance(val,str) or not val.strip() or len(val)>512:
            raise ValueError("Invalid filter "+key)
    if "audience" in filters and filters["audience"] not in ("teacher","student"):
        raise ValueError("Unknown textbook audience")

def volume_name(title):
    match=re.search(r"(选择性必修|选修|必修|高中物理选|高中物理)第?([一二三123])(?:册)?",title)
    if not match:
        return title
    prefix="选择性必修" if match[1] in ("选择性必修","选修","高中物理选") else "必修"
    return prefix+match[2].translate(str.maketrans("一二三","123"))

FORMULA=re.compile(r"\$\$(.*?)\$\$|\$([^$\n]+)\$|\\\((.*?)\\\)|\\\[(.*?)\\\]",re.S)

def formula_key(match):
    value=next(g for g in match.groups() if g is not None)
    return "".join(value.split()).replace("−","-")

def contains_formula(text,key):
    return any(formula_key(m)==key for m in FORMULA.finditer(text))

def conditions(f,cat,teacher):
    parts=[]
    args=[]
    for field,col in [("kind","kind"),("has_image","has_image")]:
        if field in f:
            if field=="has_image" and cat=="questions" and not teacher:
                parts.append("EXISTS (SELECT 1 FROM json_each(u.meta,'$.images') i WHERE instr(u.body,i.value)>0)=?")
            else:
                parts.append("u."+col+"=?")
            args.append(f[field])
    for key in ("edition","volume","audience"):
        if key not in f:
            continue
        if cat!="textbooks":
            parts.append("0")
        elif key=="audience":
            parts.append("(instr(u.document,'教师')>0)=?")
            args.append(f[key]=="teacher")
        elif key=="volume":
            parts.append("volume_name(u.document)=?")
            args.append(volume_name(f[key]))
        else:
            parts.append("instr(u.document,?)>0")
            args.append(f[key])
    if "main_tag" in f or "tag_scope" in f:
        # Collect qualifying units once. Both requirements must match the same tag.
        cond=[]
        if "main_tag" in f:
            cond.extend(["t.importance='主考'","(t.path=? OR substr(t.path,-length(?)-1)='/'||?)"])
            args.extend([f["main_tag"]]*3)
        if "tag_scope" in f:
            cond.append("t.scope=?")
            args.append(f["tag_scope"])
        parts.append("u.rowid IN (SELECT t.unit FROM tags t WHERE "+" AND ".join(cond)+")")
    if "document" in f or "number" in f:
        cond=[]
        if "document" in f:
            cond.append("instr(r.name,?)>0")
        if "number" in f:
            cond.append("r.number=?")
        expr="u.rowid IN (SELECT r.unit FROM refs r WHERE "+" AND ".join(cond)+")"
        if "document" in f and "number" not in f:
            expr="(instr(u.document,?)>0 OR "+expr+")"
            args.append(f["document"])
        parts.append(expr)
        args.extend(f[k] for k in ("document","number") if k in f)
    return " AND ".join(parts) or "1",args

def search_terms(query):
    terms=list(dict.fromkeys(tokens(query)))
    # Keep the explicit short-word query. On longer phrases single Han characters are too broad.
    terms=[t for t in terms if len(t)>1] or terms
    return " OR ".join('"'+t.replace('"','""')+'"' for t in terms[:96])

def lexical(db,expr,where,args,teacher,k):
    hits={}
    for table,field,weights in [("public_fts","正文","6,1,3"),("solution_fts","解析","1")]:
        if table=="solution_fts" and not teacher:
            continue
        sql=f"""SELECT u.rowid,bm25({table},{weights}) score FROM {table} JOIN units u ON u.rowid={table}.rowid
                WHERE {table} MATCH ? AND ({where}) ORDER BY score,u.rowid LIMIT ?"""
        for uid,score in db.execute(sql,[expr,*args,k]):
            if uid not in hits or score<hits[uid][0]:
                hits[uid]=(score,field)
    return sorted(hits,key=lambda u:(hits[u][0],u))[:k],hits

def public_meta(row,teacher):
    meta=json.loads(row["meta"])
    if not teacher and row["id"].startswith("questions:"):
        meta["sources"]=[s for s in meta["sources"] if s["role"] in {"stem","options"}]
        visible=set(re.findall(r"[a-fA-F0-9]{64}",row["body"]))
        meta["images"]=[i for i in meta["images"] if i in visible]
        meta.pop("generated",None)
        meta.pop("answer_status",None)
    return meta

def excerpt(body,q):
    body=IMAGE.sub("[图]",body)
    idx=body.casefold().find(q.casefold()) if q else 0
    start=max(0,idx-55)
    return body[start:start+240]

_PREVIEW_SPAN = re.compile(
    r"\$\$.*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[.*?\\\]|"
    r"<(?:sub|sup)>.*?</(?:sub|sup)>|</?[a-z][^>\n]{0,250}>|\[(?:图|公式略)\]", re.S | re.I)
_SENTENCE = re.compile(r"[。？！；\n]")


def preview(body,q,width=96):
    """Keep one continuous window. Never join text across a hidden equation."""
    body = IMAGE.sub("[图]",body)
    if len(body)<=width:
        return body
    def atom(m):
        return m[0] if len(m[0])<=width-2 else "[公式略]"
    body = _PREVIEW_SPAN.sub(atom,body)
    if len(body)<=width:
        return body
    match = re.search(re.escape(q),body,re.I) if q else None
    if not match and q:
        # A natural-language request may only share a few words with the hit.
        for word in list(dict.fromkeys(t for t in tokens(q) if len(t)>1))[:96]:
            match = re.search(re.escape(word),body,re.I)
            if match:
                break
    pivot = match.start() if match else 0
    start = max(0,pivot-width//3)
    stops = [x.end() for x in _SENTENCE.finditer(body,start,pivot)]
    if stops:
        start = stops[-1]
    # Pay for ellipses inside the budget. Include the entire matched formula
    # even when the ordinary left context would have pushed its end out.
    size = width-2
    spans = [m.span() for m in _PREVIEW_SPAN.finditer(body)]
    for a,b in spans:
        if a<=pivot<b:
            start = min(a,max(start,b-size))
            break
    for a,b in spans:
        if a<start<b:
            start = b
            break
    end = min(len(body),start+size)
    for a,b in spans:
        if a<end<b:
            end = a
            break
    # Trim a trailing fragment at a clause boundary when that still retains the
    # hit and most of the window. Never cut punctuation inside a formula.
    if end < len(body):
        lo = max(start+size*2//3, match.end() if match else 0)
        for found in reversed(list(re.finditer(r"[。！？；，\n]", body[lo:end]))):
            stop = lo+found.end()
            if not any(a<stop<b for a,b in spans):
                end = stop
                break
    return ("…" if start else "")+body[start:end].strip()+("…" if end<len(body) else "")

_catalogs = OrderedDict()
_catalog_lock = threading.Lock()


def document_catalog(db,base,cat,version=None,signature=None):
    """Cache only ownership. The caller checks source freshness on each search/open."""
    if not (version and signature):
        return _read_catalog(db,base,cat)
    if not vectors._budget():
        with _catalog_lock:
            _catalogs.clear()
        return _read_catalog(db,base,cat)
    dbfile = db.execute("PRAGMA database_list").fetchone()[2]
    stamp = vectors.file_stamp(Path(dbfile)) if dbfile else None
    if stamp is None:
        return _read_catalog(db,base,cat)
    slot = (dbfile,str(base.resolve()),cat)
    key = (version,signature,stamp)
    with _catalog_lock:
        cached = _catalogs.get(slot)
        if cached is not None and cached[0] == key:
            _catalogs.move_to_end(slot)
            return cached[1]
    data = _read_catalog(db,base,cat)
    # Limit both the number of open workspaces and the total number of retained rows.
    if len(data[0]) <= 50000 and vectors.file_stamp(Path(dbfile)) == stamp:
        with _catalog_lock:
            _catalogs.pop(slot,None)
            while len(_catalogs)>=8 or sum(len(x[1][0]) for x in _catalogs.values())+len(data[0])>50000:
                _catalogs.popitem(last=False)
            _catalogs[slot]=(key,data)
    return data


def _read_catalog(db,base,cat):
    """Resolve chunk owners from the current snapshot, including legacy chapter packages."""
    owners={}
    by_file={}
    files=defaultdict(list)
    rows=db.execute("""SELECT rowid,json_extract(meta,'$.file'),json_extract(meta,'$.source_sha')
                       FROM units ORDER BY rowid""")
    for uid,filename,source_sha in rows:
        if filename not in by_file:
            path=Path(filename)
            parent=path.parent.as_posix()
            # Revision-specific HTML exports are independent, openable slide decks.
            packaged=(path.suffix.lower()==".md" and parent!="." and
                      (source_sha or inside(base,path.parent/"manifest.json").is_file()))
            identity=("package/"+parent+"\0"+(source_sha or "")) if packaged else ("file/"+filename)
            doc_id=cat+":doc:"+digest(identity.encode())[:32]
            by_file[filename]=doc_id
            files[doc_id].append(filename)
        owners[uid]=by_file[filename]
    return owners,files

def _source_metadata(ws,cat,meta):
    """Recover the source array from an indexed note's own publication manifest.
    A multi-source module must never be attributed to an arbitrary first book."""
    if cat!="notes" or not meta.get("file"):return meta
    p=inside(source_root(ws,cat),Path(meta["file"]).parent/"manifest.json")
    if not p.is_file():return meta
    try:
        package=json.loads(p.read_text("utf-8-sig"))
        sources=package.get("sources",[])
        if not sources:return meta
        hashes=[r["sha256"] for r in sources]
        if not all(isinstance(h,str) and re.fullmatch("[0-9a-f]{64}",h) for h in hashes):return meta
        # A two-book checklist can have chapters unique to one source.
        # Only narrow at verified section anchors, never infer from the title.
        name=Path(meta["file"]).name
        expected=(package.get("files")or{}).get(name)
        section_map={r["id"]:r.get("sources",[])for r in package.get("sections",[]) if r.get("id")}
        if len(hashes)>1 and section_map and expected:
            entry=inside(source_root(ws,cat),meta["file"])
            raw=entry.read_bytes()
            if digest(raw)==expected:
                lines=raw.decode("utf-8-sig").splitlines()
                refs=[]
                for i,line in enumerate(lines,1):
                    match=re.fullmatch(r'<a id="([a-f0-9]{20})"></a>',line.strip())
                    if match and match[1]in section_map:refs.append((i,match[1]))
                lo=meta.get("line_start") or 1
                hi=meta.get("line_end") or len(lines)
                selected=set()
                for idx,(n,key) in enumerate(refs):
                    stop=refs[idx+1][0]-1 if idx+1<len(refs)else len(lines)
                    if stop>=lo and n<=hi:
                        selected.update(r["source_sha256"]for r in section_map[key])
                if selected and selected.issubset(set(hashes)):
                    hashes=sorted(selected)
                    meta["source_basis"]="section"
        meta["source_hashes"]=sorted(set(hashes))
        meta["source_sha"]=hashes[0] if len(meta["source_hashes"])==1 else None
    except (OSError,ValueError,AttributeError,KeyError,TypeError):
        pass
    return meta

def original_paths(ws,cat,base,meta):
    """Use backup conventions and declared source names, never an arbitrary manifest path."""
    backup=inside(ws,Path("Original_Backup")/CATEGORIES[cat])
    if not backup.is_dir():
        return []
    file=Path(meta["file"])
    sha=meta.get("source_sha")
    if cat=="textbooks" and re.fullmatch("[0-9a-f]{64}",sha or ""):
        candidates=[p.name for p in backup.glob("*__"+sha[:12]+".pdf")]
        if len(candidates)==1:
            return [str(inside(backup,candidates[0]))]
    manifest=inside(base,file.parent/"manifest.json")
    if not manifest.is_file():
        return []
    data=json.loads(manifest.read_text(encoding="utf-8-sig"))
    sources=data.get("sources") or [{"sha256":sha,"name":data.get("original") or data.get("source")}]
    originals=[]
    for entry in sources:
        if not isinstance(entry,dict):
            continue
        key,name=entry.get("sha256"),entry.get("name")
        if cat=="notes" and meta.get("source_hashes") and key not in meta["source_hashes"]:
            continue
        if not isinstance(name,str) or Path(name).name!=name or not re.fullmatch("[0-9a-f]{64}",key or ""):
            continue
        path=inside(backup,Path(key)/name)
        if path.is_file() and str(path) not in originals:
            originals.append(str(path))
    return originals

def open_document(db,base,cat,uid,version,teacher,offset,length,asset,signature=None):
    _,documents=document_catalog(db,base,cat,version,signature)
    files=documents.get(uid)
    if not files:
        raise ValueError("Unknown document")
    marks=",".join("?" for _ in files)
    rows=db.execute(f"SELECT * FROM units WHERE json_extract(meta,'$.file') IN ({marks}) ORDER BY rowid",files)
    slide_text=defaultdict(list)
    images={}
    title=None
    for row in rows:
        title=title or row["document"]
        meta=json.loads(row["meta"])
        for ref in meta.get("images",[]):
            images.setdefault(ref,row["id"])
        if Path(meta["file"]).suffix.lower()==".html":
            body=row["body"]
            if teacher and row["solution"]:
                body+="\n\n"+row["solution"]
            slide_text[meta["file"]].append(body)
    if asset is not None:
        if not isinstance(asset,str) or asset not in images:
            raise ValueError("Image does not belong to this document")
        return images[asset]
    paths=[inside(base,f) for f in files]
    # Keep the existing transport page size while paging across file boundaries.
    content=[]
    total=0
    for filename,path in zip(files,paths):
        block=("\n\n".join(slide_text[filename]) if filename in slide_text
               else path.read_text(encoding="utf-8-sig"))
        if total:
            block="\n\n"+block
        start=max(0,offset-total)
        end=min(len(block),offset+length-total)
        if start<end:
            content.append(block[start:end])
        total+=len(block)
    return dict(unit_id=uid,index_version=version,title=title,result_type="document",
                metadata=dict(document=title,files=list(files),material_paths=[str(p) for p in paths],
                              material_path=str(paths[0] if len(paths)==1 else paths[0].parent),images=list(images)),
                content="".join(content),total_length=total,next_offset=offset+length if offset+length<total else None)

def search(ws,root,model,*,scope,query="",filters=None,view="stem",mode="auto",limit=5,
           query_encoder=None,detail="full",prefer_main_tag=None):
    if scope is None:
        raise ValueError("Explicit search scope required")
    scopes=scope_list(scope)
    f={} if filters is None else filters
    check_filters(f)
    if detail not in DETAILS:
        raise ValueError("Unknown search detail")
    if prefer_main_tag is not None:
        check_filters({"main_tag":prefer_main_tag})
    if view not in {"teacher","stem"} or mode not in MODES or type(limit)!=int or not 1<=limit<=30:
        raise ValueError("Invalid search arguments")
    if not isinstance(query,str) or len(query)>2048 or not(query.strip() or f):
        raise ValueError("Supply a query or filters")
    q=query.strip()
    teacher=view=="teacher"
    direct=re.fullmatch(r"(?:questions:)?(\d{11})",q)
    formula=FORMULA.fullmatch(q) if q else None
    intent=bool(re.search("同.{0,2}原理|相似|换.{0,3}场景|类似|相同.{0,3}解法|语义|换.{0,3}说法",q))
    descriptive=len(re.findall(r"[\u3400-\u9fff]",q))>=8 or len(q.split())>=5
    statuses={}
    hits=[]
    identity=None
    query_vector=None
    tried=False
    encode_error=None
    with ExitStack() as stack:
        for cat in scopes:
            status=statuses[cat]={"state":"index_missing"}
            from index_maintenance import pending
            if pending(root,cat):
                status["state"]="refresh_pending"
                continue
            path=shard(root,cat)
            if not path.is_file():
                continue
            db=stack.enter_context(_snapshot(path))
            db.create_function("volume_name",1,volume_name,deterministic=True)
            db.create_function("contains_formula",2,contains_formula,deterministic=True)
            catalog=dict(db.execute("SELECT key,value FROM catalog"))
            if not catalog or catalog.get("format")!=FORMAT:
                status["state"]="index_not_ready"
                continue
            from index_maintenance import source_signature
            if catalog.get("signature")!=source_signature(ws,cat):
                status["state"]="refresh_pending"
                continue
            version=catalog["version"]
            status.update(state="ready" if int(catalog["count"]) else "empty",version=version)
            if not int(catalog["count"]):
                continue
            # Top-k chunks can all belong to the same file. Rank distinct results before limiting.
            k=int(catalog["count"])
            where,args=conditions(f,cat,teacher)
            lex=[]
            dense=[]
            lex_info={}
            dense_info={}
            if direct or formula or not q:
                if direct:
                    where+=" AND u.id=?"
                    args.append("questions:"+direct[1])
                if formula:
                    fields=["u.body","u.solution"] if teacher else ["u.body"]
                    where+=" AND ("+" OR ".join(f"contains_formula({field},?)" for field in fields)+")"
                    args.extend([formula_key(formula)]*len(fields))
                lex=[r[0] for r in db.execute("SELECT rowid FROM units u WHERE "+where+" ORDER BY id LIMIT ?",[*args,k])]
                status["route"]="exact" if direct or formula else "filters"
            else:
                expr=search_terms(q)
                if expr and (mode!="semantic"):
                    lex,lex_info=lexical(db,expr,where,args,teacher,k)
                status["route"]="lexical" if mode!="semantic" else "unavailable"
                use_semantic=mode in {"hybrid","semantic"} or mode=="auto" and intent
                if mode=="auto" and descriptive and not intent:
                    verbatim=False
                    for uid in lex[:5]:
                        snippet=db.execute("SELECT title,body,solution FROM units WHERE rowid=?",(uid,)).fetchone()
                        if any(q.casefold() in field.casefold() for field in (snippet if teacher else snippet[:2])):
                            verbatim=True
                            break
                    use_semantic=not verbatim
                if use_semantic:
                    try:
                        if not identity:
                            identity=vectors.recipe(model)
                        if not vectors.available(root,cat,version,identity):
                            raise ValueError("vector_index_missing_or_stale")
                        allowed=None if where=="1" else {r[0] for r in db.execute("SELECT rowid FROM units u WHERE "+where,args)}
                        if allowed is None or allowed:
                            if not tried:
                                tried=True
                                try:
                                    if query_encoder is None:
                                        raise ValueError("Query encoder unavailable")
                                    query_vector=query_encoder(q,identity)
                                except (RuntimeError,ValueError,OSError) as exc:
                                    encode_error=str(exc)
                            if query_vector is None:
                                raise ValueError(encode_error or "encoder unavailable")
                            dense,dense_info=vectors.rank(root,cat,version,identity,query_vector,allowed,teacher,k,unit_count=k)
                        status["route"]="semantic" if mode=="semantic" else "hybrid"
                    except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
                        status["semantic_status"]=str(exc)
            ranks={}
            for channel,order in (("lexical",lex),("semantic",dense)):
                for pos,uid in enumerate(order,1):
                    ranks.setdefault(uid,{})[channel]=pos
            if not ranks:
                continue
            base=source_root(ws,cat)
            owners,files=document_catalog(db,base,cat,version,catalog["signature"]) if cat!="questions" else ({},{})
            preferred = None
            if (cat=="questions" and prefer_main_tag and not direct and not formula and q
                    and "main_tag" not in f):
                hint,values = conditions({"main_tag":prefer_main_tag},cat,teacher)
                preferred = {x[0] for x in db.execute("SELECT u.rowid FROM units u WHERE "+hint,values)}
            winners={}
            for uid,rank in ranks.items():
                if mode=="semantic" and dense and status["route"]=="semantic":
                    score=dense_info[uid][0]
                elif mode=="lexical" and lex_info:
                    score=-lex_info[uid][0]
                else:
                    score=sum(1/(60+pos) for pos in rank.values())
                if preferred and uid in preferred:
                    # The hint changes order only, never the lexical or semantic universe.
                    score += (0.015 * max(0,1-abs(score)) if mode=="semantic" else 0.08 * abs(score))
                owner=owners.get(uid,uid)
                if owner not in winners or (score,-uid)>winners[owner]:
                    winners[owner]=(score,-uid)
            for owner,(score,neg_uid) in sorted(winners.items(),key=lambda pair:(-pair[1][0],str(pair[0])))[:limit]:
                uid=-neg_uid
                rank=ranks[uid]
                row=db.execute("SELECT * FROM units WHERE rowid=?",(uid,)).fetchone()
                meta=_source_metadata(ws,cat,public_meta(row,teacher))
                solution=lex_info.get(uid,(None,""))[1]=="解析" or dense_info.get(uid,(None,""))[1]=="solution"
                if formula and teacher and not contains_formula(row["body"],formula_key(formula)):
                    solution=True
                field="解析" if solution else ("题面" if cat=="questions" else "正文")
                body=row["solution"] if solution else row["body"]
                marker={} if preferred is None else {"preferred_tag_match":uid in preferred}
                if detail!="full":
                    item=dict(unit_id=row["id"] if cat=="questions" else owner,scope=cat,
                              title=row["title"] if cat=="questions" else row["document"],
                              matched_field=field,image_count=len(meta["images"]),
                              excerpt=preview(body,q,96 if detail=="preview" else 240),**marker)
                    if cat!="questions":
                        item["best_chunk"]={"unit_id":row["id"]}
                        item["source"]={k:meta[k] for k in ("page","slide","line_start","pdf_page_start") if k in meta}
                    hits.append((score,item))
                    continue
                document_fields={}
                if cat!="questions":
                    document_fields=dict(best_chunk={"unit_id":row["id"],"title":row["title"],"score":score},
                                         material_paths=[str(inside(base,name)) for name in files[owner]],
                                         original_paths=original_paths(ws,cat,base,meta))
                hits.append((score,dict(unit_id=row["id"] if cat=="questions" else owner,scope=cat,index_version=version,
                                  title=row["title"] if cat=="questions" else row["document"],matched_field=field,
                                  result_type="question" if cat=="questions" else "document",score=score,**document_fields,
                                   excerpt=excerpt(body,q),ranks=rank,**marker,
                                  image_count=len(meta["images"]),source={key:meta[key] for key in ("file","line_start","line_end","page","slide","kind","source_sha","source_hashes","pdf_page_start","pdf_page_end") if key in meta},
                                  **({"first_source":meta["sources"][0]} if meta.get("sources") else {}))))
    hits.sort(key=lambda x:(-x[0],x[1]["unit_id"]))
    return dict(scopes=scopes,status=statuses,results=[item for _,item in hits[:limit]])

def open_unit(ws,root,*,scope,unit_id,index_version,view="stem",asset=None,part="full",offset=0,length=12000):
    if scope is None:
        raise ValueError("Explicit open scope required")
    scopes=scope_list(scope)
    if not isinstance(unit_id,str) or ":" not in unit_id or unit_id.partition(":")[0] not in scopes:
        raise ValueError("Unit outside requested scope")
    if view not in {"teacher","stem"} or type(offset)!=int or offset<0 or type(length)!=int or not 1<=length<=20000:
        raise ValueError("Invalid open arguments")
    cat=unit_id.partition(":")[0]
    from index_maintenance import pending
    if pending(root,cat):
        raise ValueError("Published source changed. Wait for index refresh and search again.")
    if part not in {"full","stem","options","answer","explanation"} or (part!="full" and (cat!="questions" or asset is not None)):
        raise ValueError("Question part requested outside a question text view")
    if part in {"answer","explanation"} and view!="teacher":
        raise ValueError("Solution parts require the teacher view")
    with _snapshot(shard(root,cat)) as db:
        current=db.execute("SELECT value FROM catalog WHERE key='version'").fetchone()
        if not current or current[0]!=index_version:
            raise ValueError("Index version changed. Search again.")
        from index_maintenance import source_signature
        stamp=db.execute("SELECT value FROM catalog WHERE key='signature'").fetchone()
        if not stamp or stamp[0]!=source_signature(ws,cat):
            raise ValueError("Source version changed. Refresh the index.")
        if cat!="questions" and unit_id.startswith(cat+":doc:"):
            opened=open_document(db,source_root(ws,cat),cat,unit_id,index_version,view=="teacher",offset,length,asset,stamp[0])
            if asset is None:
                return opened
            unit_id=opened
        row=db.execute("SELECT * FROM units WHERE id=?",(unit_id,)).fetchone()
        if not row:
            raise ValueError("Unknown unit")
        meta=_source_metadata(ws,cat,public_meta(row,view=="teacher"))
        meta["material_path"]=str(inside(source_root(ws,cat),meta["file"]))
        if asset is not None:
            if not isinstance(asset,str) or asset not in meta["images"]:
                raise ValueError("Image does not belong to this unit/view")
            base=source_root(ws,cat)
            if cat=="questions":
                with closing(reader(inside(base,"exercises.sqlite3"))) as src:
                    item=src.execute("SELECT extension,bytes FROM images WHERE sha=?",(asset,)).fetchone()
                    if not item or digest(item[1])!=asset:
                        raise ValueError("Question image missing or changed")
                    ext,data=item
            elif cat=="slides" and asset.startswith("keye:"):
                import mmap
                source=inside(base,meta["file"])
                uid=asset[5:]
                if not re.fullmatch("[0-9a-f]{64}",uid):
                    raise ValueError("Invalid slide reference")
                with source.open("rb") as stream,mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as html:
                    match=re.search(b'"'+uid.encode()+br'"\s*:\s*"data:image/(jpeg|png|webp);base64,([a-zA-Z0-9+/=]+)"',html)
                    if not match:
                        raise ValueError("Slide reference unavailable")
                    ext="."+match[1].decode()
                    data=base64.b64decode(match[2],validate=True)
                if digest(data)!=uid:
                    raise ValueError("Slide reference changed")
            else:
                p=inside(base,asset)
                ext,data=p.suffix.lower(),p.read_bytes()
                if re.fullmatch("[a-f0-9]{64}",p.stem) and digest(data)!=p.stem:
                    raise ValueError("Published image differs from its content ID")
            if ext.lower() not in VISUAL:
                raise ValueError("Unsupported image type")
            mime={".jpeg":"jpeg",".jpg":"jpeg",".tif":"tiff"}.get(ext.lower(),ext.lower()[1:])
            return {"content":[{"type":"image","mimeType":"image/"+mime,"data":base64.b64encode(data).decode("ascii")}]}
        text=row["body"]
        if part!="full":
            with closing(reader(inside(source_root(ws,cat),"exercises.sqlite3"))) as src:
                material=src.execute("SELECT stem,options,answer,explanation FROM questions WHERE id=?",
                                     (unit_id.partition(":")[2],)).fetchone()
            if not material or "\n".join(filter(None,material[:2]))!=row["body"] or "\n".join(filter(None,material[2:]))!=row["solution"]:
                raise ValueError("Question source has changed. Refresh the index.")
            text=material[part]
        elif view=="teacher" and row["solution"]:
            text+="\n\n"+row["solution"]
        return dict(unit_id=unit_id,index_version=index_version,title=row["title"],metadata=meta,
                    content=text[offset:offset+length],next_offset=offset+length if offset+length<len(text) else None)

def dispatch(service,name,args):
    from retrieval_index import index_root
    folder=index_root(service.workspace)
    if name=="knowledge_open":
        fields=dict(args)
        reading=fields.pop("include_reading",False)
        if type(reading)is not bool:
            raise ValueError("include_reading must be boolean")
        value=open_unit(service.workspace,folder,**fields)
        if isinstance(value.get("content"),list):
            return value
        if reading:
            try:
                from behtml.references import related
                value["reading"]=related(service.workspace,value,fields.get("view","stem"))
            except (OSError,ValueError,ImportError,KeyError,TypeError,RuntimeError,sqlite3.Error):
                value["reading"]={"matched":False,"notice":"当前无可用的版本引用，请核对资料及阅读视图。"}
    else:
        from retrieval_jobs import submit
        def encode_query(query,identity):
            # Vectors depend on the query and encoder, never on the selected corpus.
            cache=getattr(service,"_knowledge_query_vectors",None)
            if cache is None:
                cache=service._knowledge_query_vectors={}
            key=(identity,query)
            if key not in cache:
                from embedding_api import open_api,settings
                from retrieval_vectors import QUERY_PREFIX
                model=service.mcp_root/"MODELS/Qwen3-Embedding-4B"
                if settings(model).get("endpoint"):
                    with open_api(model) as client:
                        vector=client.encode([QUERY_PREFIX+query])[0].tolist()
                else:
                    vector=submit(service,"query",identity,queries=[query])[0]
                if len(cache)>=64:
                    del cache[next(iter(cache))]
                cache[key]=vector
            return cache[key]
        value=search(service.workspace,folder,service.mcp_root/"MODELS/Qwen3-Embedding-4B",query_encoder=encode_query,**args)
    options = {"separators":(",",":")} if name=="knowledge_search" and args.get("detail","full")!="full" else {}
    return {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False,**options)}]}
