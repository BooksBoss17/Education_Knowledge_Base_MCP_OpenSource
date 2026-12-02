"""Durable receipt, scope and resume contracts for the index maintenance entry point."""
import sqlite3
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"TOOLS/education_mcp"))
import index_maintenance as ix
from retrieval_index import build,index_root
from retrieval_sources import source_root

@pytest.fixture
def workspace(tmp_path):
    for cat in ix.CATEGORIES:
        source_root(tmp_path,cat).mkdir(parents=True)
    (source_root(tmp_path,"notes")/"notes.md").write_text("# 测试\n匀速运动。",encoding="utf8")
    return tmp_path

def test_no_knowledge_and_replayed_publication(workspace):
    root=index_root(workspace)
    receipt={"disposition":"no_knowledge"}
    assert ix.handoff(workspace,["notes"],receipt,defer=True)["state"]=="no_change"
    assert not root.exists()
    receipt.update(supersedes="old",import_id="new")
    for _ in range(2):
        assert ix.handoff(workspace,["notes"],receipt,defer=True)["state"]=="pending_batch"
    assert ix.revisions(root,"notes")== (1,0,{})
    assert not ix.journal_path(root,"questions").exists()

def test_same_active_job_and_receipt_scope(workspace):
    c=Mock()
    c.submit.return_value={"job_id":"job-1"}
    c.status.return_value={"state":"RUNNING","job_id":"job-1"}
    result=ix.schedule(c,workspace,"notes","lexical",None)
    assert result==ix.schedule(c,workspace,"notes","lexical",None)
    assert c.submit.call_count==1
    ix.refresh(c,workspace,c.submit.call_args.args[2],None)
    assert ix.schedule(c,workspace,"notes","lexical",None)["state"]=="ready"

def test_explicit_vector_sync_reconciles_source_changes(workspace):
    root=index_root(workspace)
    model=workspace/"MODELS/Qwen3-Embedding-4B"
    model.mkdir(parents=True)
    (model/"MODEL_MANIFEST.json").write_text('{"model_id":"qwen3-embedding-4b"}',encoding="utf8")
    build(workspace,root,"notes")
    assert ix.state(workspace,root,"notes",model)["remaining_parts"]==1
    (source_root(workspace,"notes")/"notes.md").unlink()
    c=Mock()
    c.submit.return_value={"job_id":"new-job"}
    job=ix.schedule(c,workspace,"notes","vector",model)
    assert job["phase"]=="lexical" and ix.pending(root,"notes")
    ix.refresh(c,workspace,c.submit.call_args.args[2],model)
    row=ix.state(workspace,root,"notes",model)
    assert row["lexical"]==row["vector"]=="ready" and row["units"]==0

def test_new_receipt_updates_equal_size_and_timestamp(workspace):
    root=index_root(workspace)
    before=build(workspace,root,"notes")
    p=source_root(workspace,"notes")/"notes.md"
    old=p.stat()
    p.write_text(p.read_text(encoding="utf8").replace("匀速","变速"),encoding="utf8")
    os.utime(p,ns=(old.st_atime_ns,old.st_mtime_ns))
    assert p.stat().st_size==old.st_size
    ix.handoff(workspace,["notes"],{"import_id":"revised"},defer=True)
    updated=ix.refresh(Mock(),workspace,{"scope":"notes","target":"lexical"},None)
    assert updated["changed"] and updated["version"]!=before["version"]
    assert not ix.refresh(Mock(),workspace,{"scope":"notes","target":"lexical"},None)["changed"]

def test_exercise_folder_sharing_conflict_retries_before_handoff(workspace,monkeypatch):
    from exercise_import import store_document,sha
    src=workspace/"讲义.docx"
    src.write_bytes(b"sample")
    doc=dict(name=src.name,sha=sha(src.read_bytes()),text="例题原文",source=str(src),images={})
    rename=Path.rename
    attempts=[]
    def congested(path,destination):
        if path.name=="doc":
            attempts.append(str(path))
            if len(attempts)==1:
                error=PermissionError("directory briefly locked")
                error.winerror=32
                raise error
        return rename(path,destination)
    monkeypatch.setattr(Path,"rename",congested)
    output=store_document(workspace,doc)
    assert len(attempts)==2 and (workspace/output/"全文.md").read_text(encoding="utf8")=="例题原文"
