"""Offline contracts for source evidence, conversion receipts and download recovery."""
import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from PIL import Image

TOOLS = Path(__file__).resolve().parents[1] / "TOOLS"
HOST = TOOLS / "education_mcp"


@pytest.fixture(scope="module")
def server():
    return runpy.run_path(str(HOST / "server.py"))["Service"]


def read_source(server, path, **kw):
    service = server.__new__(server)
    service.allowed = [path.parent]
    service.state = lambda _job: dict(source=str(path), source_sha256=sha256(path.read_bytes()).hexdigest())
    result = service.source("a" * 32, "image", **kw)["content"]
    meta = json.loads(result[0]["text"])
    data = base64.b64decode(result[1]["data"])
    assert meta["image_sha256"] == sha256(data).hexdigest()
    with Image.open(BytesIO(data)) as image:
        return meta, image.convert("RGB")


MEDIA = "word/media/image1.png"


def as_word(path, image, **options):
    buf = BytesIO()
    image.save(buf, "PNG", **options)
    with ZipFile(path, "w") as doc:
        doc.writestr(MEDIA, buf.getvalue())
    return path


@pytest.mark.parametrize("mode", ["RGBA", "LA", "P", "RGB"])
def test_word_image_white_background_and_crop(tmp_path, server, mode):
    image = Image.new(mode, (4, 2))
    if mode == "P":
        image.putpalette([0, 0, 0, 0, 0, 0, 80, 80, 80])
        image.putpixel((1, 0), 1)
        image.putpixel((2, 0), 2)
        opts = {"transparency": bytes([0, 255, 128])}
    else:
        image.putpixel((1, 0), {"RGBA": (0, 0, 0, 255), "LA": (0, 255), "RGB": (0, 0, 0)}[mode])
        image.putpixel((2, 0), {"RGBA": (80, 80, 80, 128), "LA": (80, 128), "RGB": (80, 80, 80)}[mode])
        opts = {}
    path = as_word(tmp_path / "input.docx", image, **opts)
    _, result = read_source(server, path, image_name=MEDIA)
    assert result.getpixel((0, 0)) == ((0,)*3 if mode == "RGB" else (255,)*3)
    assert result.getpixel((1, 0)) == (0,)*3
    assert result.getpixel((2, 0)) == ((80,)*3 if mode == "RGB" else (167,)*3)
    _, crop = read_source(server, path, image_name=MEDIA, region=[0.25, 0, 0.75, 0.5])
    assert crop.size == (2, 1) and crop.tobytes() == result.crop((1, 0, 3, 1)).tobytes()


def test_word_media_has_no_physical_page(tmp_path, server):
    path = as_word(tmp_path / "input.docx", Image.new("RGB", (5, 4)))
    for options in ({}, {"page": 1}):
        meta, _ = read_source(server, path, image_name=MEDIA, **options)
        assert meta["image_name"] == MEDIA and meta.get("page") is None
    with pytest.raises(ValueError, match="page"):
        read_source(server, path, image_name=MEDIA, page=97)
    with pytest.raises(ValueError, match="pixel"):
        read_source(server, path, image_name=MEDIA, region=[0, 0, .001, .001])


def test_word_page_rejected_before_read(tmp_path, server):
    path = as_word(tmp_path / "one.docx", Image.new("RGB", (4, 4)))
    with pytest.raises(ValueError, match="page"):
        read_source(server, path, image_name=MEDIA, page=97)


def test_pdf_only_attests_page(tmp_path, server):
    import fitz
    path = tmp_path / "original.pdf"
    with fitz.open() as doc:
        doc.new_page(width=96, height=64)
        doc.new_page(width=72, height=36)
        doc.save(path)
    meta, image = read_source(server, path, page=2)
    assert meta["page"] == 2 and image.size == (144, 72) and not meta.get("image_name")
    with pytest.raises(ValueError, match="image_name"):
        read_source(server, path, page=2, image_name="unrelated.png")
    with pytest.raises(ValueError, match="page"):
        read_source(server, path, page=3)


def test_standalone_name_must_match(tmp_path, server):
    path = tmp_path / "single.png"
    Image.new("RGBA", (8, 8)).save(path)
    meta, image = read_source(server, path, image_name=path.name)
    assert meta["page"] == 1 and image.getpixel((2, 2)) == (255,)*3
    with pytest.raises(ValueError, match="image_name"):
        read_source(server, path, image_name="other.png")


@pytest.fixture
def conversion(tmp_path, monkeypatch):
    job = "c" * 32
    payload = dict(source=str(tmp_path / "x.pdf"), source_sha256="d" * 64)
    observed = dict(job_id=job, program_id="education-convert", workspace=str(tmp_path),
                    payload=payload, state="SUCCEEDED")
    fn = runpy.run_path(str(HOST / "managed_bridge.py"))["status"]
    client = SimpleNamespace(status=lambda _: observed)
    monkeypatch.setitem(fn.__globals__, "bootstrap", lambda _: {"existing_client": lambda _: client})
    path = tmp_path / "state.json"
    service = SimpleNamespace(workspace=tmp_path, mcp_root=tmp_path, state_path=lambda _: path)
    state = dict(job_id=job, status="SUCCEEDED", conversion={"package_path": str(tmp_path)}, **payload)
    return lambda: fn(service, job), observed, state, path


@pytest.mark.parametrize("program", ["speech-transcribe", "behtml-render", "retrieval-build"])
def test_reject_other_programs_without_reading_their_payload(conversion, program):
    get, observed, _, _ = conversion
    observed["program_id"] = program
    if program != "speech-transcribe":
        observed["payload"] = {}
    with pytest.raises(ValueError, match="conversion job"):
        get()


@pytest.mark.parametrize("change", ["missing", "job_id", "source_sha256", "conversion", "status"])
def test_no_success_without_matching_receipt(conversion, change):
    get, observed, state, path = conversion
    if change != "missing":
        state[change] = {} if change == "conversion" else "wrong"
        path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="receipt"):
        get()


def test_valid_job_and_inflight_state(conversion):
    get, observed, state, path = conversion
    for actual in ("QUEUED", "RUNNING", "FAILED", "CANCELLED"):
        observed["state"] = actual
        assert get()["status"] == actual
    path.write_text(json.dumps(state), encoding="utf-8")
    observed["state"] = "SUCCEEDED"
    assert get()["conversion"] == state["conversion"]
    observed["workspace"] = str(path.parent / "other")
    with pytest.raises(ValueError, match="workspace"):
        get()


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    from bilidown import backend
    good, broken = "a"*32, "b"*32
    with backend.connect(tmp_path) as db:
        for jid in (good, broken):
            dest = backend.folder(tmp_path, jid)
            dest.mkdir(parents=True)
            data = b"synthetic-bytes"
            (dest/"video.mp4").write_bytes(data)
            receipt = dict(job_id=jid, size=len(data), sha256=sha256(data).hexdigest())
            (dest/"source.json").write_text(json.dumps(receipt), encoding="utf-8")
            db.execute("INSERT INTO jobs(id,spec,state,phase,updated) VALUES(?,?,'RUNNING','resolve',1)",
                       (jid, json.dumps({"part": 1 if jid == good else 2})))
    return backend, good, broken, dest, receipt


@pytest.mark.parametrize("case", ["truncated", "binary", "empty", "array", "size", "digest",
                                   "wrong_id", "attachment", "missing_manifest", "bad_video"])
def test_download_recovery_is_per_job(downloads, tmp_path, case):
    api, good, broken, dest, saved = downloads
    manifest = dest / "source.json"
    if case == "missing_manifest":
        manifest.unlink()
    elif case == "bad_video":
        (dest / "video.mp4").write_bytes(b"x" * saved["size"])
    else:
        examples = {"truncated": b'{"job_id":', "binary": b'\xff', "empty": b"{}", "array": b"[]",
                    "size": json.dumps({**saved, "size": 0}).encode(),
                    "digest": json.dumps({**saved, "sha256": None}).encode(),
                    "wrong_id": json.dumps({**saved, "job_id": good}).encode(),
                    "attachment": json.dumps({**saved, "attachments": [{}]}).encode()}
        manifest.write_bytes(examples[case])
    for _ in range(2):
        rows = {item["job_id"]: item for item in api.command(tmp_path, "list")}
        assert set(rows) == {good, broken}
        assert rows[good]["state"] == "SUCCEEDED"
        assert rows[broken]["state"] == "INTERRUPTED"
        assert rows[broken]["error"] == "RECEIPT_INVALID"
    assert api.command(tmp_path, "verify", job_id=good)["verified"]
    with pytest.raises(api.Failure, match="核对"):
        api.command(tmp_path, "retry", job_id=broken)
    manifest.write_text(json.dumps(saved), encoding="utf-8")
    (dest / "video.mp4").write_bytes(b"synthetic-bytes")
    assert api.command(tmp_path, "status", job_id=broken)["state"] == "SUCCEEDED"
    assert api.command(tmp_path, "verify", job_id=broken)["verified"]


@pytest.mark.parametrize("suffix,options,reason", [
    (".docx", dict(page=97, image_name=MEDIA), "page"),
    (".docx", dict(image_name="word/media/missing.png"), "embedded"),
    (".pdf", dict(image_name="unrelated.png"), "image_name"),
    (".png", dict(image_name="unrelated.png"), "image_name"),
])
def test_queued_locator_validation_precedes_dispatch(tmp_path, server, suffix, options, reason):
    path = tmp_path / ("source" + suffix)
    if suffix == ".docx":
        as_word(path, Image.new("RGB", (8, 8)))
    else:
        path.touch()
    service = server.__new__(server)
    service.state = lambda _: {"source": str(path)}
    service.allowed = [tmp_path]
    # Invalid locators must fail locally, without a manager or a submitted job.
    read = runpy.run_path(str(HOST / "source_image_worker.py"))["read_in_queue"]
    with pytest.raises(ValueError, match=reason):
        read(service, dict(job_id="d" * 32, kind="image", **options))
