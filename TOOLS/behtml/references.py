"""Small, local citations. A citation identifies content but never grants access."""
from __future__ import annotations
import json
import math
import re
from pathlib import Path
from . import jobs,questions
from .catalog import Catalog,FOLDERS
from .foundation import epoch,inside,metadata,get_one,need,token,valid_sha,dump

def layout_id(ws,item,info):
    return token([item.version,jobs.key_for(ws,item),info['sha256'],info.get('pages'),info.get('duration')])

def question_ref(catalog,qid):
    obj=questions.card(catalog,qid,'teacher')
    key=token([obj['question_id'],obj['parts'],obj['sources']])
    return 'EKB1:q:'+obj['question_id']+':'+key

def doc_ref(ws,item,info,*,page=None,seconds=None):
    need(item.kind!='temporary' and not info.get('previous'),'临时或已过期的预览不生成引用')
    core='EKB1:'+item.version+':'+layout_id(ws,item,info)
    if page is not None:
        need(type(page)is int and item.kind not in ('slides','videos') and
             info.get('engine')!='native-pdf' and 1<=page<=info.get('pages',0),'页码无效')
        return core+':p:'+str(page)
    if seconds is not None:
        need(item.kind=='videos' and type(seconds)in(int,float)and math.isfinite(seconds)
             and 0<=seconds<=info['duration'],'视频时间无效')
        return core+':t:'+str(int(seconds))
    return core

def resolve(catalog,reference):
    """Recheck the current teacher scope, material, version and rendered layout."""
    need(isinstance(reference,str)and 1<=len(reference)<=180,'引用不正确')
    q=re.fullmatch(r'EKB1:q:([0-9]{11}):[a-f0-9]{64}',reference)
    if q:
        need(reference==question_ref(catalog,q[1]),'题目或相关来源发生变化，请重新选择')
        return dict(question_id=q[1])
    m=re.fullmatch(r'EKB1:(v_[a-f0-9]{32}):([0-9a-f]{64})(?::([pt]):([0-9]{1,10}))?',reference)
    need(m,'引用格式无效，请从本机阅读窗口复制')
    item=catalog.find(m[1]);ws=catalog.ws
    _,info=jobs.ready_file(ws,item)
    args={}
    if m[3]:args['page' if m[3]=='p' else 'seconds']=int(m[4])
    need(reference==doc_ref(ws,item,info,**args),'版式或文件版本已变更，请重新打开资料')
    return dict(version_id=item.version,**args)

def related(ws,result,view):
    """Opt-in bridge from the existing index. No HTML or loopback URL in model context."""
    cat,_,unit=result['unit_id'].partition(':')
    if cat=='questions':
        c=Catalog(ws,selected={'papers'})
        q=questions.card(c,unit,view)
        return dict(question_id=q['question_id'],view=view)
    need(view=='teacher'and cat in FOLDERS,'资料原件限教师使用')
    c=Catalog(ws,selected={cat})
    meta=result.get('metadata') or {}
    source=meta.get('source_hashes') or [meta.get('source_sha')]
    hashes={x for x in source if valid_sha(x)}
    files=meta.get('files')or [meta.get('file')]
    base=inside(ws,'KNOWLEDGE_BASE',FOLDERS[cat])
    members=[inside(base,k) for k in files if isinstance(k,str)and k]
    rows=[]
    for item in c.versions:
        if hashes and item.sha not in hashes:continue
        if not members or not any(f.is_relative_to(item.parent)for f in members):continue
        item.verify(ws)
        rows.append(dict(material_id=item.material,version_id=item.version,format=item.fmt))
    return dict(scope=cat,items=rows,matched=bool(rows))

def binding(ws,question,item,origins):
    """Bind a manual page to the exact question, publication and rendered page series."""
    need(item.fmt in jobs.FORMATS and origins,'本来源无可校正页码')
    _,info=jobs.ready_file(ws,item)
    need(not info.get('previous')and info.get('engine')!='native-pdf','请先核对最新固定版式')
    bound=token([layout_id(ws,item,info),question['question_id'],question['parts']['stem'],origins])
    qid=question['question_id']
    with metadata(ws)as db:
        row=None
        if get_one(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_corrections'"):
            row=get_one(db,'SELECT * FROM page_corrections WHERE qid=? AND version=?',qid,item.version)
    details=dict(binding=bound,revision=0 if not row else row['revision'],pages=info['pages'])
    if row and row['binding']==bound and row['first_page']is not None:
        details.update(first=row['first_page'],last=row['last_page'])
    return details,info

def save(ws,question,item,origins,request):
    need(request.get('confirmed')is True,'请核对原卷后明确确认页码')
    current,info=binding(ws,question,item,origins)
    need(request.get('binding')==current['binding'] and request.get('revision')==current['revision'],
         '依据或校正记录已更新，请重新定位')
    first=last=None
    if request['action']=='set_page':
        first=request.get('first');last=request.get('last',first)
        need(type(first)is int and type(last)is int and 1<=first<=last<=info['pages'],'页码范围无效')
    else:
        need(request['action']=='reset_page'and 'first'in current,'没有可撤销的页码校正')
    qid=question['question_id'];rev=current['revision']+1;stamp=epoch()
    with metadata(ws,True)as db:
        old=get_one(db,'SELECT revision FROM page_corrections WHERE qid=? AND version=?',qid,item.version)
        need((old[0]if old else 0)==rev-1,'页码已更新，请刷新题卡')
        pref=get_one(db,'SELECT hidden,revision FROM presentations WHERE material=?',item.material)
        need((not pref or not pref['hidden']and pref['revision']==item.revision) and
             not get_one(db,'SELECT 1 FROM current_editions WHERE old_material=?',item.material),'资料状态已变化')
        if 'generation'in info:
            row=get_one(db,"SELECT generation FROM plans WHERE state='ready' AND key=?",jobs.key_for(ws,item))
            need(row and row[0]==info['generation'],'版式已更新')
        value=(qid,item.version,current['binding'],first,last,rev,stamp)
        db.execute('INSERT OR REPLACE INTO page_corrections VALUES(?,?,?,?,?,?,?)',value)
        db.execute('INSERT INTO changes(material,action,details,stamp) VALUES(?,?,?,?)',
                   (item.material,request['action'],dump(value),stamp))
    return dict(revision=rev,first=first,last=last,binding=current['binding'],version_id=item.version,question_id=qid)
