"""Preview jobs, isolated from the immutable content publication receipt."""
from __future__ import annotations
from collections import Counter
from pathlib import Path
from contextlib import contextmanager
from functools import lru_cache
import hashlib, json, os, re, runpy, sys, time, uuid
from .foundation import (Problem, data, dump, epoch, file_sha, get_one, inside, local, metadata,
   need, problem, root, short, token, valid_sha, scope_id, ensure, reg_file, permitted, atomic)
from .catalog import Catalog, Item, ROUTES, FOLDERS

PROGRAM='behtml-render'
ACTIVE={'QUEUED','STARTING','RUNNING','WAITING_RESOURCES','CANCEL_REQUESTED'}
HOST=Path(__file__).resolve().parents[2]
BUILD='behtml-1'
TMP='tmp/behtml-v1'
FORMATS={'pdf','doc','docx'}
def setup():
    config=HOST/'.local'/'behtml.json'
    if not os.environ.get('EKB_BEHTML_SOFFICE') and config.is_file():
        try:
            raw=data(config)
            exe=Path(raw['soffice'])
            need(exe.is_absolute() and file_sha(exe)==raw['sha256'],"排版程序已改变，请检查安装")
            os.environ['EKB_BEHTML_SOFFICE']=str(exe)
        except (OSError,KeyError,ValueError,TypeError):
            # An explicit but unusable selection must not discover a different office.
            os.environ['EKB_BEHTML_SOFFICE']=''
            return '已配置的 Word 排版程序不可用，请核对安装。其他格式仍可使用。'

@lru_cache(maxsize=1)
def probe():
    from .rendering import probe
    warning=setup()
    value=probe()
    if warning:value['word_problem']=warning
    return value

def profile(item):
    if item.fmt in FORMATS:
        env=probe()
        if item.fmt=='pdf':
            props=[env['version'],env['dependencies'].get('PyMuPDF')]
        else:props=env
    else:props='reuse'
    return token([BUILD,props])

def key_for(ws,item):
    return token([scope_id(ws),item.sha,item.fmt,profile(item),item.extra.get('draft_id')or
                  (item.version if item.kind in ('slides','videos')else 'published')])

def folder(ws,key):
    need(valid_sha(key),'成品编号错误')
    return ensure(ws,'PREVIEW','behtml-v1',key[:2],key)

def file_at(ws,key,generation):
    need(valid_sha(key) and re.fullmatch('[a-f0-9]{32}',generation),'预览标识错误')
    return inside(ws,'PREVIEW','behtml-v1',key[:2],key,generation+'.pdf')

def admin(ws,installation=HOST,*,input_roots=()):
    api=runpy.run_path(str(installation/'TOOLS/runtime_manager/bootstrap.py'))
    return api['client'](installation,Path(sys.executable),ws,input_roots)

def temporary(ws,roots,path):
    src=permitted(roots,path)
    need(src.suffix.lower()[1:]in FORMATS,"临时阅读支持 PDF、DOC 和 DOCX")
    if src.is_relative_to(ws):
        lead=src.relative_to(ws).parts[0].casefold()
        need(lead not in {'original_backup','knowledge_base','student_and_assessment_data','teaching_memory','tmp','preview'}
            and not lead.startswith('.'),"已入库资料请使用资料版本入口，不能绕过发布范围")
    expire_drafts(ws)
    ident=uuid.uuid4().hex
    p=ensure(ws,TMP,ident)
    suffix=src.suffix.lower()
    dest=inside(p,'input'+suffix)
    before=reg_file(src)
    need(before[2] <= (1024 if suffix=='.pdf'else 256)*1024**2, "输入过大")
    import shutil
    try:
        with src.open('rb')as f,dest.open('xb')as out:
            shutil.copyfileobj(f,out)
        digest=file_sha(dest)
        need(reg_file(src)==before and file_sha(src)==digest,"来源已更换，未创建预览")
        atomic(inside(p,'draft.json'),dump(dict(id=ident,name=src.name,sha=digest,expires=epoch()+1800,file=dest.name)).encode())
    except Exception:
        if dest.is_file()and reg_file(dest):dest.unlink()
        raise
    item=draft(ws,ident)
    with metadata(ws,True) as db:
        db.execute('INSERT INTO temp_sessions VALUES(?,?,?,?)',
                   (ident,item.version,file_sha(item.proof),item.extra['expires']))
    return item

def draft(ws,ident):
    need(isinstance(ident,str) and re.fullmatch('[a-f0-9]{32}',ident),'临时编号错误')
    p=inside(ws,TMP,ident)
    proof=inside(p,'draft.json');info=data(proof)
    need(info['id']==ident and info['expires']>epoch(),"临时阅读已过期")
    need(info['file']in ('input.doc','input.docx','input.pdf'),"临时文件类型错误")
    return Item("temporary",info['name'],inside(p,info['file']),info['sha'],p,proof,info,ident,
        {'draft_id':ident,'expires':info['expires']}).bind(ws)

def expire_drafts(ws,limit=12):
    """Remove only our registered, expired, unchanged copies during a later preview."""
    with metadata(ws)as db:
        if not get_one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='temp_sessions'"):
            return 0
        expired=list(db.execute("SELECT * FROM temp_sessions WHERE expires<=? ORDER BY expires LIMIT ?",(epoch(),limit)))
    removed=0
    for item in expired:
        try:
            ident=item['ident']
            need(re.fullmatch('[a-f0-9]{32}',ident),'临时记录无效')
            d=inside(ws,TMP,ident);proof=inside(d,'draft.json')
            need(file_sha(proof)==item['proof_sha'],'临时登记已改变')
            raw=data(proof)
            need(raw['id']==ident and raw['expires']==item['expires'] and raw['file']in ('input.pdf','input.doc','input.docx'),
                 '临时记录无效')
            source=inside(d,raw['file']);digest=raw['sha']
            version='v_'+token([scope_id(ws),digest,'temporary',ident])[:32]
            need(version==item['version'] and file_sha(source)==digest,'临时输入核对失败')
            with metadata(ws,True)as db:
                live=get_one(db,'SELECT * FROM temp_sessions WHERE ident=?',ident)
                if not live or tuple(live)!=tuple(item) or live['expires']>epoch():continue
                link=get_one(db,'SELECT * FROM links WHERE version=?',version)
                preview=None
                if link:
                    key=link['preview_key']
                    need(link['route']=='temporary' and link['source_sha']==digest and valid_sha(key) and
                         not get_one(db,'SELECT 1 FROM links WHERE preview_key=? AND version<>?',key,version),
                         '预览仍有其他引用')
                    plan=get_one(db,'SELECT * FROM plans WHERE key=?',key)
                    need(plan and plan['state'] in ('failed','ready','pending') and plan['source_sha']==digest and
                         key==token([scope_id(ws),digest,source.suffix[1:],plan['profile'],ident]),'临时任务尚未结束')
                    if plan['result'] and source.suffix!='.pdf':
                        info=json.loads(plan['result'])
                        preview=file_at(ws,key,info['generation'])
                        need(info['source_sha256']==digest and file_sha(preview)==info['sha256'],'临时副本有变化')
                # Never recurse or remove other files in a temporary folder.
                need(file_sha(proof)==item['proof_sha'] and file_sha(source)==digest,'已改变')
                if preview:preview.unlink()
                source.unlink();proof.unlink()
                if link:
                    db.execute('DELETE FROM plans WHERE key=?',(key,))
                    db.execute('DELETE FROM links WHERE version=?',(version,))
                db.execute('DELETE FROM temp_sessions WHERE ident=?',(ident,))
            removed+=1
            try:d.rmdir()
            except OSError:pass
        except (ValueError,KeyError,TypeError,OSError):
            continue
    return removed

def row_status(row):
    if not row:return {'state':'absent'}
    r=dict(state=row['state'],attempt=row['attempt'],updated=row['updated'],key=row['key'])
    if row['manager_job']:r['job_id']=row['manager_job']
    if row['problem']:r['problem']=row['problem']
    if row['result'] and row['state']=='ready':
        val=json.loads(row['result'])
        r.update({k:val[k] for k in ['pages','warnings','engine','generation','bytes','sha256','duration']if k in val})
    return r

def observer():
    service=runpy.run_path(str(HOST/'TOOLS/runtime_manager/bootstrap.py'))
    return service['runtime'](HOST)[2]()

def reconcile(ws,row,client=None):
    if not row or row['state']not in ('submitting','queued','running'):return row
    if row['manager_job']:
        try:
            if client is None:
                client=observer()
            state=client.status(row['manager_job'],workspace=ws)['state']
            if state in ACTIVE:return row
            code='interrupted_'+state.lower()
        except Exception:
            if epoch()-row['updated']<2400:return row
            code='manager_unavailable'
    elif epoch()-row['updated']<90:return row
    else:code='submission_interrupted'
    with metadata(ws,True)as db:
        db.execute("UPDATE plans SET state='failed', problem=?,updated=? WHERE key=? AND generation=? AND state IN ('submitting','queued','running')",
            (code,epoch(),row['key'],row['generation']))
        return get_one(db,'SELECT * FROM plans WHERE key=?',row['key'])

def status(ws,item,client=None,refresh=True):
    key=key_for(ws,item)
    with metadata(ws)as db:
        row=get_one(db,'SELECT * FROM plans WHERE key=?',key)
    if refresh:row=reconcile(ws,row,client)
    val=row_status(row)
    if refresh and row and row['manager_job'] and row['state'] in ('ready','failed'):
        try:
            state=(client or observer()).status(row['manager_job'],workspace=ws)['state']
            val['worker_state']=state
            if val['state']=='ready' and state not in ACTIVE and state!='SUCCEEDED':
                val['worker_warning']='已有成品，但管理器未报告正常退出，请先核对成品和作业回执。'
        except Exception:
            val['worker_state']='unavailable'
    if row and row['state']=='ready' and item.fmt in ('doc','docx'):
        p=file_at(ws,key,row['generation'])
        if not p.is_file() or reg_file(p)[2]!=val['bytes']:
            val.update(state='missing',problem='预览副本缺失或已改变')
    return dict(version_id=item.version,**val)

def update(ws,key,generation,fields,allowed):
    need(set(fields)<={'result','problem','state','manager_job'},'不支持的工作字段')
    with metadata(ws,True)as db:
        op=','.join(k+'=?'for k in fields)
        return db.execute('UPDATE plans SET '+op+',updated=? WHERE key=? AND generation=? AND state IN ('+
            ','.join('?'for _ in allowed)+')',(*fields.values(),epoch(),key,generation,*allowed)).rowcount==1

def _reserve(ws,item,force):
    key=key_for(ws,item);profile_key=profile(item)
    with metadata(ws)as db:
        row=get_one(db,'SELECT * FROM plans WHERE key=?',key)
    if row and row['state']in ('running','submitting','queued'):
        row=reconcile(ws,row)
    if row and row['state']=='ready' and not force:
        try:
            old=json.loads(row['result'])
            if item.fmt in ('doc','docx'):
                need(file_sha(file_at(ws,key,row['generation']))==old['sha256'],"预览文件变更")
            item.verify(ws)
        except (OSError,ValueError,KeyError):
            force=True
    with metadata(ws,True)as db:
        cur=get_one(db,'SELECT * FROM plans WHERE key=?',key)
        db.execute('INSERT OR REPLACE INTO links VALUES (?,?,?,?,?,?)',
            (item.version,item.material,key,item.sha,item.kind,epoch()))
        if cur and (cur['state'] in ('submitting','queued','running')or(cur['state']=='ready'and not force)or
                    row and cur['generation']!=row['generation']):
            return None,dict(version_id=item.version,**row_status(cur),reused=True)
        gen=uuid.uuid4().hex
        prior=cur['result'] if cur else None
        count=1 if not cur else cur['attempt']+1
        db.execute('INSERT OR REPLACE INTO plans VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (key,item.sha,item.fmt,'submitting',None,count,epoch(),prior,None,profile_key,gen))
    spec={'key':key,'generation':gen,'version':item.version}
    if 'draft_id'in item.extra:spec['draft_id']=item.extra['draft_id']
    return spec,dict(key=key,version_id=item.version,state='submitting',attempt=count,reused=False)

def enqueue(ws,items,*,force=False,client=None,chunk_size=6,large_document=False,input_roots=()):
    """Persist reservations before submission. No document, tag or index transaction spans rendering."""
    ws=root(ws)
    results=[];pending=[]
    for item in items:
        try:
            req,entry=_reserve(ws,item,force)
            if req:pending.append((req,entry))
            results.append(entry)
        except Exception as exc:
            results.append(dict(version_id=item.version,state='failed',problem=problem(exc)))
    for ix in range(0,len(pending),chunk_size):
        batch=pending[ix:ix+chunk_size]
        try:
            if not client:client=admin(ws,input_roots=input_roots)
            if large_document:
                for req,_ in batch:req['large_document']=True
            payload={'entries':[req for req,_ in batch]}
            need(type(large_document)is bool,'预算选项无效')
            resources=dict(extra_private_bytes=7*1024**3,extra_physical_bytes=6*1024**3,extra_gpu_mib=0) if large_document else {}
            job=client.submit(PROGRAM,ws,payload,scope_key='reading:'+token(payload),run_timeout=240*len(batch)+120,
                 wait_timeout=14400,requirement=resources,config_fingerprint=token([BUILD,payload]))
            job_id=job['job_id']
        except Exception as exc:
            for spec,row in batch:
                err='预览已登记，资源管理器待接续'
                update(ws,spec['key'],spec['generation'],dict(state='pending',problem=err),('submitting',))
                row.update(state='pending',problem=err)
            continue
        for spec,row in batch:
            update(ws,spec['key'],spec['generation'],dict(state='queued',manager_job=job_id),('submitting',))
            row.update(state='queued',job_id=job_id)
    return dict(count=len(results),states=dict(Counter(r['state']for r in results)),entries=results)

def _run(ws,item,spec):
    from .rendering import pdf_info,render_word
    need(item.version==spec['version'] and key_for(ws,item)==spec['key'],"资料或渲染配置已变化")
    item.verify(ws)
    g=spec['generation']
    stats={'generation':g,'warnings':[]}
    if item.fmt in ('doc','docx'):
        folder(ws,spec['key'])
        output=file_at(ws,spec['key'],g)
        need(not output.exists(),"预览输出重名")
        result=render_word(item.source,output,budget=6 if spec.get('large_document') else 2)
        stats.update(result)
        stats.update(sha256=file_sha(output),bytes=output.stat().st_size)
    elif item.fmt=='pdf':
        stats.update(pdf_info(item.source))
        stats.update(engine='original-pdf',sha256=item.sha,bytes=item.source.stat().st_size)
    elif item.kind=='slides':
        exp=item.meta['exports']['html']
        stats.update(engine='keye',pages=len(item.meta['pages']),sha256=exp['sha256'])
    elif item.kind=='videos':
        stats.update(engine='video',sha256=item.sha,duration=item.meta['duration'])
    else:raise Problem("未支持的预览格式")
    need(file_sha(item.source)==item.sha,"渲染期间原件已改变")
    return stats

def process(ws,specs,job_id):
    ws=root(ws)
    need(0<len(specs)<=12,"预览批次超出限制")
    cache=None;out=[]
    for spec in specs:
        key,gen=spec['key'],spec['generation']
        need(valid_sha(key) and re.fullmatch('[0-9a-f]{32}',gen),"登记标识错误")
        if not update(ws,key,gen,dict(state='running',manager_job=job_id),('queued','submitting')):
            continue
        try:
            if spec.get('draft_id'):
                item=draft(ws,spec['draft_id'])
            else:
                if cache is None:cache=Catalog(ws)
                item=cache.find(spec['version'])
            stats=_run(ws,item,spec)
            with metadata(ws,True) as db:
                hidden=get_one(db,'SELECT hidden FROM presentations WHERE material=?',item.material)
                need(not(hidden and hidden[0])and not get_one(db,'SELECT 1 FROM current_editions WHERE old_material=?',item.material),
                    "资料已从阅读目录移除")
                need(db.execute("UPDATE plans SET result=?,problem=NULL,state='ready',updated=? WHERE key=? AND generation=? AND state='running'",
                    (dump(stats),epoch(),key,gen)).rowcount==1,"工作已被更新")
            out.append({'key':key,'state':'ready'})
        except Exception as exc:
            from .rendering import RenderError
            msg=exc.code if isinstance(exc,RenderError)else problem(exc)
            if getattr(exc,'metrics',None):
                with metadata(ws,True)as db:
                    db.execute('INSERT INTO changes(material,action,details,stamp) VALUES(?,?,?,?)',
                        (key,'render_diagnostic',dump(dict(generation=gen,job=job_id,**exc.metrics)),epoch()))
            update(ws,key,gen,dict(problem=msg,state='failed'),('running',))
            out.append({'key':key,'state':'failed','problem':msg})
    return out

def ready_file(ws,item):
    key=key_for(ws,item)
    with metadata(ws)as db:
        r=get_one(db,'SELECT state,result,generation,problem FROM plans WHERE key=?',key)
    item.verify(ws)
    if item.kind=='slides':
        meta=item.meta['exports']['html']
        return inside(item.parent,meta['file']),{'pages':len(item.meta['pages']),'engine':'keye','sha256':meta['sha256']}
    if item.kind=='videos':
        return item.source,{'duration':item.meta['duration'],'engine':'video','sha256':item.sha}
    if item.fmt=='pdf':
        if r and r['state']=='ready':return item.source,json.loads(r['result'])
        from .rendering import pdf_info
        return item.source,dict(pdf_info(item.source),engine='original-pdf',sha256=item.sha)
    need(r and r['result'],"请先生成预览或检查任务状态")
    obj=json.loads(r['result'])
    if r['state']!='ready':obj['previous']=True
    f=file_at(ws,key,obj['generation'])
    need(file_sha(f)==obj['sha256'],"预览已改变，请重做")
    return f,obj

def register_video(ws,receipt):
    lesson=local(ws,receipt['lesson'])
    base=inside(ws,'KNOWLEDGE_BASE',FOLDERS['videos'])
    need(lesson.parent.parent==base and lesson.name=='lesson.md',"视频回执路径无效")
    ident=lesson.parent.name.rpartition('--')[2]
    need(re.fullmatch('[0-9a-f]{24}',ident),"视频回执标识无效")
    doc=data(inside(ws,'tmp/instructional-video-import',ident,'source.json'))
    with metadata(ws,True)as db:
        db.execute('INSERT OR IGNORE INTO recordings VALUES(?,?)',(lesson.relative_to(ws).as_posix(),dump(doc)))

def select_published(c,kind,receipt):
    attr={'textbooks':'output','curriculum':'target','slides':'directory','notes':'folder','lesson_plans':'published','videos':'lesson'}
    if kind=='papers':
        sources=set(receipt['documents'])
        chosen=[v for v in c.versions if v.kind==kind and v.sha in sources]
        need({v.sha for v in chosen}==sources,"部分原卷待核对")
        return chosen
    path=local(c.ws,receipt[attr[kind]])
    if kind=='videos':path=path.parent
    return [v for v in c.versions if v.kind==kind and v.parent==path]

def book_source(service,key,receipt):
    # Old, already prepared packages may not have gone through start(material_type='textbook').
    # Never change their frozen formatter or gate fingerprints.
    import shutil
    from .catalog import resolve_textbook
    ws=root(service.workspace)
    need(valid_sha(key) and receipt.get('status')=='PUBLISHED','请使用正式教材发布回执')
    record=data(inside(ws,'tmp/textbook-import-v1',key,'state.json'),192*1024**2)
    h=record['source_sha']
    need(record.get('approved') and record['published']==receipt['output'] and valid_sha(h),'教材审批或范围不匹配')
    doc=local(ws,receipt['output'])
    need(doc.parent==inside(ws,'KNOWLEDGE_BASE/TEXTBOOKS'),'教材路径不匹配')
    folder=ensure(ws,'Original_Backup/TEXTBOOKS')
    if any(folder.glob('*__'+h[:12]+'.pdf')):
        need(file_sha(resolve_textbook(ws,h))==h,'教材备份冲突')
        return
    source=permitted(service.allowed,record['source'])
    need(source.suffix.lower()=='.pdf' and file_sha(source)==h,'教材版本已改变')
    name=re.sub('__'+h[:12]+'$','',source.stem)[:96].strip(' .')
    target=inside(folder,(name or '教材')+'__'+h[:12]+'.pdf')
    stage=inside(folder,'.'+uuid.uuid4().hex+'.copying')
    try:
        with source.open('rb')as start,stage.open('xb')as dest:shutil.copyfileobj(start,dest)
        need(file_sha(stage)==h and file_sha(source)==h,'原件版本不同')
        try:os.link(stage,target)
        except FileExistsError:pass
    finally:stage.unlink(missing_ok=True)
    need(file_sha(resolve_textbook(ws,h))==h,'教材备份校验失败')

def event_submit(ws,event,kind,pointer,*,client=None,input_roots=(),selected=None):
    """Replay a committed publication, never a conversion or content import."""
    need(token([kind,pointer])==event and kind in FOLDERS,"登记摘要不匹配")
    catalog=selected or Catalog(ws,selected={kind})
    picked=select_published(catalog,kind,pointer)
    need(bool(picked) and sorted(v.version for v in picked)==pointer.get('versions'),
         '来源已改变或被撤回，请重新核对可见版本')
    result=enqueue(ws,picked,client=client,input_roots=input_roots)
    state='pending' if any(k in result['states']for k in ('pending','failed')) else 'registered'
    with metadata(ws,True)as db:
        # A duplicate caller may have completed the submission in the meantime.
        db.execute("UPDATE receipt_events SET state=?,updated=? WHERE event_id=? AND state='pending'",
            (state,epoch(),event))
    return dict(state=state,event=event,**result)

def resume(ws,event,*,client=None,input_roots=()):
    need(valid_sha(event),"需要有效的预览登记编号")
    with metadata(ws)as db:
        row=get_one(db,'SELECT scope,payload,state FROM receipt_events WHERE event_id=?',event)
    need(row is not None,'未找到此登记')
    if row['state']=='registered':
        return dict(state='registered',event=event,reused=True)
    return event_submit(ws,event,row['scope'],json.loads(row['payload']),client=client,input_roots=input_roots)

def handoff(workspace,route,receipt,*,client=None,service=None,import_id=None):
    """Post-commit only. Do not mutate, rehash, or resubmit the original receipt."""
    try:
        ws=root(workspace);kind=ROUTES[route]
        if receipt.get('disposition')=='no_knowledge':
            return {'state':'no_change','retired':bool(receipt.get('supersedes'))}
        if kind=='textbooks' and service is not None:book_source(service,import_id,receipt)
        if kind=='videos':register_video(ws,receipt)
        pointer={k:receipt[k]for k in ('import_id','documents','output','folder','directory','published','lesson','target','preview_sha256')if k in receipt}
        selected=Catalog(ws,selected={kind})
        picked=select_published(selected,kind,receipt)
        need(bool(picked),'未找到获准的来源')
        pointer['versions']=sorted(v.version for v in picked)
        event=token([kind,pointer])
        with metadata(ws,True)as db:
            db.execute("INSERT OR IGNORE INTO receipt_events VALUES(?,?,?,'pending',?)",(event,kind,dump(pointer),epoch()))
        return event_submit(ws,event,kind,pointer,client=client,
            input_roots=getattr(service,'allowed',()),selected=selected)
    except Exception as exc:
        return {'state':'needs_reconcile','problem':problem(exc)}
