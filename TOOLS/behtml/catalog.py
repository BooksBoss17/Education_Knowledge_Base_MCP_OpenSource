"""Content-addressed, read-only discovery of published materials.
Never walk tmp, student directories or arbitrary folders listed by users.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import json, os, re, sqlite3
from .foundation import (Problem, data, dump, epoch, file_sha, get_one, indirect, inside, local, metadata,
                         need, problem, readonly, reg_file, root, safe_name, scope_id, short, token, valid_sha)

FOLDERS=dict(textbooks='TEXTBOOKS',papers='ASSIGNMENTS_EXAMS_AND_HANDOUTS',
             curriculum='CURRICULUM_STANDARDS_AND_RESEARCH_PAPERS',
             notes='STUDY_NOTES_AND_KNOWLEDGE_CHECKLISTS',slides='PPT',lesson_plans='LESSON_PLANS',
             videos='INSTRUCTIONAL_VIDEOS')
BANK='KNOWLEDGE_BASE/EXERCISE_BANK_SQLite/exercises.sqlite3'
ROUTES={'textbook_import':'textbooks','exercise_import':'papers','checklist_import':'notes',
        'ppt-import':'slides','lesson-plan-import':'lesson_plans','curriculum-research-import':'curriculum',
        'instructional-video-import':'videos'}

def bank(ws):
    return inside(ws,BANK)

def read_stamp(p):
    return reg_file(p)

@lru_cache(maxsize=768)
def _manifest(path,stamp):
    # Avoid retaining the large review payloads or source bytes.
    m=data(path)
    return {k:v for k,v in m.items() if k in (
        'sha256','source_sha256','source','sources','original_backup','source_name','schema','files',
        'id','title','name','backup','original','exports','revision','preview_sha256','pages','modules',
        'sections','review_status','content_sha256','player_sha256')}|{'_approved':bool(m.get('review'))}

def manifest(f):
    return _manifest(f,read_stamp(f))

@lru_cache(maxsize=1024)
def _front(f,stamp):
    need(stamp[2]>0,"空的教材分章")
    meta={}
    with f.open(encoding='utf-8-sig') as stream:
        need(stream.readline(50).strip()=='---',"缺少分章声明")
        for _ in range(64):
            line=stream.readline(8192)
            if line.strip()=='---':break
            k,_,v=line.partition(':')
            if k in {'source_sha256','source_filename','schema_version','part_order','pdf_page_start','pdf_page_end','review_status','title'}:
                meta[k]=json.loads(v)
        else:raise Problem("分章声明异常")
    need(meta.get('review_status')=='AGENT_REVIEWED' and meta.get('schema_version')=='textbook-organization-v1',
         "教材尚未完成审阅")
    return meta

def folders(parent):
    if not parent.is_dir():return
    for entry in sorted(os.scandir(parent),key=lambda x:x.name):
        if entry.name.startswith('.') or not entry.is_dir(follow_symlinks=False) or indirect(entry.stat(follow_symlinks=False)):continue
        if safe_name(entry.name):yield Path(entry.path)

def books(folder):
    for f in sorted(folder.glob('*.md')):
        yield f,_front(f,read_stamp(f))

def resolve_textbook(ws,s):
    p=inside(ws,'Original_Backup','TEXTBOOKS')
    found=[inside(p,t.name)for t in p.glob('*__'+s[:12]+'.pdf')]
    need(len(found)==1,"教材备份不唯一或缺失")
    return found[0]

def backup(ws,kind,s,name):
    need(safe_name(name) and valid_sha(s),"备份来源标识无效")
    return inside(ws,'Original_Backup',FOLDERS[kind],s,name)

def published_asset(folder,name,expected):
    # Existing DIAGRAMS are intentionally deduplicated on disk. Only compare the
    # bytes of a manifest-listed raster, never expose this pathname or write it.
    if re.fullmatch(r"DIAGRAMS/[0-9a-f]{64}\.(?:jpe?g|png|webp|bmp|tiff?)",name,re.I):
        import stat,hashlib
        p=inside(folder,'DIAGRAMS')/name.split('/')[1]
        a=p.lstat()
        need(p.stem==expected and stat.S_ISREG(a.st_mode) and not indirect(a),'无效的图件记录')
        with p.open('rb')as stream:
            need(os.path.samestat(a,os.fstat(stream.fileno())),"图件身份不一致")
            actual=hashlib.file_digest(stream,'sha256').hexdigest()
        return actual==expected and os.path.samestat(a,p.lstat())
    return file_sha(inside(folder,name))==expected

def document_facts(ws):
    path=bank(ws)
    if not path.is_file():return {}
    with readonly(path)as db:
        return {v[0]:(v[1],v[2])for v in db.execute(
            'SELECT sha,folder,markdown_sha FROM documents')}

def active_notes(ws):
    disabled=set(); active={}
    j=inside(ws,'KNOWLEDGE_BASE/knowledge-search/notes.maintenance.sqlite3')
    if j.is_file():
        with readonly(j)as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='retired'").fetchone():
                disabled.update(row[0] for row in db.execute('SELECT * FROM retired'))
    p=inside(ws,'tmp/checklist-import/staging.sqlite3')
    if p.is_file():
        with readonly(p)as db:
            for key,act,receipt in db.execute('SELECT id,active,receipt FROM drafts'):
                if not act or not receipt:disabled.add(key)
                else:active[key]=json.loads(receipt)
    return disabled,active

@dataclass
class Item:
    kind:str
    name:str
    source:Path
    sha:str
    parent:Path
    proof:Path
    meta:dict
    route_key:str
    extra:dict=field(default_factory=dict)
    material:str=''
    version:str=''
    relation:str=''
    folder:str=''
    revision:int=0
    hidden:bool=False
    replaced:bool=False
    def bind(self,ws):
        need(valid_sha(self.sha) and safe_name(self.name),'来源名称或摘要无效')
        need(self.source.is_file(),'来源文件缺失')
        reg_file(self.source)
        # The same handout may be cited by notes and the paper catalog.
        sid=scope_id(ws)
        self.material="m_"+token([sid,self.sha])[:32]
        self.version="v_"+token([sid,self.sha,self.kind,self.route_key])[:32]
        self.folder=self.kind
        return self
    @property
    def fmt(self):
        return self.source.suffix[1:].lower()
    def view(self):
        return dict(material_id=self.material,version_id=self.version,name=self.name,folder=self.folder,
                    category=self.kind,format=self.fmt,revision=self.revision,**self.extra)
    def verify(self,ws,full=False):
        need(file_sha(local(ws,self.source))==self.sha, "原件已变化，请重新核对")
        if self.kind=='temporary':
            current=data(local(ws,self.proof))
            need(current==self.meta and epoch()<current['expires'],"临时预览已变化或过期")
        elif self.kind=='textbooks':
            need(all(section['source_sha256']==self.sha for _,section in books(self.parent)), "教材来源变更")
        elif self.kind=='videos':
            need(inside(self.parent,'lesson.md').is_file(),"视频笔记已变更")
        else:
            f=local(ws,self.proof)
            need(token(manifest(f))==token(self.meta),"发布版本已变化")
            for name,expected in self.meta.get('files',{}).items():
                if full or name.endswith('.md') and self.kind=='papers':
                    need(valid_sha(expected) and published_asset(self.parent,name,expected),"发布内容与清单不符")
        if self.kind=='slides':
            for ext,value in self.meta['exports'].items():
                target=inside(self.parent,value['file'])
                need(target.suffix.lower()=='.'+ext and file_sha(target)==value['sha256'],"课件导出文件已变化")
        return self

def discover_package(ws,k,folder,ctx):
    if k=='textbooks':
        pages=list(books(folder))
        need(bool(pages),"无教材章节")
        sources={e['source_sha256']for f,e in pages}
        need(len(sources)==1,"同一教材的分章来源不一致")
        s=sources.pop();need(valid_sha(s),"教材摘要无效")
        src=resolve_textbook(ws,s);origin=pages[0][1]
        name=origin.get('source_filename',src.name)
        name=re.sub('__'+s[:12]+r'(?=\.pdf$)','',Path(name).name,flags=re.I)
        ranges=[{'title':v['title'],'order':v['part_order'],'start':v.get('pdf_page_start'),'end':v.get('pdf_page_end')}for _,v in pages]
        yield Item(k,name,src,s,folder,pages[0][0],{'chapters':ranges},token(ranges),{'sections':len(ranges)})
        return
    if k=='videos':
        lesson=inside(folder,'lesson.md')
        need(lesson.is_file(),"缺少视频笔记")
        key=folder.name.rpartition('--')[2]
        need(re.fullmatch('[0-9a-f]{24}',key),"视频标识无法核对")
        rec=ctx['video'].get(lesson.relative_to(ws).as_posix())
        if not rec:
            evidence=inside(ws,'tmp/instructional-video-import',key,'source.json')
            need(evidence.is_file(),"视频缺少来源登记")
            rec=data(evidence)
        expected=inside(ws,'Original_Backup',FOLDERS[k])
        source=inside(ws,rec['video'])
        need(source.is_relative_to(expected) and source.suffix.lower() in ('.mp4','.m4v','.webm','.mov','.mkv','.avi','.ogg'),"视频文件不在原件目录")
        need(token_for_video(ws,source,rec['sha256'])==key,"视频归属有误")
        yield Item(k,rec['title']+source.suffix,source,rec['sha256'],folder,lesson,rec,token([key,file_sha(lesson)]),{'duration':rec['duration']})
        return
    proof=inside(folder,'manifest.json')
    m=manifest(proof)
    s=m.get('source_sha256') or m.get('sha256')
    if k=='notes':
        key=m['id']
        if key in ctx['disabled']:return
        receipt=ctx['notes'].get(key)
        if not receipt:need(ctx['legacy'].get(('notes',key))==file_sha(proof),"清单尚无活跃发布回执")
        else:need(inside(ws,receipt['folder'])==folder and receipt['preview_sha256']==m['preview_sha256'],"清单回执版本不符")
        for r in m['sources']:
            h=r['sha256'];src=local(ws,r['backup'])
            related='papers' if 'full_text'in r else k
            need(src==backup(ws,related,h,r['name']),"来源路径与清单不一致")
            if related=='papers':
                need(h in ctx['papers'] and ctx['papers'][h][1]==r['transcription_sha256'],"讲义来源待核对")
            yield Item(k,r['name'],src,h,folder,proof,m,key,{'sections':sum(1 for section in m['sections'] if any(a['source_sha256']==h for a in section['sources']))})
        return
    need(valid_sha(s),"缺少来源摘要")
    if k=='papers':
        name=m['source']
        info=ctx['papers'].get(s)
        if info:
            need(info==(folder.relative_to(ws).as_posix(),m['files']['全文.md']),"试卷入库回执不一致")
        else:
            need(ctx['legacy'].get(('papers',s))==file_sha(proof),"全文仅在归档或待发布状态")
        yield Item(k,name,backup(ws,k,s,name),s,folder,proof,m,m['files']['全文.md'],{'question_source':bool(info)})
    elif k=='slides':
        need(m.get('schema')=='keye-ppt-import-v1' and set(m['exports'])=={'html','htmlppt'},"未确认的课件清单")
        src=backup(ws,k,s,m['original'])
        need(src==local(ws,m['backup']),"课件原件关系异常")
        for ext,v in m['exports'].items():
            need(safe_name(v['file']) and valid_sha(v['sha256']) and inside(folder,v['file']).is_file(),"缺少双格式成品")
        rev=m['revision']
        yield Item(k,src.name,src,s,folder,proof,m,token([rev,m['exports']]),{'slides':len(m['pages']),'deck_revision':rev})
    elif k=='curriculum':
        need(m['schema']=='curriculum-research-import-v1' and m['_approved'] and m['modules'],"缺少课标审核依据")
        yield Item(k,m['source'],backup(ws,k,s,m['source']),s,folder,proof,m,token(m['files']),{'pages':m['pages']})
    elif k=='lesson_plans':
        src=local(ws,m['original_backup'])
        need(src==backup(ws,k,s,m['source_name']) and m['_approved'],"教案回执不完整")
        yield Item(k,src.name,src,s,folder,proof,m,token(m['files']))

def token_for_video(ws,src,h):
    import hashlib
    return hashlib.sha256((src.parent.relative_to(ws).as_posix()+"\0"+h).encode()).hexdigest()[:24]

def context(ws,legacy=None):
    disabled,notes=active_notes(ws)
    with metadata(ws)as db:
        prefs={};superseded={};recordings={};saved={}
        if db is not None:
            prefs={r['material']:dict(r)for r in db.execute('SELECT * FROM presentations')}
            superseded=dict(db.execute('SELECT old_material,new_material FROM current_editions'))
            recordings={k:json.loads(v)for k,v in db.execute('SELECT * FROM recordings')}
            saved={(a,b):c for a,b,c in db.execute('SELECT * FROM legacy')}
    if legacy:saved.update(legacy)
    return dict(disabled=disabled,notes=notes,papers=document_facts(ws),legacy=saved,prefs=prefs,old=superseded,video=recordings)

def decorate(ws,item,ctx):
    item.bind(ws)
    pref=ctx['prefs'].get(item.material)
    if pref:
        item.name=pref['name']or item.name
        item.folder=pref['folder']or item.kind
        item.revision=pref['revision']
        item.hidden=bool(pref['hidden'])
    item.replaced=item.material in ctx['old']
    return item

def packages(ws,k):
    base=inside(ws,'KNOWLEDGE_BASE',FOLDERS[k])
    for folder in folders(base):
        if k=='slides':
            for p in folders(folder):
                if (p/'manifest.json').is_file():yield p
        elif k in ('videos','textbooks') or (folder/'manifest.json').is_file():yield folder

class Catalog:
    def __init__(self,ws,legacy=None,verify=False,selected=None):
        self.ws=root(ws)
        self.ctx=context(self.ws,legacy)
        self.by_version={};self.by_material=defaultdict(list)
        self.excluded=[];self.by_source=defaultdict(list)
        for k in FOLDERS:
            if selected is not None and k not in selected:continue
            for folder in packages(self.ws,k):
                try:
                    group=[decorate(self.ws,x,self.ctx) for x in discover_package(self.ws,k,folder,self.ctx)]
                    if verify:
                        for x in group:x.verify(self.ws,True)
                    for item in group:
                        if item.version in self.by_version:
                            need(self.by_version[item.version].parent==folder,"资料版本重复，需核对来源")
                            continue
                        self.by_version[item.version]=item
                        self.by_material[item.material].append(item)
                        self.by_source[item.sha].append(item)
                except (ValueError,OSError,KeyError,TypeError,IndexError,AttributeError,sqlite3.Error)as exc:
                    self.excluded.append(dict(category=k,ref=token([k,folder.name])[:16],reason=problem(exc)))
        self.versions=[v for v in self.by_version.values()if not v.hidden and not v.replaced]
        self.current={}
        for item in self.versions:
            prior=self.current.get(item.material)
            if prior is None or (item.kind!='notes',item.extra.get('deck_revision',0))>(prior.kind!='notes',prior.extra.get('deck_revision',0)):
                self.current[item.material]=item

    def find(self,version):
        item=self.by_version.get(version)
        need(item and not item.hidden and not item.replaced,"版本不可见、已撤回或已更换，请刷新目录")
        return item

    def summary(self):
        return dict(materials=len(self.current),versions=len(self.versions),
            scopes=dict(Counter(v.kind for v in self.versions)),formats=dict(Counter(i.fmt for i in self.current.values())),
            held=len(self.excluded),withdrawn=sum(int(i.hidden or i.replaced) for i in self.by_version.values()),
            signature=token(sorted([v.version,v.revision]for v in self.versions)))

    def list(self,cat=None,fmt=None,query='',folder=None,offset=0,limit=50,history=False):
        need(not cat or cat in FOLDERS,"未知资料分类")
        need(type(offset)is int and offset>=0 and type(limit)is int and 1<=limit<=200,"请检查分页")
        need(isinstance(query,str) and len(query)<=300,'搜索词过长')
        source=list(self.by_version.values()) if history else self.versions
        found={}
        for item in source:
            if cat and item.kind!=cat:continue
            if folder and item.folder!=folder:continue
            if fmt and item.fmt!=fmt.lower().lstrip('.'):continue
            if query.strip().casefold() not in item.name.casefold():continue
            main=self.current.get(item.material)
            key=item.version if history else item.material
            if key not in found or item==main:found[key]=item
        rows=[]
        for a in sorted(found.values(),key=lambda x:(x.folder,x.name.casefold(),x.version))[offset:offset+limit]:
            rows.append(dict(**a.view(),categories=sorted(set(t.kind for t in self.by_material[a.material] if not t.hidden and not t.replaced)),hidden=a.hidden,replaced=a.replaced))
        return dict(rows=rows,offset=offset,total=len(found),next_offset=offset+limit if offset+limit<len(found)else None)

def details(item, offset=0,limit=50):
    need(type(offset)is int and offset>=0 and type(limit)is int and 1<=limit<=200,"请检查分页")
    d=item.meta
    if item.kind=='textbooks':rows=sorted(d['chapters'],key=lambda o:o['order'])
    elif item.kind=='curriculum':
        rows=[dict(title=Path(r['file']).stem,start=r.get('first_page'),end=r.get('last_page'))for r in d['modules']]
    elif item.kind=='notes':
        rows=[]
        for r in d['sections']:
            spans=[dict(pages=c.get('physical_pages'),lines=c.get('lines'))for c in r['sources'] if c['source_sha256']==item.sha]
            if spans:rows.append(dict(section_id=r['id'],title=r.get('title'),positions=spans))
    elif item.kind=='slides':rows=[dict(slide_id=p['id'],page=i,title=p.get('title',''))for i,p in enumerate(d['pages'],1)]
    elif item.kind=='videos':
        rows=[{'time':a,'title':b}for a,b in re.findall(r'^##\s+([0-9:]+)\s+(.+)$',item.proof.read_text(encoding='utf-8'),re.M)]
    else:rows=[]
    return dict(items=rows[offset:offset+limit],total=len(rows),next_offset=offset+limit if offset+limit<len(rows)else None)

def manage(catalog,action,material_id,revision,confirmed=False,value=None):
    need(action in ('rename','move','withdraw','restore','replace','undo_replace'),"不支持该操作")
    need(confirmed is True,"资料变动需教师确认")
    need(type(revision)is int and revision>=0,"请提供当前资料修订号")
    rows=catalog.by_material.get(material_id,[])
    need(rows,"资料不存在")
    current=rows[0]
    with metadata(catalog.ws,True)as db:
        old=get_one(db,'SELECT * FROM presentations WHERE material=?',material_id)
        need((old['revision']if old else 0)==revision==current.revision,"目录已变化，请刷新")
        name=old['name']if old else None
        folder=old['folder']if old else None
        hidden=current.hidden
        if action=='rename':
            name=short(value,180)
            need(safe_name(name),"名称格式无效")
        elif action=='move':
            folder=short(value,200)
            need(all(safe_name(v)and '\\'not in v for v in folder.split('/')),"请使用相对目录名称")
        elif action in ('withdraw','restore'):
            hidden=action=='withdraw'
        elif action=='replace':
            need(value!=material_id and value in catalog.current and not current.replaced,"请选择另一份可用资料")
            need(current.kind==catalog.current[value].kind,'只可在同一分类登记换版')
            need(not get_one(db,'SELECT 1 FROM current_editions WHERE old_material=? OR new_material=? OR old_material=?',value,value,material_id),"已存在换版关系")
            need(not get_one(db,'SELECT 1 FROM presentations WHERE material=? AND hidden=1',value),"目标已撤回")
            db.execute('INSERT INTO current_editions VALUES (?,?,?)',(material_id,value,epoch()))
        else:
            need(db.execute('DELETE FROM current_editions WHERE old_material=?',(material_id,)).rowcount==1,"没有这种换版关系")
        db.execute('INSERT OR REPLACE INTO presentations VALUES(?,?,?,?,?,?)',(material_id,name,folder,int(hidden),revision+1,epoch()))
        db.execute('INSERT INTO changes(material,action,details,stamp) VALUES(?,?,?,?)',
                   (material_id,action,dump({'previous':dict(old)if old else None,'new':value}),epoch()))
    return dict(material_id=material_id,revision=revision+1,action=action,
        scope='本地阅读目录和新访问凭证。原件、旧工具的独立访问和教学使用历史保留。')
