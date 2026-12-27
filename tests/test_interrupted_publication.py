"""Exercise durable preview state using disposable files, with no model or network."""
import json
import sqlite3
from types import SimpleNamespace
import pytest
from test_reading import api,catalog,fixture,first,serv,put,TestJob,jobs,metadata,Problem

def test_cancelled_child_keeps_ready_peer_and_only_retries_failed_generation(tmp_path,monkeypatch):
    fixture(tmp_path,'甲',b'a')
    fixture(tmp_path,'乙',b'b')
    first_,second=catalog.Catalog(tmp_path).versions
    cli=TestJob()
    monkeypatch.setattr(jobs,'observer',lambda:cli)
    jobs.enqueue(tmp_path,[first_,second],client=cli)
    specs=cli.submissions[0]['entries']
    monkeypatch.setattr(jobs,'_run',lambda *args:dict(engine='test',pages=1))
    assert jobs.process(tmp_path,[specs[0]],'id')[0]['state']=='ready'
    monkeypatch.setattr(cli,'status',lambda *args,**kw:dict(state='CANCELLED'))
    assert jobs.status(tmp_path,second,cli)['problem']=='interrupted_cancelled'
    replay=jobs.enqueue(tmp_path,[first_,second],client=cli)
    assert replay['entries'][0]['reused'] and replay['entries'][1]['attempt']==2
    assert len(cli.submissions)==2 and len(cli.submissions[-1]['entries'])==1
    assert not jobs.process(tmp_path,specs,'cancelled')
    assert jobs.process(tmp_path,cli.submissions[-1]['entries'],'new')[0]['state']=='ready'
    assert all(jobs.status(tmp_path,t,cli,refresh=False)['state']=='ready' for t in (first_,second))

def test_disk_failure_never_erases_or_mislabels_previous_word_preview(tmp_path,monkeypatch):
    f,d=fixture(tmp_path,'原稿',b'word')
    new=f.with_suffix('.docx')
    f.rename(new)
    put(d,{**json.loads(d.read_text(encoding='utf-8')),'source':new.name})
    it=first(tmp_path);cli=TestJob()
    def ok(ws,item,spec):
        jobs.folder(ws,spec['key'])
        out=jobs.file_at(ws,spec['key'],spec['generation'])
        out.write_bytes(b'published')
        return dict(bytes=out.stat().st_size,generation=spec['generation'],sha256=jobs.file_sha(out),engine='test',pages=2)
    monkeypatch.setattr(jobs,'_run',ok)
    jobs.enqueue(tmp_path,[it],client=cli)
    jobs.process(tmp_path,cli.submissions[-1]['entries'],'1')
    original,stats=jobs.ready_file(tmp_path,it)
    def bad(*args):raise OSError(28,'simulated disk full')
    monkeypatch.setattr(jobs,'_run',bad)
    jobs.enqueue(tmp_path,[it],client=cli,force=True)
    assert jobs.process(tmp_path,cli.submissions[-1]['entries'],'2')[0]['state']=='failed'
    current,metadata_=jobs.ready_file(tmp_path,it)
    assert current==original and current.read_bytes()==b'published'
    assert metadata_['previous'] and new.read_bytes()==b'word'
    was=len(cli.submissions)
    monkeypatch.setattr(jobs,'_run',ok)
    jobs.enqueue(tmp_path,[it],client=cli)
    jobs.process(tmp_path,cli.submissions[-1]['entries'],'3')
    updated,record=jobs.ready_file(tmp_path,it)
    assert not record.get('previous')and updated!=original and was+1==len(cli.submissions)

def test_committed_publication_without_event_can_be_reconciled(tmp_path,monkeypatch):
    src,manifest=fixture(tmp_path,'独立资料',b'pdf')
    c=first(tmp_path);s=serv(tmp_path)
    before=manifest.read_bytes();cli=TestJob()
    assert jobs.status(tmp_path,c)['state']=='absent'
    monkeypatch.setattr(jobs,'admin',lambda *a,**k:cli)
    monkeypatch.setattr(jobs,'observer',lambda:cli)
    args=dict(action='sync',category=c.kind,confirmed=True)
    first_submission=api.dispatch(s,'behtml_convert',args)
    assert first_submission['count']==1 and len(cli.submissions)==1
    assert api.dispatch(s,'behtml_convert',args)['entries'][0]['reused']
    assert len(cli.submissions)==1 and manifest.read_bytes()==before and src.read_bytes()==b'pdf'
    assert not (tmp_path/'KNOWLEDGE_BASE/knowledge-search').exists()

def test_existing_or_conflicting_book_backup_is_never_replaced(tmp_path):
    key='f'*64;src=tmp_path/'a.pdf';src.write_bytes(b'selected')
    sha=jobs.file_sha(src)
    receipt=dict(status='PUBLISHED',output='KNOWLEDGE_BASE/TEXTBOOKS/book')
    (tmp_path/receipt['output']).mkdir(parents=True)
    put(tmp_path/'tmp/textbook-import-v1'/key/'state.json',
        dict(source_sha=sha,published=receipt['output'],source=str(src),approved=True))
    s=serv(tmp_path)
    jobs.book_source(s,key,receipt)
    stored,=(tmp_path/'Original_Backup/TEXTBOOKS').glob('*.pdf')
    assert stored.read_bytes()==src.read_bytes()and stored.stat().st_nlink==1
    jobs.book_source(s,key,receipt)
    stored.write_bytes(b'conflict')
    with pytest.raises(Problem):jobs.book_source(s,key,receipt)
    assert stored.read_bytes()==b'conflict' and src.read_bytes()==b'selected'
