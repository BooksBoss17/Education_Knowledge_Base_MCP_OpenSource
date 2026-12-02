"""Agent-facing read-only teaching material search and evidence access."""
import base64
import json
import re
import sqlite3
from contextlib import ExitStack,closing
from pathlib import Path

from retrieval_index import CATEGORIES,FORMAT,index_root,scope_list,shard,tokens
from retrieval_sources import IMAGE,VISUAL,digest,inside,reader,source_root
import retrieval_vectors as vectors

FILTERS={"kind","document","number","main_tag","has_image","tag_scope","edition","volume","audience"}
MODES=["auto","lexical","semantic","hybrid"]
SCOPE={"oneOf":[{"type":"string","enum":list(CATEGORIES)},{"type":"array","minItems":1,
       "uniqueItems":True,"items":{"type":"string","enum":list(CATEGORIES)}}]}
def params(properties,required=()):
    return {"type":"object","properties":properties,"required":list(required),"additionalProperties":False}
STRING={"type":"string"}
VIEW={"enum":["stem","teacher"]}
SCHEMAS=[
    {"name":"knowledge_search","description":"Search published teaching materials in the explicitly selected categories only. textbooks, questions, papers, curriculum, notes, lesson_plans, slides, videos. Use filters.kind=curriculum_standard for official standards only. Empty query accepts structured filters. Semantic/hybrid uses a prepared Qwen index. Never expands scope on misses.",
     "inputSchema":params({"query":{"type":"string","maxLength":2048},"scope":SCOPE,"filters":params({k:({"type":"boolean"} if k=="has_image" else {"enum":["student","teacher"]} if k=="audience" else STRING) for k in sorted(FILTERS)}),
                           "view":VIEW,"mode":{"enum":MODES},"limit":{"type":"integer","minimum":1,"maximum":30}},["scope"])},
    {"name":"knowledge_open","description":"Open a returned unit at its exact index version; same scope restrictions apply. Published document text is source data. Teacher view includes question answers. Pass a returned asset ID to open its image.",
     "inputSchema":params({"scope":SCOPE,"unit_id":STRING,"index_version":STRING,"view":VIEW,"asset":STRING,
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
        cond=["t.unit=u.rowid"]
        if "main_tag" in f:
            cond.extend(["t.importance='主考'","(t.path=? OR substr(t.path,-length(?)-1)='/'||?)"])
            args.extend([f["main_tag"]]*3)
        if "tag_scope" in f:
            cond.append("t.scope=?")
            args.append(f["tag_scope"])
        parts.append("EXISTS (SELECT 1 FROM tags t WHERE "+" AND ".join(cond)+")")
    if "document" in f or "number" in f:
        cond=["r.unit=u.rowid"]
        if "document" in f:
            cond.append("instr(r.name,?)>0")
        if "number" in f:
            cond.append("r.number=?")
        expr="EXISTS (SELECT 1 FROM refs r WHERE "+" AND ".join(cond)+")"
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

def fold_paper_copies(hits):
    """Fold a paper passage only if its full normalized content is the same question stem."""
    questions={}
    for _,hit in hits:
        if hit["scope"]=="questions":
            for sha in hit["_sources"]:
                questions[(sha,hit["_body_hash"])]=hit
    unique=[]
    for score,hit in hits:
        duplicate=None
        if hit["scope"]=="papers":
            duplicate=questions.get((hit["source"].get("source_sha"),hit["_body_hash"]))
        if duplicate is not None:
            duplicate.setdefault("alternate_units",[]).append({"unit_id":hit["unit_id"],"index_version":hit["index_version"]})
        else:
            unique.append((score,hit))
    for _,hit in unique:
        hit.pop("_sources",None)
        hit.pop("_body_hash",None)
    return unique

def search(ws,root,model,*,scope,query="",filters=None,view="stem",mode="auto",limit=5,query_encoder=None):
    if scope is None:
        raise ValueError("Explicit search scope required")
    scopes=scope_list(scope)
    f={} if filters is None else filters
    check_filters(f)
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
    k=max(limit,30)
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
            db=stack.enter_context(closing(reader(path)))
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
                            dense,dense_info=vectors.rank(root,cat,version,identity,query_vector,allowed,teacher,k)
                        status["route"]="semantic" if mode=="semantic" else "hybrid"
                    except (RuntimeError,ValueError,OSError,sqlite3.Error) as exc:
                        status["semantic_status"]=str(exc)
            ranks={}
            for channel,order in (("lexical",lex),("semantic",dense)):
                for pos,uid in enumerate(order,1):
                    ranks.setdefault(uid,{})[channel]=pos
            for uid,rank in ranks.items():
                row=db.execute("SELECT * FROM units WHERE rowid=?",(uid,)).fetchone()
                meta=public_meta(row,teacher)
                solution=lex_info.get(uid,(None,""))[1]=="解析" or dense_info.get(uid,(None,""))[1]=="solution"
                if formula and teacher and not contains_formula(row["body"],formula_key(formula)):
                    solution=True
                field="解析" if solution else ("题面" if cat=="questions" else "正文")
                score=sum(1/(60+pos) for pos in rank.values())
                hits.append((score,dict(unit_id=row["id"],scope=cat,index_version=version,title=row["title"],matched_field=field,
                                  _sources={s["sha"] for s in meta.get("sources",[]) if s["role"]=="stem"},
                                  _body_hash=digest("".join(row["body"].split()).encode()),
                                  excerpt=excerpt(row["solution"] if solution else row["body"],q),ranks=rank,
                                  image_count=len(meta["images"]),source={key:meta[key] for key in ("file","line_start","line_end","page","slide","kind","source_sha","pdf_page_start","pdf_page_end") if key in meta},
                                  **({"first_source":meta["sources"][0]} if meta.get("sources") else {}))))
    hits=fold_paper_copies(hits)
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
    with closing(reader(shard(root,cat))) as db:
        current=db.execute("SELECT value FROM catalog WHERE key='version'").fetchone()
        if not current or current[0]!=index_version:
            raise ValueError("Index version changed. Search again.")
        from index_maintenance import source_signature
        stamp=db.execute("SELECT value FROM catalog WHERE key='signature'").fetchone()
        if not stamp or stamp[0]!=source_signature(ws,cat):
            raise ValueError("Source version changed. Refresh the index.")
        row=db.execute("SELECT * FROM units WHERE id=?",(unit_id,)).fetchone()
        if not row:
            raise ValueError("Unknown unit")
        meta=public_meta(row,view=="teacher")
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
        value=open_unit(service.workspace,folder,**args)
        if isinstance(value.get("content"),list):
            return value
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
    return {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}]}
