import hashlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "TOOLS"))
sys.path.insert(0, str(ROOT / "TOOLS/runtime_manager/src"))


def test_legacy_voice_roles():
    from ekb_model_runtime.model_registry import ModelRegistryV2
    data = {"schema":"mcp-shared-model-registry-v1","models":[
        {"model_id":"voice","task":"automatic_speech_recognition","directory":"MODELS/voice","model_fingerprint":"a"*64},
        {"model_id":"align","task":"forced_alignment","directory":"MODELS/align","model_fingerprint":"b"*64}]}
    result = ModelRegistryV2.from_dict(data)
    assert [result.entries[name].capability for name in ("voice","align")] == ["asr","forced_alignment"]


def test_bilibili_window_and_account_dispatch(monkeypatch, tmp_path):
    from bilidown import backend, mcp_tool
    import types
    monkeypatch.setitem(sys.modules, "tkinter", types.ModuleType("tkinter"))
    launches = []
    monkeypatch.setattr(backend.subprocess,"Popen",lambda cmd,**options: launches.append(cmd))
    fake = SimpleNamespace(workspace=tmp_path, _task_run=SimpleNamespace(get=lambda:None))
    result = mcp_tool.call(fake, "open_ui", tab="settings")
    assert result["ok"] and launches[0][-2:] == ["--tab","settings"]
    monkeypatch.setattr(backend.account,"cookie",lambda:"synthetic")
    monkeypatch.setattr(backend,"check_account",lambda cookie:None)
    monkeypatch.setattr(backend,"metadata",lambda bv,part,cookie:{"test_account_used":cookie=="synthetic"})
    monkeypatch.setattr(backend,"streams",lambda *a,**k:([],{}))
    result = mcp_tool.call(fake, "inspect", source="BV1xx411c7mD", auth="account")
    assert result["ok"] and result["data"]["test_account_used"]


def test_model_fetch_requires_hash_and_reuses_valid_file(monkeypatch, tmp_path):
    import io
    spec = importlib.util.spec_from_file_location("setup_models", ROOT/"scripts/setup_models.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    content = b"fixture payload"
    model = {"id":"demo","upstream":"sample/model","revision":"1"*40,"files":[
        {"path":"nested/file.txt","bytes":len(content),"sha256":hashlib.sha256(content).hexdigest()}]}
    requests = []
    def fetch(url, **kwargs):
        requests.append(url)
        return io.BytesIO(content)
    monkeypatch.setattr(tool,"urlopen",fetch)
    tool.install(model,tmp_path)
    tool.install(model,tmp_path)
    assert len(requests)==1 and requests[0].endswith("/"+"1"*40+"/nested/file.txt")
    assert (tmp_path/"demo/nested/file.txt").read_bytes()==content


def _model_cli(monkeypatch):
    spec = importlib.util.spec_from_file_location("setup_models", ROOT / "scripts/setup_models.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    calls = []
    monkeypatch.setattr(tool, "install", lambda model, target: calls.append((model["id"], target)))
    return tool, calls


def test_model_list_is_offline_and_filterable(monkeypatch, capsys):
    import json
    tool, calls = _model_cli(monkeypatch)
    catalog = json.loads(tool.CATALOG.read_bytes())["models"]
    for args, expected in [(["--list"], [m["id"] for m in catalog]),
                           (["bemarkdown", "--list"], list(tool.BEMARKDOWN_MODELS))]:
        monkeypatch.setattr(sys, "argv", ["setup_models.py", *args])
        tool.main()
        assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == expected
    assert not calls


def test_bemarkdown_preset_matches_four_roles(monkeypatch, tmp_path):
    import json
    tool, calls = _model_cli(monkeypatch)
    template = json.loads((ROOT / "config/local-model-server.example.json").read_bytes())
    config = ROOT / "TOOLS/bemarkdown/config"
    paths = {role: (config / spec["model_root"]).resolve()
             for role, spec in template["roles"].items()}
    names = {"layout": "PP-DocLayoutV3", "formula": "Xiaomi-OCR-0",
             "table": "ovisocr3", "text": "ovisocr3"}
    assert paths == {k: ROOT / "MODELS" / v for k, v in names.items()}
    monkeypatch.setattr(sys, "argv", ["setup_models.py", "bemarkdown", "ovisocr3",
                                      "--destination", str(tmp_path)])
    tool.main()
    assert calls == [(name, tmp_path.resolve()) for name in dict.fromkeys(names.values())]


def test_unknown_model_cannot_start_partial_download(monkeypatch):
    import pytest
    tool, calls = _model_cli(monkeypatch)
    for args in ([], ["bemarkdown", "unknown"], ["all", "unknown"]):
        monkeypatch.setattr(sys, "argv", ["setup_models.py", *args])
        with pytest.raises(SystemExit) as exc:
            tool.main()
        assert exc.value.code == 2
        assert not calls

