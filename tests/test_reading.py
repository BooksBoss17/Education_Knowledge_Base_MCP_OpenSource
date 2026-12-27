"""Isolated integration contracts, no production data or network calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import base64,hashlib,json,os,runpy,shutil,sqlite3,sys,tempfile
from types import SimpleNamespace
import pytest
HERE=Path(__file__).resolve().parents[1]/'TOOLS'
sys.path.insert(0,str(HERE))
from behtml import api,catalog,questions,taxonomy,jobs
from behtml.foundation import Problem,metadata,metapath,token,inside,file_sha,root
from behtml.reader import Reader

def put(p,v):
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_text(json.dumps(v,ensure_ascii=False),'utf-8')
def raw(p,b):
    p.parent.mkdir(exist_ok=True,parents=True);p.write_bytes(b)
def fixture(base,title,body,kind='curriculum'):
    digest=hashlib.sha256(body).hexdigest()
    category=catalog.FOLDERS[kind]
    source=base/'Original_Backup'/category/digest/(title+'.pdf')
    # Separate folder names simulate two imports from different roots.
    folder=base/'KNOWLEDGE_BASE'/category/(title+'__'+digest[:12])
    raw(source,body)
    p=folder/'manifest.json'
    md=folder/('全文.md' if kind=='papers'else'模块.md')
    raw(md,b'<!-- page:1 -->\nTest\n')
    m=dict(source=source.name,source_sha256=digest,modules=[dict(file=md.name,first_page=1,last_page=1)],
        pages=1,files={md.name:file_sha(md)},schema='curriculum-research-import-v1',review={'pages':1})
    if kind=='papers':m=dict(source=source.name,sha256=digest,files={md.name:file_sha(md)})
    put(p,m)
    return source,p
def serv(tmp_path):
    return SimpleNamespace(workspace=tmp_path,allowed=[tmp_path],vision=SimpleNamespace(require=lambda:None))
def first(base):
    return next(iter(catalog.Catalog(base).current.values()))

def test_legacy_requires_exact_approved_receipt(tmp_path):
    f,m=fixture(tmp_path,'归档试卷',b'my-pdf','papers')
    assert not catalog.Catalog(tmp_path).current
    assert not metapath(tmp_path).exists()
    assert not (tmp_path/'PREVIEW').exists()
    known={('papers',file_sha(f)):file_sha(m)}
    assert len(catalog.Catalog(tmp_path,legacy=known).current)==1
    old=m.read_bytes();m.write_bytes(old+b' ')
    assert not catalog.Catalog(tmp_path,legacy=known).current
    m.write_bytes(old);f.write_bytes(b'fake')
    assert not catalog.Catalog(tmp_path,legacy=known,verify=True).current

def test_catalog_same_title_independent_versions_and_history(tmp_path):
    a,m=fixture(tmp_path,'一',b'aa')
    b,n=fixture(tmp_path,'一',b'bb')
    c=catalog.Catalog(tmp_path)
    assert c.summary()['materials']==2
    assert len(c.list('curriculum',query='一',limit=1)['rows'])==1
    assert c.list('curriculum',query='一',limit=1)['next_offset']==1
    v1,v2=list(c.current)
    with pytest.raises(ValueError):catalog.manage(c,'rename',v1,0,False,'no')
    catalog.manage(c,'rename',v1,0,True,'新名')
    with pytest.raises(ValueError):catalog.manage(c,'move',v1,0,True,'第一册')
    c=catalog.Catalog(tmp_path)
    assert c.list(query='新名')['total']==1
    catalog.manage(c,'move',v1,1,True,'物理/力和运动')
    c=catalog.Catalog(tmp_path)
    assert c.list(folder='物理/力和运动')['total']==1
    catalog.manage(c,'replace',v1,2,True,v2)
    c=catalog.Catalog(tmp_path)
    assert c.list()['total']==1 and c.list(history=True)['total']==2
    with pytest.raises(Problem):catalog.manage(c,'replace',v2,0,True,v1)
    catalog.manage(c,'undo_replace',v1,3,True)
    assert len(catalog.Catalog(tmp_path).current)==2
    assert a.read_bytes()==b'aa'and b.read_bytes()==b'bb'

def test_not_registered_by_presence_or_bad_extension(tmp_path):
    f,m=fixture(tmp_path,'甲',b'123')
    m.unlink()
    assert not catalog.Catalog(tmp_path).current
    put(m,{'source_sha256':'8'*64,'source':'临时稿','modules':[{}]})
    c=catalog.Catalog(tmp_path)
    assert not c.current and len(c.excluded)==1
    for value in ('../a','C:/dir','sub/.','file.txt:stream','//test','NUL.dat','sub/.../rest','sub/f.','sub/b '):
        with pytest.raises(Problem):inside(tmp_path,value)

def test_original_link_rejected_pinned_diagram_read_only(tmp_path):
    f,m=fixture(tmp_path,'已发布',b'version')
    twin=tmp_path/'not-allowed';os.link(f,twin)
    assert not catalog.Catalog(tmp_path).current
    diagram=tmp_path/'DIAGRAMS'/('a'*64+'.png');diagram.parent.mkdir()
    os.link(f,diagram)
    assert not catalog.published_asset(tmp_path,'DIAGRAMS/'+diagram.name,'a'*64)
    good=diagram.with_name(hashlib.sha256(b'version').hexdigest()+'.png');os.link(f,good)
    assert catalog.published_asset(tmp_path,'DIAGRAMS/'+good.name,good.stem)
    assert f.read_bytes()==b'version'

def test_no_raw_backup_bypass_and_expired_draft(tmp_path):
    f,m=fixture(tmp_path,'预览',b'x')
    with pytest.raises(Problem):jobs.temporary(tmp_path,[tmp_path],str(f))
    p=tmp_path/'临时.docx';p.write_bytes(b'sample')
    d=jobs.temporary(tmp_path,[tmp_path],str(p))
    assert jobs.draft(tmp_path,d.route_key).sha==file_sha(p)
    put(d.proof,{**d.meta,'expires':1})
    with pytest.raises(Problem):jobs.draft(tmp_path,d.route_key)
    with pytest.raises(Problem):jobs.temporary(tmp_path,[tmp_path],'../outside.docx')
    assert not catalog.Catalog(tmp_path).by_version.get(d.version)

class TestJob:
    __test__=False
    def __init__(self):self.submissions=[]
    def submit(self,program,ws,payload,**k):
        assert program=='behtml-render'
        self.submissions.append(payload)
        return dict(job_id='c'*32)
    def status(self,*a,**kw):return dict(state='RUNNING')

def test_failed_submission_and_recovery(tmp_path,monkeypatch):
    f,m=fixture(tmp_path,'演示',b'raw')
    c=catalog.Catalog(tmp_path);it=first(tmp_path)
    monkeypatch.setattr(jobs,'probe',lambda:{'version':'1','dependencies':{}})
    class Offline:
        def submit(self,*a,**kw):raise OSError()
    failed=jobs.handoff(tmp_path,'curriculum-research-import',{'target':str(m.parent)},client=Offline())
    assert failed['state']=='pending'
    fake=TestJob()
    got=jobs.enqueue(tmp_path,[it],client=fake)
    assert got['entries'][0]['attempt']==2
    monkeypatch.setattr(jobs,'_run',lambda *a:dict(engine='test',pages=7))
    assert jobs.process(tmp_path,fake.submissions[0]['entries'],'test')[0]['state']=='ready'
    assert jobs.enqueue(tmp_path,[it],client=fake)['entries'][0]['reused']
    assert len(fake.submissions)==1 and jobs.status(tmp_path,it)['pages']==7
    assert not (tmp_path/'KNOWLEDGE_BASE/knowledge-search').exists()

def test_registration_race_and_source_change(tmp_path,monkeypatch):
    f,m=fixture(tmp_path,'演示',b'a')
    item=first(tmp_path)
    monkeypatch.setattr(jobs,'probe',lambda:{'version':'1','dependencies':{}})
    fake=TestJob()
    monkeypatch.setattr(jobs,'reconcile',lambda ws,row,*args:row)
    with ThreadPoolExecutor(6)as pool:
        list(pool.map(lambda _:jobs.enqueue(tmp_path,[item],client=fake),range(9)))
    assert len(fake.submissions)==1
    f.write_bytes(b'changed')
    assert jobs.process(tmp_path,fake.submissions[0]['entries'],'test')[0]['state']=='failed'
    assert jobs.status(tmp_path,item)['state']=='failed'

def test_taxonomy_manual_sources_and_history(tmp_path):
    p=tmp_path/'词表.md';p.write_text('# 化学\n## 溶液\n### 浓度\n- 质量分数','utf8')
    def act(action,**kw):return taxonomy.handle(tmp_path,action,profile='示范',**kw)
    draft=act('draft',path='词表.md',subject='化学',types=['实验描述题'],sources=['教师手稿'])
    v1=draft['edition']
    assert act('list')['active']=='builtin'
    with pytest.raises(Problem):act('activate',edition=v1,expected='builtin',confirmed=False)
    act('activate',edition=v1,expected='builtin',confirmed=True)
    a=act('show')
    assert '实验描述题' in a['types']
    v2=act('draft',subject='化学',markdown='# 化学\n## 溶液\n### 浓度\n- 溶质的质量分数',aliases={'溶质的质量分数':a['labels']['质量分数']})['edition']
    assert list(act('show',edition=v2)['stable_ids'].values())==list(a['stable_ids'].values())
    with pytest.raises(Problem):act('activate',edition=v2,expected='builtin',confirmed=True)
    act('activate',edition=v2,expected=v1,confirmed=True)
    assert act('show',edition=v1)['labels']==a['labels']
    assert taxonomy.handle(tmp_path,'list',profile='另校')['active']=='builtin'
    with pytest.raises(Problem):act('draft',subject='化学',markdown='# 标题\n- 异常')
    with pytest.raises(Problem):act('draft',subject='化学',path='../file.txt')

def test_single_and_multi_source_metadata(tmp_path):
    sys.path.insert(0,str(HERE/'education_mcp'))
    import knowledge_retrieval as kr
    f=tmp_path/'KNOWLEDGE_BASE'/catalog.FOLDERS['notes']/'item/manifest.json'
    meta=dict(file='item/chapter.md')
    put(f,{'sources':[{'sha256':'b'*64}]})
    assert kr._source_metadata(tmp_path,'notes',dict(meta))['source_sha']=='b'*64
    put(f,{'sources':[{'sha256':'b'*64},{'sha256':'a'*64}]})
    hit=kr._source_metadata(tmp_path,'notes',dict(meta))
    assert hit['source_sha'] is None and len(hit['source_hashes'])==2

def test_no_markup_execution():
    s=questions.render_text('<script>alert(1)</script>\n[x](https://example.invalid)\n![图](asset:'+'1'*64+')',{})
    assert '<script>' not in s and '<a ' not in s and '缺图'in s
