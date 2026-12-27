"""Recovery contracts for an offline or interrupted preview submission."""
import json,sys,time
from pathlib import Path
import pytest
from test_reading import fixture,first,serv,TestJob,put,api,jobs,metadata,Problem

class Offline:
    def submit(self,*args,**kwargs):raise ConnectionError()

def test_resume_publication_once(tmp_path,monkeypatch):
    _,m=fixture(tmp_path,'已发布',b'content')
    s=serv(tmp_path);j=TestJob()
    p=jobs.handoff(tmp_path,'curriculum-research-import',dict(target=str(m.parent)),client=Offline())
    assert p['state']=='pending'
    def read():return api.dispatch(s,'behtml_status',dict(action='pending'))
    item,=read()['pending_events']
    assert item['event']==p['event'] and 'payload' not in item
    args=dict(action='resume',event=item['event'])
    with pytest.raises(Problem):api.dispatch(s,'behtml_convert',args)
    roots=[]
    def client(ws,*,input_roots):roots.append(input_roots);return j
    monkeypatch.setattr(jobs,'admin',client)
    args['confirmed']=True
    res=api.dispatch(s,'behtml_convert',args)
    assert res['state']=='registered' and roots==[[tmp_path]]
    assert res['states']==dict(queued=1)
    assert api.dispatch(s,'behtml_convert',args)['reused']
    assert not read()['pending_events'] and len(j.submissions)==1
    assert 'materials' in api.dispatch(s,'knowledge_catalog',dict(action='summary'))

def test_corrupt_and_withdrawn_event_never_rebind(tmp_path):
    _,m=fixture(tmp_path,'教材',b'abc')
    result=jobs.handoff(tmp_path,'curriculum-research-import',{'target':str(m.parent)},client=Offline())
    event=result['event'];item=first(tmp_path);j=TestJob()
    api.dispatch(serv(tmp_path),'knowledge_catalog',dict(action='withdraw',material_id=item.material,confirmed=True,revision=item.revision))
    with pytest.raises(Problem):jobs.resume(tmp_path,event,client=j)
    with metadata(tmp_path,True)as db:
        db.execute("UPDATE receipt_events SET payload='{}'")
    with pytest.raises(Problem):jobs.resume(tmp_path,event,client=j)
    assert not j.submissions

def test_temporary_expiry_only_owns_exact_files(tmp_path,monkeypatch):
    src=tmp_path/'文档.pdf';src.write_bytes(b'original')
    a,b,c=[jobs.temporary(tmp_path,[tmp_path],src)for _ in range(3)]
    user=b.source.parent/'个人资料';user.write_bytes(b'safe')
    a.source.write_bytes(b'revised')
    cli=TestJob()
    jobs.enqueue(tmp_path,[c],client=cli)
    now=int(time.time());monkeypatch.setattr(jobs,'epoch',lambda:now+1810)
    assert jobs.expire_drafts(tmp_path)==1
    assert a.source.read_bytes()==b'revised' and c.source.is_file() and not b.source.exists()
    assert user.read_bytes()==b'safe' and src.read_bytes()==b'original'
    assert jobs.expire_drafts(tmp_path)==0

def test_expired_word_preview_cleanup_is_scoped(tmp_path,monkeypatch):
    src=tmp_path/'稿.docx';src.write_bytes(b'doc')
    a=jobs.temporary(tmp_path,[tmp_path],src)
    cli=TestJob()
    jobs.enqueue(tmp_path,[a],client=cli)
    def fake(ws,item,spec):
        jobs.folder(ws,spec['key'])
        f=jobs.file_at(ws,spec['key'],spec['generation'])
        f.write_bytes(b'preview')
        return dict(engine='sample',pages=1,bytes=7,sha256=jobs.file_sha(f),source_sha256=item.sha,generation=spec['generation'])
    monkeypatch.setattr(jobs,'_run',fake)
    assert jobs.process(tmp_path,cli.submissions[0]['entries'],'fixed')[0]['state']=='ready'
    path,stats=jobs.ready_file(tmp_path,a)
    now=int(time.time());monkeypatch.setattr(jobs,'epoch',lambda:now+1810)
    assert jobs.expire_drafts(tmp_path)==1
    assert not path.exists() and not a.source.exists() and src.read_bytes()==b'doc'
    assert jobs.status(tmp_path,a)['state']=='absent'

def test_large_retry_must_target_a_registered_word(tmp_path):
    src=tmp_path/'讲义.docx';src.write_bytes(b'doc')
    s=serv(tmp_path)
    with pytest.raises(Problem):api.dispatch(s,'behtml_convert',dict(action='retry',source=str(src),confirmed=True,large_document=True))
    assert not (tmp_path/'tmp').exists()
    item=jobs.temporary(tmp_path,[tmp_path],src)
    with pytest.raises(Problem):api.dispatch(s,'behtml_convert',dict(action='retry',draft_id=item.route_key,confirmed=True,large_document=True))


def test_inline_images_accept_importer_titles_without_exposing_attributes():
    from behtml.questions import IMAGE,render_text
    h='c'*64
    for value in ('![alt](asset:'+h+' "private note")',
                  r'![escaped \] label](<asset:'+h+'> \u0027private note\u0027)'.replace(r'\u0027',"'"),
                  '![x](<asset:'+h+'>)', '![](asset:'+h+')'):
        assert IMAGE.findall(value)==[h]
        html=render_text(value,{h:'data:image/png;base64,AA=='})
        assert html.count('<img ')==1 and 'private' not in html and 'asset:' not in html
    for invalid in ('![alt](asset:'+h+'>)', '![](<asset:'+h+')',
                    '![](http://example.invalid/asset:'+h+')', '![](asset:'+h+' unquoted)'):
        assert not IMAGE.search(invalid)
        assert '<img'not in render_text(invalid,{})

def test_missing_pinned_office_does_not_disable_pdf(tmp_path,monkeypatch):
    monkeypatch.setattr(jobs,'HOST',tmp_path)
    monkeypatch.delenv('EKB_BEHTML_SOFFICE',raising=False)
    put(tmp_path/'.local/behtml.json',dict(soffice=str(tmp_path/'absent/soffice.exe'),sha256='a'*64))
    jobs.probe.cache_clear()
    try:
        health=jobs.probe()
        assert not health['word_available'] and health['pdf_available'] and health['word_problem']
        source=tmp_path/'图册.pdf';source.write_bytes(b'test')
        item=jobs.temporary(tmp_path,[tmp_path],source)
        assert jobs.status(tmp_path,item)['state']=='absent'
    finally:jobs.probe.cache_clear()

def test_ready_projection_and_worker_failure_reported_separately(tmp_path,monkeypatch):
    fixture(tmp_path,'讲义',b'plain')
    item=first(tmp_path);cli=TestJob()
    monkeypatch.setattr(jobs,'probe',lambda:{'version':'1','dependencies':{}})
    jobs.enqueue(tmp_path,[item],client=cli)
    monkeypatch.setattr(jobs,'_run',lambda *a:dict(engine='test',pages=1))
    jobs.process(tmp_path,cli.submissions[0]['entries'],'old-test')
    monkeypatch.setattr(cli,'status',lambda *args,**kw:dict(state='FAILED'))
    state=jobs.status(tmp_path,item,cli)
    assert state['worker_state']=='FAILED' and state['worker_warning'] and state['state']=='ready'
