"""Offline Keye plugin contract and lossless export under a disposable library."""
import json
from pathlib import Path
from types import SimpleNamespace
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "TOOLS/slide_studio"


def test_keye_presenter_and_rich_text(tmp_path, monkeypatch):
    monkeypatch.setenv("CLASSPAGE_STUDIO_HOME", str(tmp_path / "library"))
    spec = importlib.util.spec_from_file_location("keye_adapter", PLUGIN / "plugin/mcp_tool.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    service = SimpleNamespace(workspace=tmp_path, allowed=[tmp_path])

    def call(op, **args):
        result = adapter.call(service, "studio_" + op, args)
        assert not result.get("isError"), result
        return json.loads(result["content"][0]["text"])

    assert len(adapter.NAMES) == 14
    doc = call("create", title="Observations")
    guide = doc["authoring"]
    assert "studioIntro" in guide["instructions"]
    obj = dict(guide["componentExample"], **guide["modeExamples"]["auto"], localPlayback="full")
    formula = guide["formulaExample"]
    label = dict(formula, richText=dict(version=1, paragraphs=[dict(id="p", runs=[
        dict(kind="text", id="r", text="A"),
        dict(kind="math", id="m", omml=formula["omml"])
    ])]))
    call("edit", id=doc["id"], command=dict(op="edit", base=0, actor="agent", request="one", edits=[
        dict(path=["slides", "p1", "elements", "a"], value=obj),
        dict(path=["slides", "p1", "elements", "label"], value=label),
        dict(path=["slides", "p1", "order"], value=["a","label"])
    ]))
    call("edit", id=doc["id"], command=dict(op="edit", base=1, actor="agent", request="two", edits=[
        dict(path=["slides", "p1", "elements", "label", "richText", "r"], value=dict(expected="A", text="B"))
    ]))
    data = []
    for ext in ("html", "htmlppt"):
        path = Path(call("export", id=doc["id"], directory=".", format=ext)["file"])
        if ext == "html":
            body = path.read_text(encoding="utf8")
            assert all(key in body for key in ("studioIntroSignal", "studioClock", "StudioRichText"))
            marker = "<script type='application/json' id='classpage-data'>"
            data.append(json.loads(body.split(marker, 1)[1].split("</script>", 1)[0]))
        else:
            import hashlib
            import zipfile
            with zipfile.ZipFile(path) as z:
                meta = json.loads(z.read("manifest.json"))
                assert meta["format"] == "keye-htmlppt/1"
                raw = z.read("deck.json")
                assert hashlib.sha256(raw).hexdigest() == meta["deckSha256"]
                assert not meta["assets"] and set(z.namelist()) == {"manifest.json", "deck.json"}
                data.append({"deck": json.loads(raw), "assets": {}})
        restored = call("import", path=path.name)
        page = call("inspect", id=restored["id"], slide="p1")
        assert "richTextEditing" in page
        runs = page["slide"]["elements"]["label"]["richText"]["paragraphs"][0]["runs"]
        assert runs[0]["text"] == "B"
        assert runs[1]["omml"] == formula["omml"]
        assert page["slide"]["elements"]["a"]["localPlayback"] == "full"
    assert data[0] == data[1]
    assert adapter.call(service, "studio_export", dict(id=doc["id"], directory="..")).get("isError")
