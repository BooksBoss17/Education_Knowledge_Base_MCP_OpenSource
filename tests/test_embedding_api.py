import json
from http.server import BaseHTTPRequestHandler,HTTPServer
from pathlib import Path
import sys
import threading
import unittest
import tempfile
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"TOOLS/education_mcp"))
from embedding_api import Client,settings
from retrieval_vectors import build_vectors,available,recipe
from retrieval_index import build,index_root
from retrieval_sources import source_root

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_POST(self):
        obj=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path,self.headers.get("Authorization"),obj))
        rows=[dict(index=i,embedding=[float(i+1)]+[0.]*2559) for i in reversed(range(len(obj["input"])))]
        if self.server.invalid:
            rows[0]["index"]+=10
        body=json.dumps(dict(model=obj["model"],data=rows)).encode()
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

class EmbeddingAPI(unittest.TestCase):
    def test_protocol_checks_and_row_order(self):
        with HTTPServer(("127.0.0.1",0),Handler) as server:
            server.seen=[]
            server.invalid=False
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                client=Client(f"http://127.0.0.1:{server.server_port}/v1/embeddings","Qwen3-Embedding-4B","local")
                vectors=client.encode(["甲","乙"])
                self.assertEqual(vectors.shape,(2,2560))
                self.assertEqual(vectors[:,0].tolist(),[1.,1.])
                self.assertEqual(server.seen[0][:2],("/v1/embeddings","Bearer local"))
                server.invalid=True
                with self.assertRaisesRegex(ValueError,"row order"):
                    client.encode(["甲"])
            finally:
                server.shutdown()
                thread.join()

    def test_external_model_revision_and_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/".local").mkdir()
            conf=root/".local/knowledge-embedding.json"
            model=root/"MODELS/Qwen3-Embedding-4B"
            def set_config(url,revision):
                conf.write_text(json.dumps({"endpoint":url,"revision":revision}),encoding="utf8")
            set_config("http://127.0.0.1:1234/v1/embeddings","r1")
            first=recipe(model)
            set_config("http://127.0.0.1:1234/v1/embeddings","r2")
            self.assertNotEqual(first,recipe(model))
            set_config("http://myremote.invalid/v1/embeddings","r2")
            with self.assertRaises(ValueError):settings(model)

    def test_slice_partial_never_published_and_scoped_vector_open(self):
        import numpy as np
        import knowledge_retrieval as api
        with tempfile.TemporaryDirectory() as tmp:
            ws=Path(tmp)
            src=source_root(ws,"notes")
            src.mkdir(parents=True)
            (src/"讲义.md").write_text("## 第一\\n甲材料\\n## 第二\\n乙材料\\n## 第三\\n丙材料".replace("\\n","\n"),encoding="utf8")
            root=index_root(ws)
            version=build(ws,root,"notes")["version"]
            model=ws/"MODELS/Qwen3-Embedding-4B"
            model.mkdir(parents=True)
            (model/"MODEL_MANIFEST.json").write_text('{"model_id":"qwen3-embedding-4b"}',encoding="utf8")
            identity=recipe(model)
            vec=np.ones(2560,dtype=np.float32)/np.sqrt(2560)
            encoder=lambda texts:[vec for t in texts]
            result=build_vectors(root,"notes",identity,encoder,budget=1)
            self.assertEqual((result["complete"],result["encoded"]),(False,1))
            self.assertFalse(available(root,"notes",version,identity))
            second=build_vectors(root,"notes",identity,encoder,budget=3)
            self.assertEqual((second["complete"],second["encoded"]),(True,2))
            (root/"questions.vectors.sqlite3").write_bytes(b"not sqlite")
            (root/"questions.sqlite3").write_bytes(b"not sqlite")
            with patch.object(api.vectors,"vector_path",wraps=api.vectors.vector_path) as access:
                rr=api.search(ws,root,model,query="替换说法",scope="notes",mode="semantic",query_encoder=lambda q,i:vec)
            self.assertEqual(rr["status"]["notes"]["route"],"semantic")
            self.assertTrue(rr["results"])
            self.assertEqual({c.args[1] for c in access.call_args_list},{"notes"})
