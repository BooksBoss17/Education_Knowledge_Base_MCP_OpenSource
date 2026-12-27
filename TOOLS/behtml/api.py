"""MCP extension. Public calls are scoped to the host's already resolved workspace."""
from __future__ import annotations
import json,threading,os,re
from . import jobs,questions,taxonomy,references,VERSION
from .foundation import root,metadata,need,get_one,Problem,problem,token,epoch
from .catalog import Catalog,details,manage,FOLDERS
from .reader import Reader,download

def tool(name,info,fields,required=()):
    return dict(name=name,description=info,inputSchema=dict(type="object",additionalProperties=False,
        properties=fields,required=list(required)))

def choice(*values):return dict(type='string',enum=list(values))
def text(desc):return dict(type='string',description=desc)
def integer(lo=0,hi=10000000):return dict(type='integer',minimum=lo,maximum=hi)
def array(limit=100):return dict(type='array',items=dict(type='string'),maxItems=limit)
def flag():return {'type':'boolean'}

VER=text('已发布来源的 version_id，由 knowledge_catalog 返回。')
MID=text('当前阅读目录的 material_id。')
DRAFT=text('临时预览编号，30 分钟有效，不发布。')
QID=text('11 位题 ID，保留前导零。')
VIEW=choice('stem','teacher')
FIELDS={'offset':integer(),'limit':integer(1,100),'query':text('标题或题干关键词')}
STATES=('rename','move','withdraw','restore','replace','undo_replace')
SCHEMAS=[
 tool('knowledge_catalog','浏览原件菜单，按分类列资料、核对来源、查看目录详情或打开本机阅读入口。list 和 audit 不创建预览。变更仅作用于阅读目录，须教师确认。',
   dict(action=choice('list','get','summary','audit','reader','history','versions','resolve',*STATES),
        reference=text('从本机阅读器复制的 EKB1 引用'),source_sha256=text('已核实的原件摘要'),version_id=VER,material_id=MID,view=VIEW,category=choice(*FOLDERS),format=text('如 pdf、docx'),folder=text('阅读目录'),
        revision=integer(),value=text('新名称、相对目录，或用来替代当前资料的新 material_id'),confirmed=flag(),**FIELDS),['action']),
 tool('behtml_convert','对指定资料版本或获准临时文件登记本机原版预览；只补预览，不启动内容转录。sync 仅补缺失或指定范围，resume 按 event 接续中断登记，均须明确确认。',
   dict(action=choice('prepare','sync','retry','resume'),event=text('待接续的独立预览登记编号'),version_id=VER,source=text('临时文稿的绝对路径或教学空间相对路径。只支持 DOC、DOCX、PDF'),
        draft_id=DRAFT,category=choice(*FOLDERS),offset=integer(),limit=integer(1,100),confirmed=flag(),force=flag(),large_document=flag())),
 tool('behtml_status','查询原版预览状态、依赖、断点、失败原因与受管任务，不读取原稿正文。',
   dict(action=choice('summary','get','capabilities','pending'),version_id=VER,draft_id=DRAFT,offset=integer(),limit=integer(1,100))),
 tool('behtml_open','获取本机短时阅读入口。可浏览全部原件、题卡、Word 固定版式、PDF、课件或视频；按页或秒定位。题面不提供答案。',
   dict(reference=text('教师本机阅读引用，配合 view=teacher 使用'),version_id=VER,question_id=QID,draft_id=DRAFT,page=integer(1,10000),seconds=dict(type='number',minimum=0),
        view=VIEW,library=flag(),slide_id=text('从目录取得的可页单页标识'))),
 tool('behtml_export','仅在明确要求时导出独立网页或 PDF 至工作区 Output/BeHTML。限有权分享的题卡或 PDF、Word 阅读成品。',
   dict(format=choice('html','pdf'),version_id=VER,question_id=QID,draft_id=DRAFT,view=VIEW,confirmed=flag()),['confirmed']),
 tool('knowledge_questions','分页浏览可用题目。get 返回题面；教师视图另有原题出处与补写信息。locate 给出有依据的位置，set_page、reset_page 仅记录教师核对后的独立页码校正。',
   dict(action=choice('list','get','locate','set_page','reset_page'),
        binding=text('本次 locate 的校正依据'),revision=integer(),confirmed=flag(),first=integer(1,10000),last=integer(1,10000),view=VIEW,question_id=QID,version_id=VER,tag=text('完整标签或上级路径'),
        kind=text('题型'),**FIELDS),['action']),
 tool('knowledge_taxonomy','独立学科标签与附加题型。教师可从资料、明确指定的网页或文档拟稿，确认后启用。恢复既有任务时沿用其版本。',
   dict(action=choice('guide','list','show','draft','activate','reset'),profile=text('方案名，可按学校、教师、学段区分，默认 default'),
        subject=text('学科和学段'),sources=array(),types=array(48),aliases=dict(type='object',additionalProperties=dict(type='string')),
        path=text('当前教学空间内 UTF-8 词表.md 或 .txt'),markdown=text('三级标题、列表叶标签'),
        expected=text('已启用版本或 builtin'),edition=text('草稿或历史版本'),confirmed=flag()),['action'])]
NAMES={s['name']for s in SCHEMAS}
LOCK=threading.RLock()

def get_reader(service):
    with LOCK:
        if not hasattr(service,'_behtml_reader'):service._behtml_reader=Reader(service.workspace,input_roots=getattr(service,'allowed',()))
        return service._behtml_reader

def close(service):
    reader=getattr(service,'_behtml_reader',None)
    if reader:reader.close()

def select(ws,c,a):
    need(bool(a.get('version_id'))!=bool(a.get('draft_id')),'请指定一份资料版本或临时文稿')
    if a.get('draft_id'):return jobs.draft(ws,a['draft_id'])
    return c.find(a['version_id'])

def page_opts(a):
    return dict(offset=a.get('offset',0),limit=a.get('limit',50))

def catalog_action(service,ws,a):
    action=a['action']
    if action=='reader':return get_reader(service).library(a.get('view','teacher'))
    need(a.get('view','teacher')=='teacher','原件浏览仅适用于教师。题面请使用题库。')
    c=Catalog(ws)
    params=page_opts(a)
    if action=='resolve':
        need(bool(a.get('reference'))!=bool(a.get('source_sha256')),'请选用引用或原件摘要')
        if a.get('reference'):return references.resolve(c,a['reference'])
        sha=a['source_sha256']
        need(re.fullmatch('[a-f0-9]{64}',sha),'原件摘要无效')
        rows=[]
        for item in c.versions:
            if sha==item.sha and (not a.get('category')or a['category']==item.kind):
                item.verify(ws)
                rows.append(item.view())
        return dict(items=rows,matched=bool(rows))
    if action in ('list','history'):
        result=c.list(cat=a.get('category'),fmt=a.get('format'),query=a.get('query',''),folder=a.get('folder'),
                      history=action=='history',**params)
        with metadata(ws)as db:
            for r in result['rows']:
                rec=get_one(db,'SELECT p.* FROM plans p JOIN links l ON l.preview_key=p.key WHERE l.version=?',r['version_id'])
                r['preview']=jobs.row_status(rec)['state']
        return result
    if action in ('summary','audit'):
        summary=c.summary()
        if action=='audit':summary['held_items']=c.excluded[params['offset']:params['offset']+params['limit']]
        return summary
    if action=='get':
        if a.get('version_id'):item=c.find(a['version_id'])
        else:
            item=c.current.get(a.get('material_id'));need(item,'未找到当前资料')
        item.verify(ws)
        return dict(**item.view(),source_sha256=item.sha,preview=jobs.status(ws,item),
            entries=details(item,**params),other_versions=[x.view() for x in c.by_material[item.material] if x!=item and not x.hidden and not x.replaced])
    if action=='versions':
        mid=a.get('material_id');need(mid in c.by_material,"未找到资料")
        with metadata(ws)as db:
            log=[dict(row)for row in db.execute('SELECT seq,action,stamp FROM changes WHERE material=? ORDER BY seq DESC LIMIT ? OFFSET ?',
                (mid,params['limit'],params['offset']))]if db is not None else []
        return dict(versions=[dict(**x.view(),hidden=x.hidden,replaced=x.replaced)for x in c.by_material[mid]],changes=log,
                    replacement=c.ctx['old'].get(mid))
    return manage(c,action,a.get('material_id'),a.get('revision'),a.get('confirmed'),a.get('value'))

def prepare(service,ws,a):
    action=a.get('action','prepare')
    if a.get('large_document'):
        need(action=='retry' and a.get('confirmed') is True,'大文档档位仅用于教师确认后的单次重试')
    if action=='resume':
        need(a.get('confirmed')is True and set(a)=={'action','event','confirmed'},'按单个事件确认接续，不重跑原发布')
        return jobs.resume(ws,a['event'],input_roots=service.allowed)
    need('event'not in a,'只有 resume 接受登记编号')
    if action=='sync':
        need(a.get('confirmed')is True and not any(k in a for k in ['source','draft_id','version_id']),"批量补建须明确范围并由教师确认")
        c=Catalog(ws)
        rows=c.list(cat=a.get('category'),**page_opts(a))
        picked=[c.find(x['version_id']) for x in rows['rows']]
        res=jobs.enqueue(ws,picked,force=a.get('force',False),input_roots=service.allowed)
        return dict(**res,total=rows['total'],next_offset=rows['next_offset'],signature=c.summary()['signature'])
    need(action in ('prepare','retry'),'预览动作无效')
    need(sum(bool(a.get(k))for k in ('source','draft_id','version_id'))==1,'请指定一个预览对象')
    if a.get('force'):need(a.get('confirmed')is True,'重建已有副本需确认')
    need(not (a.get('large_document') and a.get('source')),'大文档重试应传已登记的编号')
    item=jobs.temporary(ws,service.allowed,a['source']) if a.get('source')else select(ws,Catalog(ws)if a.get('version_id')else None,a)
    if a.get('large_document'):
        need(item.fmt in ('doc','docx') and jobs.status(ws,item).get('problem')in ('office','worker','timeout','limit'),
             '大文档重试仅适用于资源不足的既有 Word 任务')
    result=jobs.enqueue(ws,[item],force=a.get('force',False),large_document=a.get('large_document',False),
                        input_roots=service.allowed)['entries'][0]
    if item.kind=='temporary':result.update(item.extra)
    return result

def status(ws,a):
    if a.get('action')=='capabilities':return dict(version=VERSION,probe=jobs.probe(),catalog='publication_v1',formats=['pdf','doc','docx','slides','videos','questions'])
    if a.get('version_id')or a.get('draft_id'):
        return jobs.status(ws,select(ws,Catalog(ws)if a.get('version_id')else None,a))
    need(a.get('action')!='get','请指定资料版本或临时编号')
    with metadata(ws)as db:
        if db is None:return dict(states={},events={},pending=[],pending_events=[])
        states=dict(db.execute("SELECT state,count(*) FROM plans GROUP BY state"))
        events=dict(db.execute("SELECT state,count(*) FROM receipt_events GROUP BY state"))
        result=dict(states=states,events=events)
        if a.get('action')=='pending':
            result['pending_events']=[dict(r)for r in db.execute(
                "SELECT event_id event,scope,updated FROM receipt_events WHERE state='pending' ORDER BY updated,event_id LIMIT ? OFFSET ?",
                (a.get('limit',50),a.get('offset',0)))]
            result['pending']=[dict(r)for r in db.execute("SELECT l.version version_id,l.route,p.state,p.updated,p.problem,p.manager_job job_id FROM links l JOIN plans p ON p.key=l.preview_key WHERE p.state!='ready' AND l.route!='temporary' ORDER BY p.updated DESC LIMIT ? OFFSET ?",(a.get('limit',50),a.get('offset',0)))]
        return result

def dispatch(service,name,args):
    if name in ('behtml_convert','behtml_export'):
        service.vision.require()
    schema=next(x['inputSchema']for x in SCHEMAS if x['name']==name)
    need(isinstance(args,dict) and set(args)<=schema['properties'].keys() and set(schema['required'])<=args.keys(),"请按工具声明提供参数")
    for k,v in args.items():
        spec=schema['properties'][k]
        if 'enum'in spec:need(v in spec['enum'],"参数取值错误")
        typ=spec.get('type')
        if typ=='integer':need(type(v)is int and spec['minimum']<=v<=spec['maximum'],"分页或序号无效")
        if typ=='boolean':need(type(v)is bool,'需要布尔值')
        if typ=='string':need(isinstance(v,str),'参数需为文字')
        if typ=='array':need(isinstance(v,list) and len(v)<=spec['maxItems']and all(isinstance(z,str)for z in v),'列表格式异常')
    ws=root(service.workspace);a=dict(args)
    if name=='knowledge_catalog':return catalog_action(service,ws,a)
    if name=='knowledge_taxonomy':return taxonomy.handle(ws,**a)
    if name=='behtml_status':return status(ws,a)
    if name in ('behtml_convert','behtml_export'):
        if name=='behtml_convert':return prepare(service,ws,a)
    view=a.get('view','stem'if a.get('question_id')or name=='knowledge_questions'else'teacher')
    if name=='behtml_open' and a.get('library'):
        need(not a.get('reference'),'请单独打开目录或引用')
        need(not any(a.get(k)for k in ('version_id','draft_id','question_id')),"请分别指定目录或单条资料")
        return get_reader(service).library(view)
    c=Catalog(ws)
    if name=='behtml_open' and a.get('reference'):
        need(set(a)=={'reference','view'} and a['view']=='teacher','教师阅读引用请单独使用，并指定教师视图')
        a=references.resolve(c,a['reference'])
    if name=='knowledge_questions':
        if a['action']=='list':
            need(not set(a).intersection(('first','last','revision','binding','confirmed')),'请按操作选择对应参数')
            return questions.browse(c,**{k:v for k,v in a.items()if k not in ('action','question_id')})
        if a['action']in ('locate','set_page','reset_page'):return locate(ws,c,a,view)
        need(not set(a).intersection(('first','last','revision','binding','confirmed')),'请按操作选择对应参数')
        return questions.card(c,a.get('question_id'),view)
    need(sum(bool(a.get(k))for k in ('version_id','draft_id','question_id'))==1,'请选择一个受控阅读对象')
    if name=='behtml_export':
        need(a.get('confirmed')is True,'导出前请教师确认')
        return download(ws,None if a.get('question_id')else select(ws,c,a),a.get('question_id'),view,a.get('format','html'),c)
    if name=='behtml_open':
        reader=get_reader(service)
        if a.get('question_id'):return reader.card(a['question_id'],view)
        need(view=='teacher',"题面不能打开原件")
        item=select(ws,c,a);n=a.get('page',1)
        if a.get('slide_id'):
            need(item.kind=='slides','这不是课件')
            n=next((i for i,s in enumerate(item.meta['pages'],1)if s['id']==a['slide_id']),0)
        if item.fmt in ('doc','docx')and not jobs.status(ws,item).get('state')=='ready':
            with metadata(ws)as db:
                r=get_one(db,'SELECT result FROM plans WHERE key=?',jobs.key_for(ws,item))
            if not r or not r[0]:return dict(ready=False,status=jobs.status(ws,item),next='请用 behtml_convert 生成版式并检查状态。')
        return reader.document(item,n,a.get('seconds',0))
    raise Problem("未提供此能力")

def locate(ws,c,a,view):
    need(view=='teacher',"精确回源仅限教师")
    q=questions.card(c,a.get('question_id'),view)
    item=c.find(a.get('version_id'))
    origins=[r for r in q['sources']if r['role']=='stem'and r['version_id']==item.version]
    need(origins,"该版本不是本题题干的来源")
    result=dict(question_id=q['question_id'],version_id=item.version,precision='document',anchors=origins)
    if a.get('action')in ('set_page','reset_page'):
        return references.save(ws,q,item,origins,a)
    try:
        correction,info=references.binding(ws,q,item,origins)
        result.update(binding=correction['binding'],revision=correction['revision'],
                      render_sha256=info['sha256'],pages=info['pages'])
        if 'first'in correction:
            return dict(result,precision='teacher_page',first=correction['first'],last=correction['last'],basis='教师校正')
    except (OSError,ValueError,RuntimeError,ImportError,KeyError):
        return dict(result,basis='当前版式无法核对，保留原卷和行号。')
    if all(x.get('first')and x['last']<=info['pages'] for x in origins):
        return dict(result,precision='page_candidate',first=min(x['first']for x in origins),last=max(x['last']for x in origins),basis='连续页标')
    try:
        from .locator import locate as infer
        pdf,meta=jobs.ready_file(ws,item)
        need(meta.get('engine')!='native-pdf' and item.fmt in jobs.FORMATS and not meta.get('previous'),'预览版本待核实')
        result.update(infer(pdf,q['parts']['stem']))
        result['render_sha256']=meta['sha256']
    except Exception:result.update(basis='未能可靠定位，保留原卷和行号。')
    return result
