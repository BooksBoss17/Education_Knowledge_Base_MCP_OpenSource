"""Synthetic, offline regression coverage for the two retrieval views and cache boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys
from types import SimpleNamespace
import time

import numpy as np
import pytest

project = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(project if (project/"knowledge_retrieval.py").exists() else project/"TOOLS/education_mcp"))
import knowledge_retrieval as api
import retrieval_index as ix
import retrieval_vectors as vec
from retrieval_sources import source_root,reader


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(vec,"_hot",vec._HotIndex())
    monkeypatch.setattr(vec,"_budget",lambda: 192*1024**2)
    monkeypatch.setattr(api,"_readers",api.OrderedDict())
    monkeypatch.setattr(api,"_catalogs",api.OrderedDict())
    yield
    for p in tuple(api._readers):
        api._discard(p)
    with vec._hot.lock:
        vec._hot.clear()


def signal(i=0):
    a=np.zeros(2560,dtype=np.float32)
    a[i]=1
    return a


@pytest.fixture
def kb(tmp_path):
    model=tmp_path/"model"
    model.mkdir()
    (model/"MODEL_MANIFEST.json").write_text('{"model_id":"qwen3-embedding-4b"}',encoding='utf8')
    for scope in ix.CATEGORIES:
        source_root(tmp_path,scope).mkdir(parents=True)
    bank=source_root(tmp_path,"questions")/"exercises.sqlite3"
    ids=["%011d"%i for i in range(1,5)]
    with closing(sqlite3.connect(bank)) as db:
        db.executescript("""
          CREATE TABLE questions(id TEXT,stem,options,answer,explanation,type,answer_status);
          CREATE TABLE documents(sha,name);
          CREATE TABLE sources(question_id,doc_sha,number,section,role,anchor);
          CREATE TABLE tags(question_id,path,scope,importance);
          CREATE TABLE question_images(question_id,sha);
          CREATE TABLE images(sha,extension,bytes);
        """)
        db.executemany("INSERT INTO questions VALUES(?,?,?,?,?,?,?)",[
            (q,"斜面物块从静止释放 $v=at$","选择条件","A","教师推导","单选","ok") for q in ids])
        db.executemany("INSERT INTO documents VALUES(?,?)",[("x","甲卷"),("y","乙卷")])
        db.executemany("INSERT INTO sources VALUES(?,?,?,'','stem','')",
                       [(ids[0],"x","1"),(ids[0],"y","2"),(ids[1],"x","2"),(ids[2],"y","2")])
        db.executemany("INSERT INTO tags VALUES(?,?,?,?)",[
            (ids[0],"力学/摩擦力","一","主考"),(ids[0],"模型/斜面","二","关联"),
            (ids[1],"模型/斜面","一","主考"),(ids[1],"模型/斜面","二","主考"),
            (ids[2],"模型/斜面","一","关联"),(ids[3],"力学/惯性","一","主考")])
        db.commit()
    notes=source_root(tmp_path,'notes')/'合订'
    notes.mkdir()
    (notes/'manifest.json').write_text('{"title":"专题甲"}',encoding="utf8")
    for i,body in enumerate(["斜面实验记录","斜面 $v=at$ 误差分析"]):
        (notes/f'{i}.md').write_text(f"## 小节{i}\n{body}",encoding='utf8')
    root=ix.index_root(tmp_path)
    versions={c:ix.build(tmp_path,root,c)["version"] for c in ('questions','notes')}
    def search(q='斜面物块',scope='questions',**kw):
        return api.search(tmp_path,root,model,scope=scope,query=q,**kw)
    def opened(reply,item,**kw):
        cat=item["scope"]
        return api.open_unit(tmp_path,root,scope=cat,unit_id=item["unit_id"],
                             index_version=reply["status"][cat]["version"],**kw)
    return SimpleNamespace(root=root,model=model,ws=tmp_path,ids=['questions:'+q for q in ids],
                            versions=versions,search=search,opened=opened,notes=notes)


def units(data):
    return [x['unit_id'] for x in data["results"]]


def test_same_row_same_source_and_no_duplicates(kb):
    def selected(**where):return units(kb.search("",filters=where))
    assert selected(main_tag="斜面")==[kb.ids[1]]
    assert selected(main_tag="模型/斜面",tag_scope="二")==[kb.ids[1]]
    assert selected(main_tag="摩擦力",tag_scope="二")==[]
    assert selected(document="甲",number="2")==[kb.ids[1]]
    assert selected(document="乙",number="2")==[kb.ids[0],kb.ids[2]]
    assert selected(document="甲",number="2",main_tag="摩擦力")==[]
    assert selected(document="' OR 1=1 --")==[]
    assert selected(tag_scope="二")==kb.ids[:2]
    assert len(kb.search("",scope="notes",filters={"document":"专题甲"})["results"])==1


def test_query_plan_does_not_correlate_owner_rows(kb):
    with closing(reader(ix.shard(kb.root,'questions'))) as db:
        cond,args=api.conditions(dict(main_tag="摩擦力",tag_scope="一",document="甲",number="1"),"questions",True)
        plan=list(db.execute('EXPLAIN QUERY PLAN SELECT rowid FROM units u WHERE '+cond,args))
        assert not any('CORRELATED' in t[3] for t in plan)


def test_preference_is_soft_and_exact_filters_win(kb):
    plain=kb.search(mode="auto")
    # The lexical index already ranks the question tagged 斜面 first. Promote a
    # different main tag so this assertion exercises an actual change of order.
    boost=kb.search(mode="auto",prefer_main_tag="摩擦力")
    assert set(units(plain))==set(units(boost))==set(kb.ids)
    assert units(plain)[0]!=kb.ids[0] and units(boost)[0]==kb.ids[0]
    assert sum(t["preferred_tag_match"] for t in boost["results"])==1
    assert kb.search(filters={"main_tag":"摩擦力"},prefer_main_tag="斜面")==kb.search(filters={"main_tag":"摩擦力"})
    for q in (kb.ids[0],"$v=at$"):
        assert kb.search(q)==kb.search(q,prefer_main_tag="斜面")
    assert kb.search('斜面',scope='notes')==kb.search('斜面',scope='notes',prefer_main_tag='斜面')


@pytest.mark.parametrize("kwargs",[{"prefer_main_tag":False},{"prefer_main_tag":"  "},{"prefer_main_tag":"甲"*513},{"detail":"bogus"},{"detail":None}])
def test_validation(kb,kwargs):
    with pytest.raises(ValueError):
        kb.search(**kwargs)


@pytest.mark.parametrize("detail",["preview","compact"])
def test_compact_open_question_and_versioned_document(kb,detail):
    plain=kb.search("斜面",scope=["questions","notes"],mode="lexical",limit=10)
    brief=kb.search("斜面",scope=["questions","notes"],mode="lexical",limit=10,detail=detail)
    assert units(plain)==units(brief)
    assert len(brief["results"])==5
    assert '教师推导' not in json.dumps(brief,ensure_ascii=False)
    for row in brief['results']:
        assert not set(row)&{'material_paths','original_paths','first_source','index_version'}
        data=kb.opened(brief,row)
        if row['scope']=='questions':
            assert "教师推导" not in data['content']
            with pytest.raises(ValueError):
                kb.opened(brief,row,part="answer")
            assert kb.opened(brief,row,part="answer",view="teacher")["content"]=="A"
        else:
            assert "实验记录" in data["content"] and "误差分析" in data["content"]
            chunk=kb.opened(brief,dict(row,unit_id=row['best_chunk']['unit_id']))
            assert "斜面" in chunk["content"]
    assert not units(kb.search('教师推导',detail=detail,mode='lexical'))
    assert len(units(kb.search('教师推导',detail=detail,view='teacher',mode='lexical')))==4


def test_preview_respects_formulae_and_images():
    head='测量记录。'*45
    formula=r'\(F_{\text{合}}=ma\)'
    for atom in [formula,r'$$F_{\text{合}}=ma$$',r'$a=F_{\text{合}}/m$',r'\[F_{\text{合}}=ma\]']:
        result=api.preview(head+atom+'其他内容'*60,"text")
        assert atom in result and len(result)<=96
        for n in range(74,102):
            snippet=api.preview("甲"*n+atom+"乙"*65,"")
            assert len(snippet)<=96 and ("text" not in snippet or atom in snippet)
    result=api.preview("说明 "+'$$'+'z'*180+'$$'+' 初速。'+'乙'*180,"初速")
    assert "初速" in result and "z" not in result and "$" not in result
    assert 'asset:' not in api.preview('![图](asset:123 "页码") 测量','测量')


def test_cache_reused_only_for_current_document(kb,monkeypatch):
    seen=[]
    fn=api._read_catalog
    def build(*a):
        seen.append(1)
        return fn(*a)
    monkeypatch.setattr(api,"_read_catalog",build)
    result=kb.search("斜面","notes")
    row=result["results"][0]
    kb.opened(result,row)
    kb.search("斜面","notes")
    assert len(seen)==1
    (kb.notes/"1.md").write_text('## 新课\n万有引力定律',encoding='utf8')
    assert kb.search("斜面","notes")["status"]["notes"]["state"]=="refresh_pending"
    with pytest.raises(ValueError):
        kb.opened(result,row)
    ix.build(kb.ws,kb.root,'notes')
    assert kb.search("万有引力","notes")["results"]
    with pytest.raises(ValueError):
        kb.opened(result,row)
    assert len(seen)==2


def test_cached_document_metadata_does_not_leak_mutation(kb):
    data=kb.search("斜面","notes")
    row=data["results"][0]
    doc=kb.opened(data,row)
    doc["metadata"]["files"].clear()
    assert len(kb.opened(data,row)["metadata"]["files"])==2


def test_pool_never_holds_read_snapshot_or_reuses_an_error(kb,monkeypatch):
    path=ix.shard(kb.root,"questions")
    monkeypatch.setattr(api,"_WAL_MIN",0)
    with closing(sqlite3.connect(path))as writer:
        writer.execute('CREATE TABLE IF NOT EXISTS fixture(i)')
        writer.commit()
        with api._snapshot(path)as db:
            assert db.execute('pragma query_only').fetchone()[0]
            assert db.execute('select count(*) from fixture').fetchone()[0]==0
        assert not db.in_transaction
        with api._snapshot(path)as second:
            assert second is db and second.in_transaction
        writer.execute('insert into fixture values (3)')
        writer.commit()
        assert writer.execute('pragma wal_checkpoint(truncate)').fetchone()[0]==0
        with api._snapshot(path)as later:
            assert later.execute('select i from fixture').fetchone()[0]==3
        with pytest.raises(sqlite3.OperationalError):
            with api._snapshot(path)as bad:
                bad.execute("delete from fixture")
        assert path not in api._readers


def prepare(kb,recipe="fixture-a",flip=False):
    def encode(texts):
        return [signal(int(("教师推导" in t) != flip)) for t in texts]
    vec.build_vectors(kb.root,"questions",recipe,encode)
    def rank(teacher=False,allowed=None,q=None,limit=4):
        return vec.rank(kb.root,"questions",kb.versions['questions'],recipe,
                        signal(1) if q is None else q,allowed,teacher,limit,unit_count=4)
    return rank


def test_cold_warm_hit_and_view_boundaries(kb,monkeypatch):
    rank=prepare(kb)
    first=rank(True)
    assert first[1][1]==(1.0,'solution') and vec._hot.pair is None
    assert rank(True)==first
    assert vec._hot.pair is not None and not vec._hot.pair[1].flags.writeable
    with monkeypatch.context()as p:
        p.setattr(vec,"_array",lambda *a:pytest.fail("reloaded hot vectors"))
        assert rank(True)==first
        tie=signal()+signal(1)
        assert rank(True,q=tie)[1][1]==(1.0,"body")
    for _ in range(3):
        assert rank()[1][1]==(0.0,'body')
    for _ in range(2):
        assert rank(True)==first
    assert rank(True,allowed=set())==([],{})
    assert rank(True,allowed={2,4})[0]==[2,4]
    assert rank(True,allowed={2,3,4})[0]==[2,3,4]
    assert rank(True,limit=2)[0]==[1,2]


def test_cached_vectors_bound_to_recipe_version_and_database(kb):
    rank=prepare(kb)
    other=prepare(kb,"fixture-b",True)
    for _ in range(3):assert rank()[1][1][0]==0
    for _ in range(3):assert other()[1][1][0]==1
    assert vec.rank(kb.root,"questions","unknown","fixture-b",signal(1),None,False,4)==([],{})
    other_root=kb.ws/"independent"
    other_root.mkdir()
    with closing(sqlite3.connect(vec.vector_path(other_root,'questions'))) as new_db:
        with closing(reader(vec.vector_path(kb.root,"questions"))) as current:
            current.backup(new_db)
        new_db.execute("UPDATE cache SET vec=?",(signal().tobytes(),))
        new_db.commit()
    for _ in range(3):assert other()[1][1][0]==1
    assert vec.rank(other_root,"questions",kb.versions["questions"],"fixture-b",signal(1),None,False,4)[1][1][0]==0
    # External rewrite with an unchanged logical key must also invalidate the entry.
    with closing(sqlite3.connect(vec.vector_path(kb.root,"questions"))) as db:
        db.execute("UPDATE cache SET vec=?",(signal().tobytes(),))
        db.commit()
        assert other()[1][1][0]==0


@pytest.mark.parametrize("budget",[0,1])
def test_memory_budget_releases_matrix_and_keeps_streaming(kb,monkeypatch,budget):
    rank=prepare(kb)
    target=rank(True)
    assert rank(True)==target and vec._hot.pair is not None
    monkeypatch.setattr(vec,"_budget",lambda:budget)
    for _ in range(3):
        assert rank(True)==target and vec._hot.pair is None


def test_allocation_failure_streams_without_loss(kb,monkeypatch):
    rank=prepare(kb)
    target=rank(True)
    def refuse(*a,**kw):
        raise MemoryError("fixture")
    monkeypatch.setattr(np,"empty",refuse)
    assert rank(True)==target and vec._hot.pair is None


def test_cache_idle_release(kb,monkeypatch):
    monkeypatch.setattr(vec,"_IDLE_SECONDS",.15)
    rank=prepare(kb)
    rank()
    rank()
    assert vec._hot.pair
    for _ in range(120):
        if vec._hot.pair is None:break
        time.sleep(.01)
    assert vec._hot.pair is None


def test_multithreaded_ranking_keeps_views_separate(kb):
    rank=prepare(kb)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(rank,[True,False]*12))
    for i,(_,scores) in enumerate(results):
        assert set(scores.values())==({(0.,'body')} if i%2 else {(1.,'solution')})


def test_batched_pushdown_and_empty_filters(kb,monkeypatch):
    recipe=vec.recipe(kb.model)
    rank=prepare(kb,recipe)
    statements=[]
    def observing(path):
        db=reader(path)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(vec,"reader",observing)
    monkeypatch.setattr(vec,"_BATCH",1)
    assert rank(True,allowed={4,1})[0]==[1,4]
    assert len([s for s in statements if 'm.unit IN (' in s])==2
    statements.clear()
    assert rank(True,allowed={3,2,1})[0]==[1,2,3]
    assert not any('m.unit IN (' in s for s in statements)
    def unused(*a):pytest.fail('unexpected encoding')
    r=kb.search(mode="hybrid",filters={"main_tag":"不存在"},query_encoder=unused)
    assert not r["results"]
    for mode in ["semantic","hybrid"]:
        r=kb.search(mode=mode,filters={"main_tag":"斜面"},query_encoder=lambda *a:signal())
        assert units(r)==[kb.ids[1]]
        assert r["status"]["questions"]["route"]==mode


def test_parameter_limit_and_registry_schema(kb):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create table f(v)")
        db.executemany("insert into f values(?)",[(i,)for i in range(1,8)])
        if hasattr(db,'setlimit'):
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER,4)
        cursors=vec._queries(db,"select v from (select v,v as unit from f) m where ?=?",(1,1),{1,2,4,6,7},12)
        assert [r[0]for cur,_ in cursors for r in cur]==[1,2,4,6,7]
    props=api.SCHEMAS[0]['inputSchema']['properties']
    assert props["detail"]["default"]=="full" and 'prefer_main_tag' in props
    assert kb.search()==kb.search(detail="full")
    for q in [np.zeros(5),np.full(2560,np.nan),np.full(2560,np.inf)]:
        with pytest.raises(ValueError):
            vec.rank(kb.root,"questions","v","r",q,None,False,10)


def test_alternating_views_dont_thrash_or_cross_contaminate(kb):
    rank=prepare(kb)
    baseline=rank()
    rank()
    old=vec._hot.pair[1]
    for _ in range(4):
        assert rank(True)[1][1]==(1.,'solution')
        assert rank()==baseline
        assert vec._hot.pair[1] is old
    rank(True)
    rank(True)
    assert vec._hot.pair[1] is not old
    assert vec._hot.pair[1].shape==(8,2560)


def test_atomic_change_to_lexical_source_while_cached(kb,monkeypatch):
    monkeypatch.setattr(api,"_WAL_MIN",0)
    path=ix.shard(kb.root,'questions')
    with closing(sqlite3.connect(path))as writer:
        writer.execute('create table if not exists helper(x)')
        writer.commit()
        hits=kb.search('物块')
        assert units(hits)
        with closing(sqlite3.connect(source_root(kb.ws,'questions')/'exercises.sqlite3'))as source:
            source.execute("insert into documents values('new','new')")
            source.execute("create table stamp(x)")
            source.commit()
        assert kb.search("物块")["status"]["questions"]["state"]=="refresh_pending"
        with pytest.raises(ValueError,match="Source version changed"):
            kb.opened(hits,hits['results'][0])


def test_cache_opt_out_and_low_memory(kb,monkeypatch):
    first=kb.search("斜面","notes")
    assert api._catalogs
    monkeypatch.setattr(vec,"_budget",lambda:0)
    assert kb.search("斜面","notes")==first
    assert not api._catalogs
    with monkeypatch.context()as p:
        p.setattr(api,"_WAL_MIN",0)
        with closing(sqlite3.connect(ix.shard(kb.root,"questions")))as db:
            db.execute('create table tmp(x)')
            db.commit()
            kb.search('斜面')
            assert not api._readers


def test_preview_preserves_view_and_nearby_condition(kb):
    for detail in ("compact","preview"):
        data=kb.search('教师推导',detail=detail,view='teacher')
        assert all(item['matched_field']=='解析' and "教师推导" in item['excerpt'] for item in data['results'])
        stem=kb.search('斜面',detail=detail,view='stem')
        assert "教师推导" not in str(stem)
    body="先观察，"+"甲"*61+"，"+r"$a=F/m，v=at$"+"乙"*50
    assert "$" not in api.preview(body,"先观察") or r"$a=F/m，v=at$" in api.preview(body,"先观察")


def test_parallel_selectors_and_expiry(kb,monkeypatch):
    monkeypatch.setattr(api,"_WAL_MIN",0)
    monkeypatch.setattr(api,"_READER_IDLE",.08)
    path=ix.shard(kb.root,"questions")
    with closing(sqlite3.connect(path))as writer:
        writer.execute("CREATE TABLE IF NOT EXISTS fixture(i)")
        writer.commit()
        with ThreadPoolExecutor(max_workers=4)as pool:
            rows=list(pool.map(lambda _:units(kb.search("斜面")),range(16)))
        assert all(a==rows[0] for a in rows)
        assert path in api._readers
        for _ in range(80):
            if path not in api._readers:break
            time.sleep(.01)
        assert path not in api._readers
