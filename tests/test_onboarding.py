import json
import re
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
from host_entries import NAME,current,edit


def test_workbuddy_roundtrip_and_conflicts():
    other='{"mcpServers":{"classpage":{"command":"studio"}},"extra":true}'
    spec={"command":"python","args":["中文 路径"]}
    added=edit("WorkBuddy",other,spec)
    assert current("WorkBuddy",added)==spec
    assert edit("WorkBuddy",added,spec)==added
    assert json.loads(edit("WorkBuddy",added,None))==json.loads(other)
    with pytest.raises(ValueError):edit("WorkBuddy",added,{"command":"other"})
    for bad in ('{"mcpServers":[]}', '{"mcpServers":{},"mcpServers":{}}','{"mcpServers":{"education-knowledge-base":null}}'):
        with pytest.raises(ValueError):current("WorkBuddy",bad)


@pytest.mark.parametrize("original",[
    "", "[]", "[{id: unrelated, config: {x: 3}}]",
    "- id: editor\n  config: !!js process.cwd()\n",
    "- id: mcp-manager\n  config:\n    servers: {}\n    keep: yes\n- id: other\n",
    "- id: mcp-manager\n  config:\n    servers:\n      classpage: {command: studio}\n",
    "- id: mcp-manager\n  config: {servers: {classpage: {command: studio}}, keep: 2}\n"])
def test_dsh_registration(original):
    spec={"transport":"stdio","command":"python","args":["a b"],"enabled":True}
    added=edit("DSH",original,spec)
    assert current("DSH",added)==spec and edit("DSH",added,spec)==added
    removed=edit("DSH",added,None)
    assert current("DSH",removed) is None
    if "keep: yes" in original:
        import yaml
        assert yaml.safe_load(removed)[0]["config"]["keep"] is True
    if "classpage" in original:assert "classpage" in removed
    if "!!js" in original:assert "!!js process.cwd()" in removed
    if "keep" in original:assert "keep" in removed


def test_dsh_preserves_ambiguous_configuration():
    with pytest.raises(ValueError):edit("DSH","- id: mcp-manager\n- id: mcp-manager\n",{})
    with pytest.raises(ValueError):edit("DSH","- id: mcp-manager\n  disabled: true\n",{})
    with pytest.raises(ValueError):edit("DSH","- id: mcp-manager\n  config: {servers: &common {}}\n- id: other\n  config: *common\n",{})


def test_interrupted_registration_reuses_workspace_without_overwriting_edits(tmp_path,monkeypatch):
    import connect_client as installer
    home=tmp_path/"home";base=tmp_path/"app";base.mkdir();source=tmp_path/"src";source.mkdir()
    monkeypatch.setenv("DSH_HOME",str(home/".dsh"))
    program=base/"packages"/"fixture";program.mkdir(parents=True)
    monkeypatch.setattr(installer,"package",lambda source,base:program)
    monkeypatch.setattr(installer,"probe",lambda spec,directory:{"workspace":str(directory),"mode":"basic","tool_count":7})
    def run(action):
        return installer.run("WorkBuddy",action,base,home,source=source,desktop=home/"Desktop")
    original=installer.set_entry
    def interrupted(*args):
        raise OSError("simulated interruption")
    monkeypatch.setattr(installer,"set_entry",interrupted)
    with pytest.raises(OSError):run("Connect")
    path=installer.paths("WorkBuddy",home)
    assert not path.exists()
    monkeypatch.setattr(installer,"set_entry",original)
    assert run("Connect")["workspace"]==str(home/"Documents"/"教育知识库")
    modified='{"mcpServers":{"education-knowledge-base":{"command":"user-defined"}}}'
    path.write_text(modified,"utf8")
    for action in ("Connect","Disconnect"):
        with pytest.raises(ValueError):run(action)
        assert path.read_text("utf8")==modified


def rpc(spec,env,requests):
    data=b"".join((json.dumps({"jsonrpc":"2.0","id":i,"method":m,"params":p})+"\n").encode() for i,(m,p) in enumerate(requests,1))
    res=subprocess.run([spec["command"],*spec["args"]],input=data,capture_output=True,env=env,timeout=60)
    assert res.returncode==0,res.stderr.decode("utf8","replace")
    rows=[json.loads(line) for line in res.stdout.splitlines()]
    return [row["result"] for row in sorted(rows,key=lambda r:r["id"])]


def calls(spec,env,tools):
    values=rpc(spec,env,[("initialize",{}),*[("tools/call",dict(name=n,arguments=args)) for n,args in tools]])[1:]
    assert all(not item.get("isError") for item in values), values
    return [json.loads(item["content"][0]["text"]) for item in values]


@pytest.mark.parametrize("client", ["WorkBuddy","DSH"])
def test_retry_upgrades_managed_package_without_changing_workspace(tmp_path, monkeypatch, client):
    import connect_client as installer
    home=tmp_path/"home"
    base=tmp_path/"local"
    folder=home/"documents"
    old=base/"packages"/"old"
    new=base/"packages"/"new"
    for package in (old,new):
        (package/"scripts").mkdir(parents=True)
        (package/"scripts"/"connected_service.py").touch()
        (package/"RELEASE_MANIFEST.json").touch()
    monkeypatch.setenv("DSH_HOME",str(home/".dsh"))
    profile=installer.paths("DSH",home).parent
    profile.mkdir(parents=True)
    (profile/"cordis.yml").write_text("[]","utf8")
    monkeypatch.setattr(installer,"package",lambda source,base:source)
    monkeypatch.setattr(installer,"verify",lambda root:None)
    monkeypatch.setattr(installer,"probe",lambda spec,directory:{"workspace":str(directory)})
    def run(source):
        return installer.run(client,"Connect",base,home,workspace=folder,source=source)
    run(old)
    host=installer.paths(client,home)
    original=host.read_bytes()
    with monkeypatch.context() as patch:
        def interrupt(*args):
            raise OSError("interrupted host write")
        patch.setattr(installer,"set_entry",interrupt)
        with pytest.raises(OSError):run(new)
    assert host.read_bytes()==original
    assert run(new)["mcp_root"]==str(new)
    assert installer.location(installer.load_entry(host,client)[2])==(new,folder)
    assert not run(new)["registered_now"]


@pytest.mark.skipif(os.name!="nt" or not os.environ.get("EDUKB_TEST_BUNDLE"),reason="requires Windows and a built connection package")
def test_clean_windows_install_both_hosts_and_first_file(tmp_path):
    import yaml
    bundle=Path(os.environ["EDUKB_TEST_BUNDLE"])
    extracted=tmp_path/"解压 目录"
    with zipfile.ZipFile(bundle) as z:z.extractall(extracted)
    home=tmp_path/"用户 A";local=home/"Local";workspace=home/"我的资料";desktop=home/".dsh/profiles/desktop"
    desktop.mkdir(parents=True);(desktop/"cordis.yml").write_text("[]","utf8")
    patch=desktop/"cordis.patch.yml";patch.write_text("- id: unrelated\n  config: {keep: 2}\n","utf8")
    wconfig=home/".workbuddy/mcp.json"
    shell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    env={**os.environ,"USERPROFILE":str(home),"LOCALAPPDATA":str(local),"DSH_HOME":str(home/".dsh"),
         "CLASSPAGE_STUDIO_HOME":str(home/"TestStudio"),"PATH":str(shell.parent)+os.pathsep+str(Path(os.environ["SystemRoot"])/"System32")}
    def connect(client,*args,ok=True,where=None):
        cmd=[str(shell),"-NoProfile","-ExecutionPolicy","Bypass","-File",str((where or extracted)/"Connect.ps1"),"-Client",client,"-SkipModels",*map(str,args)]
        p=subprocess.run(cmd,capture_output=True,env=env,timeout=110)
        assert (p.returncode==0)==ok,(p.stdout+p.stderr).decode("utf8","replace")[-1000:]
        if ok:return json.loads(p.stdout.decode("utf-8-sig").strip().splitlines()[-1])
    assert connect("WorkBuddy","-Action","Status")["status"]=="no_managed_runtime"
    wheel=next((extracted/"packages").glob("*.whl"))
    original_wheel=wheel.read_bytes()
    wheel.write_bytes(original_wheel[:-1])
    connect("WorkBuddy","-Workspace",workspace,ok=False)
    assert not wconfig.exists() and not workspace.exists()
    wheel.write_bytes(original_wheel)
    first=connect("WorkBuddy","-Workspace",workspace)
    assert first["bemarkdown"]["status"]=="skipped"
    assert first["status"]=="awaiting_host" and first["mode"]=="basic" and first["tool_count"]==7
    assert not (Path(first["program"])/".local/model-api.json").exists()
    assert (workspace/".education-mcp/workspace.json").exists()
    copy=Path(first["program"]);shutil.rmtree(extracted)
    old=wconfig.read_bytes();assert not connect("WorkBuddy",where=copy)["registered_now"]
    assert wconfig.read_bytes()==old
    assert connect("WorkBuddy","-Action","Status",where=copy)["managed"]
    connect("WorkBuddy","-Workspace",tmp_path/"different",ok=False,where=copy)
    assert wconfig.read_bytes()==old and not (tmp_path/"different").exists()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(connect,"DSH",where=copy)
        b=pool.submit(connect,"WorkBuddy",where=copy)
        other=a.result()
        assert not b.result()["registered_now"]
    assert (other["workspace"],other["program"])==(first["workspace"],first["program"])
    ds=yaml.safe_load(patch.read_bytes());spec=next(row for row in ds if row["id"]=="mcp-manager")["config"]["servers"][NAME]
    wb=json.loads(wconfig.read_bytes())["mcpServers"][NAME]
    assert ds[0]["config"]=={"keep":2} and spec["args"]==wb["args"]
    assert calls(wb,env,[("knowledge_workspace",{"action":"inspect"})])[0]["workspace"]==str(workspace)
    assert calls(spec,env,[("knowledge_workspace",{"action":"inventory"})])[0]["workspace"]==str(workspace)
    tools=rpc(spec,env,[("initialize",{}),("tools/list",{})])[1]["tools"]
    action=next(tool for tool in tools if tool["name"]=="knowledge_workspace")["inputSchema"]["properties"]["action"]
    assert "summary" in action["enum"]
    stats=calls(wb,env,[("knowledge_workspace",{"action":"summary"})])[0]
    assert stats["total_files"]==0 and stats["internal_metadata"]["total_files"]>=1
    created=calls(spec,env,[("studio_create",{"title":"我的第一次演示"})])[0]
    key=created["id"];pg=created["authoring"]["slideExample"];edits=[]
    for i,title in enumerate(["认识资料库","查看现有资料","下一步计划"],1):
        page={**pg,"title":title,"order":["title"],"elements":{"title":{**created["authoring"]["componentExample"],"type":"text","name":"标题","text":title}}}
        edits.append(dict(path=["slides","p"+str(i)],value=page))
    edits.append(dict(path=["order"],value=["p1","p2","p3"]))
    calls(wb,env,[("studio_edit",dict(id=key,command=dict(op="edit",actor="test",request="first-three",base=0,edits=edits)))])
    state,export=calls(spec,env,[("studio_inspect",{"id":key}),("studio_export",{"id":key,"directory":str(workspace),"format":"html"})])
    offline=Path(export["file"]).read_text("utf8")
    pack=json.loads(re.search(r"id='classpage-data'>(.*?)</script>",offline,re.S).group(1))
    assert len(state["pages"])==3 and pack["deck"]["slides"]["p3"]["elements"]["title"]["text"]=="下一步计划"
    config=json.loads(old);config["mcpServers"]["other"]={"command":"kept"};wconfig.write_text(json.dumps(config),"utf8")
    assert connect("WorkBuddy","-Action","Disconnect",where=copy)["status"]=="disconnected"
    assert json.loads(wconfig.read_bytes())["mcpServers"]=={"other":{"command":"kept"}} and Path(export["file"]).exists()
    modified=patch.read_text("utf8").replace('"enabled": true','"enabled": false');patch.write_text(modified,"utf8")
    connect("DSH","-Action","Disconnect",ok=False,where=copy);assert patch.read_text("utf8")==modified
    connect("DSH",ok=False,where=copy);assert patch.read_text("utf8")==modified


@pytest.fixture
def tiny_catalog(tmp_path, monkeypatch):
    import setup_models as models
    import hashlib

    rows = []
    for key in (*models.BEMARKDOWN_MODELS, "other"):
        data = key.encode()
        rows.append({"id":key, "upstream":"test/"+key, "revision":"a"*40,
                     "files":[{"path":"config.json", "bytes":len(data),
                               "sha256":hashlib.sha256(data).hexdigest()}]})
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"models":rows}), encoding="utf8")
    monkeypatch.setattr(models, "CATALOG", catalog)
    return models


def _response(content, status=200, interval=None):
    import io
    response = io.BytesIO(content)
    response.status = status
    response.headers = {"Content-Range": interval}
    return response


def test_default_model_download_and_repair(tmp_path, tiny_catalog, monkeypatch):
    models = tiny_catalog
    calls = []

    def get(url, **kwargs):
        key = url.split("/")[4]
        calls.append(key)
        return _response(key.encode())

    monkeypatch.setattr(models, "urlopen", get)
    state = models.prepare_recommended(tmp_path)
    assert calls == list(models.BEMARKDOWN_MODELS)
    assert state["status"] == "verified" and state["downloaded_files"] == 3
    roles = json.loads(Path(state["config"]).read_bytes())["roles"]
    assert roles["text"]["model_root"] == roles["table"]["model_root"]
    assert all((Path(s["model_root"]) / "config.json").is_file() for s in roles.values())
    assert models.prepare_recommended(tmp_path)["downloaded_files"] == 0
    bad = Path(roles["formula"]["model_root"]) / "config.json"
    bad.write_bytes(b"x" * bad.stat().st_size)
    assert models.prepare_recommended(tmp_path)["downloaded_files"] == 1
    assert calls == [*models.BEMARKDOWN_MODELS, "Xiaomi-OCR-0"]
    assert bad.read_bytes() == b"Xiaomi-OCR-0"
    config = Path(state["config"])
    config.write_text("{}", encoding="utf8")
    assert models.prepare_recommended(tmp_path)["reason"] == "existing_config"
    assert config.read_bytes() == b"{}"


@pytest.mark.parametrize("accept_range", [True, False])
def test_resume_or_restart_after_network_failure(tmp_path, tiny_catalog, monkeypatch, accept_range):
    models = tiny_catalog
    calls = []
    def get(request, **kwargs):
        url = getattr(request, "full_url", request)
        data = url.split("/")[4].encode()
        calls.append(data)
        if len(calls) == 2:
            return _response(data[:3])
        if len(calls) == 3:
            assert request.get_header("Range") == "bytes=3-"
            if accept_range:
                return _response(data[3:], 206, f"bytes 3-{len(data)-1}/{len(data)}")
        return _response(data)
    monkeypatch.setattr(models, "urlopen", get)
    first = models.prepare_recommended(tmp_path)
    assert first["status"] == "pending" and first["verified_files"] == 1
    assert not (Path(first["directory"]) / "Xiaomi-OCR-0/config.json").exists()
    fixed = models.prepare_recommended(tmp_path)
    assert fixed["status"] == "verified" and fixed["downloaded_files"] == 2
    assert not list(Path(fixed["directory"]).rglob("*.part"))
    assert calls == [b"PP-DocLayoutV3", b"Xiaomi-OCR-0", b"Xiaomi-OCR-0", b"ovisocr3"]


def test_low_disk_bad_hash_and_conflict(tmp_path, tiny_catalog, monkeypatch):
    from types import SimpleNamespace
    models = tiny_catalog
    monkeypatch.setattr(models, "urlopen", lambda *a,**k: _response(b"x"*len(models.BEMARKDOWN_MODELS[0])))
    with monkeypatch.context() as patch:
        patch.setattr(models.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
        assert models.prepare_recommended(tmp_path)["reason"] == "disk_space"
        assert not (tmp_path / "models").exists()
    result = models.prepare_recommended(tmp_path)
    assert result["status"] == "pending" and result["reason"] == "validation"
    assert not list(Path(result["directory"]).rglob("*.part"))
    assert not list(Path(result["directory"]).rglob("config.json"))
    model_dir = Path(result["directory"]) / models.BEMARKDOWN_MODELS[0]
    custom = tmp_path / "teacher-file"
    custom.write_bytes(b"original")
    os.link(custom, model_dir / "config.json")
    assert models.prepare_recommended(tmp_path)["reason"] == "validation"
    assert custom.read_bytes() == b"original"


def test_connect_default_skips_and_model_error(tmp_path, tiny_catalog, monkeypatch, capsys):
    import connect_client as installer
    def stub(*args):
        return {"status": "awaiting_host" if args[1] == "Connect" else args[1],
                "mode": mode, "message": "connected"}
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "EducationKnowledgeBase").mkdir()
    monkeypatch.setattr(installer, "run", stub)
    def fail(*args, **kwargs):
        raise OSError("sensitive server details")
    monkeypatch.setattr(tiny_catalog, "urlopen", fail)
    def connect(*args):
        monkeypatch.setattr(sys, "argv", ["connect_client.py", "--client", "WorkBuddy", *args])
        assert installer.main() == 0
        out = capsys.readouterr().out
        assert "sensitive" not in out
        return json.loads(out)
    mode = "basic"
    assert "bemarkdown" not in connect("--action", "Status")
    assert "bemarkdown" not in connect("--action", "Disconnect")
    assert connect("--skip-models")["bemarkdown"]["status"] == "skipped"
    mode = "existing_full"
    assert connect()["bemarkdown"]["status"] == "existing_full"
    mode = "basic"
    result = connect()
    assert result["status"] == "awaiting_host"
    assert result["bemarkdown"]["status"] == "pending"
