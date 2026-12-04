"""Exercise cross-shard access, source-bound opening, natural units and stale vectors."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"TOOLS/education_mcp"))
import knowledge_retrieval as api
from retrieval_index import build,index_root
from retrieval_sources import CATEGORIES,source_root
import retrieval_vectors

class RetrievalTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws=Path(self.temp.name)
        for category in CATEGORIES:
            source_root(self.ws,category).mkdir(parents=True)
        self.root=index_root(self.ws)
        self.model=self.ws/"model"
        self.model.mkdir()
        (self.model/"MODEL_MANIFEST.json").write_text('{"model_id":"qwen3-embedding-4b"}',encoding="utf8")

    def write(self,scope,name,content):
        p=source_root(self.ws,scope)/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(content,encoding="utf8")
        return p

    def build(self,*scopes):
        return [build(self.ws,self.root,s) for s in scopes]

    def find(self,scope,query="",**opts):
        return api.search(self.ws,self.root,self.model,scope=scope,query=query,**opts)

    def open(self,r,**options):
        return api.open_unit(self.ws,self.root,scope=r["scope"],unit_id=r["unit_id"],index_version=r["index_version"],**options)

    def test_distinct_categories_and_union(self):
        for scope in CATEGORIES:
            if scope!="questions":
                self.write(scope,"资料/x.md","## 一节\n共同实验 "+scope)
        self.build(*CATEGORIES)
        for scope in CATEGORIES:
            res=self.find(scope,"共同实验")
            self.assertEqual(set(res["status"]),{scope})
            self.assertEqual({x["scope"] for x in res["results"]},set() if scope=="questions" else {scope})
        self.assertEqual({r["scope"] for r in self.find(["papers","notes"],"实验")["results"]},{"papers","notes"})

    def test_never_opens_foreign_shard(self):
        self.write("textbooks","教材/a.md","## 实验\n教材独有")
        self.build("textbooks")
        (self.root/"questions.sqlite3").write_bytes(b"deliberately invalid sqlite")
        (self.root/"questions.vectors.sqlite3").write_bytes(b"deliberately invalid vectors")
        with patch.object(api,"shard",wraps=api.shard) as access:
            self.assertEqual(len(self.find("textbooks","教材独有")["results"]),1)
            self.assertEqual(self.find("textbooks","鸵鸟")["results"],[])
            self.assertEqual([c.args[1] for c in access.call_args_list],["textbooks","textbooks"])
        with self.assertRaises(ValueError):
            self.find([],"磁铁")
        with self.assertRaises(ValueError):
            self.find(None,"磁铁")
        with self.assertRaises(ValueError):
            self.find("../questions","磁铁")

    def test_versioned_open_update_removal_and_failed_build(self):
        p=self.write("textbooks","人教版必修一/章.md","## 位移\n位移是矢量。\n![图](fig.png)")
        p.with_name("fig.png").write_bytes(b"example-image-bytes")
        self.build("textbooks")
        r=self.find("textbooks","位移")["results"][0]
        self.assertIn("矢量",self.open(r)["content"])
        self.assertEqual(self.open(r,asset="人教版必修一/fig.png")["content"][0]["type"],"image")
        with self.assertRaises(ValueError):
            self.open(r,asset="../questions.sqlite3")
        with self.assertRaises(ValueError):
            api.open_unit(self.ws,self.root,scope="questions",unit_id=r["unit_id"],index_version=r["index_version"])
        self.assertFalse(self.build("textbooks")[0]["changed"])
        p.write_text("## 冲量\n冲量是力对时间的积累。",encoding="utf8")
        with patch("retrieval_index.units",side_effect=RuntimeError("interrupted")),self.assertRaises(RuntimeError):
            self.build("textbooks")
        with self.assertRaisesRegex(ValueError,"version"):
            self.open(r)
        self.build("textbooks")
        with self.assertRaisesRegex(ValueError,"version"):
            self.open(r)
        self.assertFalse(self.find("textbooks","位移")["results"])
        self.assertTrue(self.find("textbooks","冲量")["results"])
        p.unlink()
        self.build("textbooks")
        self.assertEqual(self.find("textbooks","冲量")["status"]["textbooks"]["state"],"empty")

    def test_standard_subtype_uses_manifest(self):
        for folder,kind in [("标准","curriculum_standard"),("论文","teaching_research")]:
            self.write("curriculum",folder+"/manifest.json",json.dumps({"kind":kind}))
            self.write("curriculum",folder+"/一.md","## 理念\n发展科学思维")
        self.build("curriculum")
        res=self.find("curriculum","科学思维",filters={"kind":"curriculum_standard"})
        self.assertEqual(len(res["results"]),1)
        self.assertIn("标准",res["results"][0]["source"]["file"])

    def test_exact_formula_preserves_sign_and_power(self):
        self.write("notes","公式/说明.md","## 条目一\n$v=a-t$\n## 条目二\n$v=a+t$\n## 条目三\n$v=a^{2}$")
        self.build("notes")
        for query,found in [(r"\(v = a − t\)","条目一"),("$v=a+t$","条目二"),("$v=a^{2}$","条目三")]:
            res=self.find("notes",query)
            self.assertEqual(res["status"]["notes"]["route"],"exact")
            self.assertEqual(len(res["results"]),1)
            self.assertIn(found,res["results"][0]["best_chunk"]["title"])
        self.assertFalse(self.find("notes","$v=a^3$")["results"])

    def test_slides_and_video(self):
        self.write("slides","课件/课件.html","<template>错误矢量字</template><article><h2>测量</h2><pre>打点纸带</pre></article>")
        self.write("videos","演示/lesson.md","## 00:14 打点计时\n计时器开始打点。")
        self.build("slides","videos")
        self.assertEqual(self.find("slides","纸带")["results"][0]["source"]["slide"],1)
        self.assertEqual(self.find("slides","错误")["results"],[])
        self.assertIn("00:14",self.find("videos","计时器")["results"][0]["best_chunk"]["title"])

    def test_vector_recovery_and_filter_before_dense_ranking(self):
        import numpy as np
        for doc in ("甲","乙"):
            self.write("notes",doc+"/a.md","## 示意\n"+doc+"图说明")
        self.build("notes")
        identity=retrieval_vectors.recipe(self.model)
        a=np.zeros(2560,dtype=np.float32)
        a[1]=1
        with patch.object(retrieval_vectors,"build_vectors",wraps=retrieval_vectors.build_vectors):
            first=retrieval_vectors.build_vectors(self.root,"notes",identity,lambda texts:np.stack([a for _ in texts]))
        self.assertEqual(first["encoded"],2)
        options={"mode":"semantic","query_encoder":lambda q,i:a,"filters":{"document":"乙"}}
        self.assertEqual(len(self.find("notes","不相同词",**options)["results"]),1)
        self.write("notes","乙/a.md","## 新节\n乙图已修订")
        self.build("notes")
        res=self.find("notes","图",**options)
        self.assertFalse(res["results"])
        self.assertIn("stale",res["status"]["notes"]["semantic_status"])
        second=retrieval_vectors.build_vectors(self.root,"notes",identity,lambda texts:np.stack([a for _ in texts]))
        self.assertEqual(second["encoded"],1)

    def test_rank_whole_books_before_cutoff_and_open_all_chapters(self):
        for book in ("甲书","乙书"):
            self.write("textbooks",book+"/manifest.json",json.dumps({"title":"同名教材"}))
            self.write("textbooks",book+"/01.md","## 导言\n开始学习")
        texts={"甲书":"\n".join(f"## 第{i}节\n弹簧弹簧弹簧弹簧" for i in range(45)),
               "乙书":"## 例题\n小球受到弹簧的作用"}
        for book,body in texts.items():
            self.write("textbooks",book+"/02.md",body)
        self.build("textbooks")
        hits=self.find("textbooks","弹簧",mode="lexical",limit=2)["results"]
        self.assertEqual([h["source"]["file"].split("/")[0] for h in hits],["甲书","乙书"])
        self.assertEqual(len({h["unit_id"] for h in hits}),2)
        hit=hits[0]
        self.assertEqual(hit["score"],hit["best_chunk"]["score"])
        chunk=self.open({**hit,"unit_id":hit["best_chunk"]["unit_id"]})
        self.assertIn("弹簧",chunk["content"])
        self.assertNotIn("开始学习",chunk["content"])
        parts=[]
        offset=0
        while offset is not None:
            page=self.open(hit,length=43,offset=offset)
            parts.append(page["content"])
            offset=page["next_offset"]
        self.assertEqual("".join(parts),"## 导言\n开始学习\n\n"+texts["甲书"])

    def test_semantic_and_hybrid_take_maximum_of_same_chunk_scores(self):
        import numpy as np
        bodies=["精确实验","精确观测","受力情况"]
        self.write("notes","A.md","## 一\n"+bodies[0]+"\n## 二\n"+bodies[1])
        self.write("notes","B.md","## 三\n"+bodies[2])
        self.build("notes")
        identity=retrieval_vectors.recipe(self.model)
        def encode(texts):
            vectors=[]
            for t in texts:
                sim=next(v for s,v in zip(bodies,[0.1,0.7,0.8]) if s in t)
                a=np.zeros(2560,dtype=np.float32);a[0]=sim;a[1]=(1-sim**2)**.5
                vectors.append(a)
            return vectors
        retrieval_vectors.build_vectors(self.root,"notes",identity,encode)
        q=np.zeros(2560,dtype=np.float32);q[0]=1
        opts=dict(query_encoder=lambda *args:q,limit=2)
        hits=self.find("notes","精确实验",mode="semantic",**opts)["results"]
        self.assertEqual([h["title"] for h in hits],["B","A"])
        self.assertAlmostEqual(hits[1]["score"],.7,places=5)
        self.assertIn("精确观测",hits[1]["excerpt"])
        hits=self.find("notes","精确实验",mode="hybrid",**opts)["results"]
        a=next(h for h in hits if h["title"]=="A")
        # Text 1 wins lexical, text 2 wins A's semantic channel:
        # fusing the two independent channel maxima would overstate A's score.
        self.assertAlmostEqual(a["score"],max(1/61+1/63,1/62+1/62))
        self.assertEqual(a["score"],a["best_chunk"]["score"])

if __name__=="__main__":
    unittest.main()
