"""Boundary of the API-first wheel. No live models, credentials or teaching data."""
import ast
import hashlib
import inspect
from types import SimpleNamespace
import zipfile

from PIL import Image
import pytest

import bemarkdown
from bemarkdown import image_input, pipeline


def tiny_docx(tmp_path):
    doc = tmp_path / "sample.docx"
    with zipfile.ZipFile(doc, "w") as package:
        package.writestr("[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>')
        package.writestr("_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
        package.writestr("word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>Native proof</w:t></w:r></w:p></w:body></w:document>')
    return doc


@pytest.mark.parametrize("prior_plan", [False, True])
def test_old_raster_stops_before_processing(tmp_path, prior_plan):
    source = tmp_path / "probe.png"
    Image.new("RGB", (32, 16), "white").save(source)
    out = tmp_path / "legacy"
    plan = out / "review_plan.json"
    if prior_plan:
        out.mkdir()
        plan.write_bytes(b'{"marker":1}')
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    engine = SimpleNamespace(convert=lambda *a, **k: pytest.fail("legacy PDF conversion started"))
    with pytest.raises(NotImplementedError, match=r"bemarkdown\.convert_document"):
        image_input.convert_raster_image(source, out, pdf_runtime=engine,
                                         expected_source_sha256=source_hash, debug=True)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    if prior_plan:
        assert list(out.iterdir()) == [plan] and plan.read_bytes() == b'{"marker":1}'
    else:
        assert not out.exists()


def test_word_auto_without_adapter_fails_before_creating_output(tmp_path):
    source = tiny_docx(tmp_path)
    out = tmp_path / "new"
    with pytest.raises(ValueError, match=r"formula_ocr_adapter.*bemarkdown\.convert_document"):
        pipeline.convert_docx(source, out, formula_ocr="auto")
    assert not out.exists()


@pytest.mark.parametrize("mode", ["default", "off", "auto"])
def test_word_modes_preserve_native_text(tmp_path, mode):
    source = tiny_docx(tmp_path)
    calls = []
    options = {} if mode == "default" else {"formula_ocr": mode}
    if mode == "auto":
        options["formula_ocr_adapter"] = SimpleNamespace(
            process=lambda doc, out, report: calls.append(report["formula_ocr"]["enabled"]))
    result = pipeline.convert_docx(source, tmp_path/"out", **options)
    assert "Native proof" in result.markdown_path.read_text("utf8")
    assert calls == ([True] if mode == "auto" else [])


def test_public_word_off_needs_no_api(tmp_path, monkeypatch):
    monkeypatch.delenv("BEMARKDOWN_MODEL_API_CONFIG", raising=False)
    result = bemarkdown.convert_document(tiny_docx(tmp_path), tmp_path/"published",
                                         formula_ocr="off", mtef_cache="memory")
    assert "Native proof" in (result.package_path / "document.md").read_text("utf8")


def test_helpers_do_not_import_retired_backends():
    for module in (image_input, pipeline):
        nodes = ast.walk(ast.parse(inspect.getsource(module)))
        imports = {node.module for node in nodes if isinstance(node, ast.ImportFrom) and node.level}
        assert not imports.intersection({"production", "selective_review", "formula_ocr"})
