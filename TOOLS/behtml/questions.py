"""Question cards are projections. No per-question HTML is written during indexing."""
from __future__ import annotations
from collections import defaultdict
from functools import lru_cache
from bisect import bisect_right
import base64, hashlib, re, html, json
from .foundation import need, readonly, inside, reg_file, file_sha, Problem, metadata, get_one, epoch
from .catalog import bank

# Same escaped alt text, angle brackets and optional quoted title as the importer.
# Only the content hash is exposed to the renderer. Never resolve markdown file paths.
IMAGE=re.compile(r"""!\[(?:\\.|[^\]\\])*\]\(\s*(?=<?asset:([0-9a-f]{64}))(?:<asset:\1>|asset:\1)(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)""")
ROLES=('stem','options','answer','explanation')
LABELS={'stem':'题干','options':'选项','answer':'答案','explanation':'解析'}

def normalize(qid):
    need(isinstance(qid,str) and re.fullmatch(r'(?:questions:)?[0-9]{11}',qid),"请输入完整的 11 位题号，保留开头的零")
    return qid[-11:]

def available(catalog):
    return {item.sha:item for item in catalog.versions if item.kind=='papers'and item.extra.get('question_source')}

def restrict(db,visible):
    db.execute('PRAGMA query_only=OFF')
    try:
        # TEMP objects only; the main database is opened mode=ro.
        db.execute('CREATE TEMP TABLE allowed(sha TEXT PRIMARY KEY)')
        db.executemany('INSERT OR IGNORE INTO temp.allowed VALUES (?)',((s,) for s in visible))
    finally:
        db.execute('PRAGMA query_only=ON')

def browse(catalog,*,offset=0,limit=30,tag='',kind='',version_id='',query='',view='stem'):
    need(view in ('teacher','stem') and type(offset)is int and offset>=0 and type(limit)is int and 1<=limit<=100,'请检查视图和分页')
    need(all(isinstance(q,str) and len(q)<=256 for q in (tag,kind,query)),"筛选词无效")
    visible=available(catalog)
    if version_id:
        item=catalog.find(version_id)
        need(item.kind=='papers'and item.sha in visible,'本资料未建立逐题关联')
        visible={item.sha:item}
    if not visible:return dict(rows=[],total=0,offset=offset,next_offset=None)
    with readonly(bank(catalog.ws))as db:
        restrict(db,visible)
        args=[]
        where=["EXISTS(SELECT 1 FROM sources s JOIN temp.allowed a ON a.sha=s.doc_sha WHERE s.question_id=q.id AND s.role='stem')"]
        if tag:
            where.append("EXISTS(SELECT 1 FROM tags t WHERE t.question_id=q.id AND (t.path=? OR substr(t.path,1,length(?)+1)=?||'/'))")
            args.extend([tag]*3)
        if kind:where.append("q.type=?");args.append(kind)
        if query:where.append("(instr(q.stem,?)>0 OR q.id=?)");args.extend([query,query])
        cond=' WHERE '+' AND '.join(where)
        total=db.execute("SELECT count(*) FROM questions q"+cond,args).fetchone()[0]
        rows=[]
        for q in db.execute("SELECT id,type,substr(stem,1,260) AS text FROM questions q"+cond+" ORDER BY id LIMIT ? OFFSET ?",(*args,limit,offset)):
            item=dict(question_id=q['id'],kind=q['type'],excerpt=IMAGE.sub('〔图〕',q['text'])[:100])
            if view=='teacher':
                item['tags']=[r[0]for r in db.execute('SELECT DISTINCT path FROM tags WHERE question_id=? ORDER BY path',(q['id'],))]
            rows.append(item)
        return dict(total=total,offset=offset,next_offset=offset+limit if offset+limit<total else None,rows=rows)

@lru_cache(maxsize=200)
def _markers(file,mdstamp,original,origstamp,expected,mdsha):
    from .rendering import pdf_info
    need(file_sha(original)==expected and file_sha(file)==mdsha,"原件或转录内容已变化")
    page_count=pdf_info(original)['pages']
    markers=[]
    with file.open(encoding='utf8')as f:
        for n,line in enumerate(f,1):
            marker=re.match(r'^\s*#{1,6}\s*(?:\*\*)?原件第\s*(\d+)\s*页',line) or re.match(r'^\s*<!--\s*page\s*:\s*(\d+)\s*-->',line,re.I)
            if marker:
                if int(marker[1])!=len(markers)+1:return ()
                markers.append(n)
    return tuple(markers)if len(markers)==page_count else ()

def location(item,anchor):
    result={'precision':'document','anchor':anchor}
    match=re.fullmatch('L([0-9]+)-L([0-9]+)',anchor)
    if not match:return result
    start,stop=map(int,match.groups())
    result.update(precision='line',start_line=start,end_line=stop)
    if item.fmt!='pdf':return result
    try:
        full=inside(item.parent,'全文.md')
        marks=_markers(full,reg_file(full),item.source,reg_file(item.source),item.sha,item.meta['files']['全文.md'])
        first=bisect_right(marks,start)
        if first:
            result.update(precision='page_candidate',first=first,last=bisect_right(marks,stop),basis='连续页标，未认证版面坐标')
    except (OSError,ValueError,RuntimeError,ImportError,KeyError):
        result['basis']='页标不可核对'
    return result

def card(catalog,question_id,view='stem',include_images=False):
    need(view in ('stem','teacher'),'视图不存在')
    qid=normalize(question_id)
    visible=available(catalog)
    teacher=view=='teacher'
    roles=ROLES if teacher else ROLES[:2]
    with readonly(bank(catalog.ws))as db:
        row=db.execute("SELECT id,type,"+','.join(roles)+" FROM questions WHERE id=?",(qid,)).fetchone()
        need(row is not None,'题目不存在')
        refs=[s for s in db.execute('SELECT doc_sha,section,number,role,anchor FROM sources WHERE question_id=? ORDER BY doc_sha,section,number,role,anchor',(qid,)) if s['role']in roles]
        need(any(s['role']=='stem' and s['doc_sha']in visible for s in refs),'题目已撤回或缺少原卷')
        # A withdrawn source must not implicitly reappear via this question.
        hidden={s['role']for s in refs if s['doc_sha']not in visible}
        shown={s['role']for s in refs if s['doc_sha']in visible}
        blocked=hidden-shown
        result=dict(question_id=qid,kind=row['type'],view=view,parts={k:row[k]for k in roles if row[k]and k not in blocked})
        if teacher:
            result['sources']=[dict(version_id=item.version,material_id=item.material,title=item.name,format=item.fmt,
                section=r['section'],number=r['number'],role=r['role'],**location(item,r['anchor']))
                for r in refs for item in [visible.get(r['doc_sha'])]if item]
            result['tags']=[dict(m)for m in db.execute('SELECT path,scope,importance FROM tags WHERE question_id=?',(qid,))]
            result['generated']=[]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='generated_solution_parts'").fetchone():
                result['generated']=[dict(r)for r in db.execute('SELECT role,position FROM generated_solution_parts WHERE question_id=? ORDER BY role,position',(qid,)) if r['role']in result['parts']]
        allowed=set(h for body in result['parts'].values()for h in IMAGE.findall(body))
        result['image_count']=len(allowed)
        if include_images:
            images={};budget=32*1024**2
            for h in sorted(allowed):
                hit=db.execute('SELECT i.extension,i.bytes FROM images i JOIN question_images qi ON qi.sha=i.sha WHERE qi.question_id=? AND i.sha=? AND length(i.bytes)<=?',(qid,h,budget)).fetchone()
                if not hit:continue
                ext,blob=hit
                if hashlib.sha256(blob).hexdigest()!=h:continue
                kind='image/png' if blob.startswith(b'\x89PNG\r\n\x1a\n')else'image/jpeg'if blob.startswith(b'\xff\xd8\xff')else'image/webp'if blob.startswith(b'RIFF')and blob[8:12]==b'WEBP'else None
                if kind:
                    budget-=len(blob)
                    images[h]='data:'+kind+';base64,'+base64.b64encode(blob).decode()
            result['_images']=images
    return result

def render_text(text,images):
    """Do not interpret raw HTML, document links, or executable markdown."""
    try:
        from markdown_it import MarkdownIt
        from markdown_it.rules_inline import escape
        md=MarkdownIt('commonmark',{'html':False,'linkify':False,'breaks':True,'maxNesting':32})
        md.disable(['link','image','autolink','escape','emphasis','backticks'])
        md.enable('table')
        def plain(v):return md.render(v)
    except ImportError:
        def plain(v):return '<p>'+html.escape(v).replace('\n','<br>')+'</p>'
    out=[];start=0
    for img in IMAGE.finditer(text):
        out.append(plain(text[start:img.start()]))
        asset=images.get(img[1])
        out.append('<figure><img alt="题目插图" src="'+asset+'"></figure>' if asset else '<strong>缺图，需教师核对原件</strong>')
        start=img.end()
    out.append(plain(text[start:]))
    return ''.join(out)
