"""Local references contain only identifiers, never access tokens or source text."""
import hashlib,io,json,sys,zipfile
from pathlib import Path
from PIL import Image
import pytest
from test_reading import api,catalog,first,fixture,jobs,put,raw,serv,Problem,metadata
from behtml import references as refs
from behtml.reader import attachments

def test_reference_open_requires_current_layout_and_visibility(tmp_path,monkeypatch):
    source,_=fixture(tmp_path,'资料',b'source')
    item=first(tmp_path)
    meta={'pages':3,'sha256':item.sha,'engine':'original-pdf'}
    monkeypatch.setattr(jobs,'ready_file',lambda ws,entry:(source,meta))
    ref=refs.doc_ref(tmp_path,item,meta,page=2)
    s=serv(tmp_path)
    assert api.dispatch(s,'knowledge_catalog',dict(action='resolve',reference=ref))==dict(version_id=item.version,page=2)
    with pytest.raises(Problem):api.dispatch(s,'behtml_open',dict(reference=ref,view='stem'))
    with pytest.raises(Problem):refs.resolve(catalog.Catalog(tmp_path),ref+'4')
    meta['sha256']='4'*64
    with pytest.raises(Problem):refs.resolve(catalog.Catalog(tmp_path),ref)
    meta['sha256']=item.sha
    api.dispatch(s,'knowledge_catalog',dict(action='withdraw',material_id=item.material,revision=0,confirmed=True))
    with pytest.raises(Problem):refs.resolve(catalog.Catalog(tmp_path),ref)
    assert not api.dispatch(s,'knowledge_catalog',dict(action='resolve',source_sha256=item.sha))['matched']

def test_manual_page_binding_independent_of_source(tmp_path,monkeypatch):
    source,_=fixture(tmp_path,'样本',b'source')
    obj=first(tmp_path)
    info={'pages':6,'sha256':obj.sha,'engine':'original-pdf'}
    monkeypatch.setattr(jobs,'ready_file',lambda ws,entry:(source,info))
    q={'question_id':'0'*11,'parts':{'stem':'A'}}
    origin=[dict(anchor='L1-L2')]
    old,_=refs.binding(tmp_path,q,obj,origin)
    request=dict(action='set_page',binding=old['binding'],revision=0,confirmed=True,first=4,last=6)
    record=refs.save(tmp_path,q,obj,origin,request)
    assert record['last']==6
    with pytest.raises(Problem):refs.save(tmp_path,q,obj,origin,request)
    assert refs.binding(tmp_path,q,obj,origin)[0]['first']==4
    assert 'first'not in refs.binding(tmp_path,q,obj,[dict(anchor='L2-L3')])[0]
    info['sha256']='a'*64
    assert 'first'not in refs.binding(tmp_path,q,obj,origin)[0]
    assert source.read_bytes()==b'source'

def test_ambiguous_chapters_prove_only_their_own_sources(tmp_path):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'TOOLS/education_mcp'))
    import knowledge_retrieval as kr
    dest=tmp_path/'KNOWLEDGE_BASE'/catalog.FOLDERS['notes']/'样本'
    entry=dest/'模块.md'
    block='<a id="{}"></a>\n## 内容\n正文\n'
    data=(block.format('1'*20)+block.format('2'*20)).encode()
    raw(entry,data)
    sources=[dict(sha256=s*64)for s in ('a','b')]
    sections=[dict(id=str(i)*20,sources=[dict(source_sha256=r['sha256'])])for i,r in enumerate(sources,1)]
    put(dest/'manifest.json',dict(sources=sources,sections=sections,files={entry.name:hashlib.sha256(data).hexdigest()}))
    def scope(lo,hi):
        return kr._source_metadata(tmp_path,'notes',dict(file='样本/模块.md',line_start=lo,line_end=hi))
    assert scope(3,3)['source_sha']=='a'*64
    assert scope(5,6)['source_sha']=='b'*64
    assert scope(3,5)['source_sha']is None
    entry.write_bytes(b'replaced')
    assert len(scope(5,5)['source_hashes'])==2 and scope(5,5)['source_sha']is None

def test_reading_reference_filters_family(tmp_path):
    f,manifest=fixture(tmp_path,'卷',b'raw')
    f2,_=fixture(tmp_path,'试卷',b'raw2')
    ref=dict(unit_id='curriculum:chunk',metadata={'file':manifest.parent.name+'/模块.md'})
    with pytest.raises(Problem):refs.related(tmp_path,ref,'stem')
    rows=refs.related(tmp_path,ref,'teacher')['items']
    assert len(rows)==1 and catalog.Catalog(tmp_path).find(rows[0]['version_id']).source==f
    ref['metadata']['source_sha']=hashlib.sha256(f2.read_bytes()).hexdigest()
    assert not refs.related(tmp_path,ref,'teacher')['matched']

def test_verified_attachment_and_mismatched_member(tmp_path):
    stream=io.BytesIO();Image.new('RGB',(12,13),'blue').save(stream,format='PNG')
    payload=stream.getvalue()
    f=tmp_path/'测试.docx';member='word/media/image2.png'
    with zipfile.ZipFile(f,'x')as z:z.writestr(member,payload)
    item=catalog.Item('papers',f.name,f,hashlib.sha256(f.read_bytes()).hexdigest(),tmp_path,f,{},'k')
    cfg=dict(member=member,sha256=hashlib.sha256(payload).hexdigest())
    assert 'data:image/png;base64,'in attachments(item,{'supplement':[cfg]})
    with pytest.raises(Problem):attachments(item,dict(supplement=[dict(cfg,sha256='a'*64)]))
    with pytest.raises(Problem):attachments(item,dict(supplement=[dict(cfg,member='../image2.png')]))
