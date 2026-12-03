"""Regression gates for the opt-in full-GPU recipe, model lifecycle and partial vectors."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"TOOLS/education_mcp"))
import embedding_api
import embedding_server
import retrieval_vectors as vectors
from retrieval_index import build,index_root
from retrieval_sources import source_root,encode
import retrieval_worker as worker


def test_recipe_separates_full_gpu_from_both_existing_local_caches(tmp_path):
    model=tmp_path/'MODELS/Qwen3-Embedding-4B'
    model.mkdir(parents=True)
    manifest=b'{"model_id":"qwen3-embedding-4b"}'
    (model/'MODEL_MANIFEST.json').write_bytes(manifest)
    folder=tmp_path/'.local'
    folder.mkdir()
    profiles={}
    for device in ('cpu','cuda','cuda-desktop'):
        (folder/'knowledge-embedding.json').write_text(json.dumps({'device':device}),encoding='utf8')
        profiles[device]=vectors.recipe(model)
        if device!='cuda-desktop':
            old=hashlib.sha256(manifest+encode(['api-v1-half-cuda-layers',vectors.CONFIG,device,2]).encode()).hexdigest()
            assert profiles[device]==old
    assert len(set(profiles.values()))==3


def test_watchdog_terminates_owned_server_and_propagates_the_cause(monkeypatch):
    guard=Mock()
    guard.check.side_effect=[None,RuntimeError('low GPU headroom')]
    monkeypatch.setattr(embedding_server,'DesktopGuard',lambda:guard)
    from threading import Event
    stopped=Event()
    proc=Mock()
    proc.poll.return_value=None
    proc.terminate.side_effect=stopped.set
    with pytest.raises(RuntimeError,match='low GPU headroom'),embedding_api.desktop_watchdog(proc):
        assert stopped.wait(4)
    proc.terminate.assert_called_once()
    guard.close.assert_called_once()


def test_time_sliced_commits_and_generation_change(tmp_path):
    base=source_root(tmp_path,'notes')
    base.mkdir(parents=True)
    path=base/'原始.md'
    path.write_text('\n'.join(f'## 标题{i}\n练习{i}' for i in range(11)),encoding='utf8')
    root=index_root(tmp_path)
    version=build(tmp_path,root,'notes')['version']
    seen=[]
    def embedding(texts):
        seen.extend(texts)
        return [np.zeros(2560,dtype='float32') for _ in texts]
    result=vectors.build_vectors(root,'notes','test',embedding,64,expected_version=version,yield_checkpoint=lambda n:n>=8)
    assert result['encoded']==8 and not result['complete'] and not vectors.available(root,'notes',version,'test')
    path.write_text(path.read_text('utf8')+'\n## 新题\n新内容',encoding='utf8')
    updated=build(tmp_path,root,'notes')['version']
    stale=vectors.build_vectors(root,'notes','test',embedding,64,expected_version=version)
    assert stale['superseded'] and len(seen)==8
    done=vectors.build_vectors(root,'notes','test',embedding,64,expected_version=updated)
    assert done['complete'] and len(seen)==len(set(seen))==12


def test_local_maintenance_yields_at_committed_batch_for_waiting_query(tmp_path,monkeypatch):
    model=tmp_path/'MODELS'/'Qwen3-Embedding-4B'
    model.mkdir(parents=True)
    (model/'MODEL_MANIFEST.json').write_text('{"model_id":"qwen3-embedding-4b"}',encoding='utf8')
    base=source_root(tmp_path,'notes');base.mkdir(parents=True)
    (base/'原始.md').write_text('\n'.join(f'## 标题{i}\n练习{i}' for i in range(20)),encoding='utf8')
    version=build(tmp_path,index_root(tmp_path),'notes')['version']
    client=Mock()
    client.list.return_value=[{'program_id':vectors.PROGRAM,'payload':{'action':'query'}}]
    @contextmanager
    def mock_api(_):
        api=Mock(calls=1)
        api.encode.side_effect=lambda texts:[np.ones(2560,dtype='float32') for _ in texts]
        yield api
    monkeypatch.setattr(worker,'open_api',mock_api)
    out=worker.maintain_vectors(client,tmp_path,model,'notes',{'version':version,'recipe':vectors.recipe(model),'max_new_vectors':64})
    assert out['encoded']==8 and not out['complete']
