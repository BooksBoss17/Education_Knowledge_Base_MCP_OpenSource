"""Release regression tests run against the installed wheel, including lazy worker imports."""
from pathlib import Path
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_core import build
from verify_release import verify


@pytest.fixture
def sources(tmp_path):
    path = tmp_path / "previous wheel absent"
    shutil.copytree(ROOT / "SOURCE", path / "SOURCE", ignore=shutil.ignore_patterns("__pycache__"))
    (path / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/requirements-core.txt", path / "scripts/requirements-core.txt")
    return path


def test_reconstruct_without_wheel_or_git(sources):
    first, obj, version = build(sources)
    second = build(sources)[0]
    assert first == second
    assert obj["sha256"] == hashlib.sha256(first).hexdigest()
    assert version == verify(ROOT)["version"]
    assert first == (ROOT / "TOOLS/bemarkdown" / obj["path"]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(first)) as wheel:
        expected = {p.relative_to(sources / "SOURCE").as_posix() for p in
                    (sources / "SOURCE/bemarkdown").rglob("*.py")}
        assert expected == {n for n in wheel.namelist() if n.endswith(".py")}
        assert {"bemarkdown/session_job.py", "bemarkdown/session_recovery.py"} <= expected
        assert obj["python_modules"] == len(expected)
        assert "bemarkdown/_vendor/OMML2LATEX_LICENSE.txt" in wheel.namelist()


@pytest.mark.parametrize("missing", ["session_job", "session_recovery"])
def test_missing_method_dependency_stops_build(sources, missing):
    (sources / "SOURCE/bemarkdown" / (missing + ".py")).unlink()
    with pytest.raises(ValueError, match="model_session.py.*missing module bemarkdown." + missing):
        build(sources)


def test_new_module_is_collected_from_source(sources):
    extra = sources / "SOURCE/bemarkdown/pdf/extra_reader.py"
    extra.write_bytes(b"def load():\n    from ..session_recovery import RetryReceipts\n")
    data, info, _ = build(sources)
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        assert wheel.read("bemarkdown/pdf/extra_reader.py") == extra.read_bytes()
        assert len([n for n in wheel.namelist() if n.endswith(".py")]) == info["python_modules"]


@pytest.mark.parametrize("bad", [
    "from . import missing_module",
    "from .session_recovery import missing_symbol",
    "import bemarkdown.missing_module",
    "from importlib import import_module as load\n    load('.missing_module', __package__)",
    "import importlib\n    importlib.import_module('bemarkdown.missing_module')",
    "__import__('bemarkdown.missing_module')",
    "import dependency_not_in_requirements",
    "import importlib\n    importlib.import_module(variable)",
])
def test_broken_imports_are_not_published(sources, bad):
    (sources / "SOURCE/bemarkdown/extra.py").write_text("def read():\n    " + bad + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="extra.py"):
        build(sources)


def test_unreviewed_file_is_rejected(sources):
    (sources / "SOURCE/bemarkdown/unused.bin").write_bytes(b"not a package resource")
    with pytest.raises(ValueError, match="unexpected package data"):
        build(sources)


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
def test_installed_worker_loads_job_and_recovery(monkeypatch, tmp_path):
    import bemarkdown
    from bemarkdown.model_session import SessionProcess
    from bemarkdown.session_job import SessionJob
    from bemarkdown.session_recovery import RetryReceipts

    assert Path(bemarkdown.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    config = tmp_path / "fixture.json"
    config.write_bytes(b"{}")
    monkeypatch.setenv("EKB_MANAGED_JOB_ID", "isolated-build-check")
    start = subprocess.Popen

    def fixture_worker(command, **kwargs):
        assert command[1:3] == ["-m", "bemarkdown.model_session"]
        folder = command[command.index("--folder") + 1]
        # Leave actual Job creation, attachment, resume and graceful close untouched.
        script = ("from pathlib import Path\nimport sys,time\n"
                  "d=Path(sys.argv[1]); (d/'ready').touch()\n"
                  "end=time.monotonic()+20\n"
                  "while not (d/'STOP').exists() and time.monotonic()<end: time.sleep(.02)")
        return start([sys.executable, "-IB", "-c", script, folder], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fixture_worker)
    session = SessionProcess(config, "text", journal_root=tmp_path / "journal")
    try:
        assert isinstance(session.job, SessionJob)
        assert isinstance(session.recovery, RetryReceipts)
        assert session.recovery.recover({}) is None
        until = time.monotonic() + 10
        while not (session.folder / "ready").exists():
            assert session.child.poll() is None and time.monotonic() < until
            time.sleep(.02)
    finally:
        result = session.close()
    assert result["model_unloaded"] and result["worker_exit_code"] == 0
    assert json.loads((session.journal / "CLOSED.json").read_bytes()) == result


def test_canonical_extraction_root_and_escaping_members(tmp_path):
    from check_release import check_extract_paths

    dest = tmp_path / "long-extraction-directory"
    dest.mkdir()
    alias = dest / ".." / dest.name
    assert check_extract_paths(alias, ["folder/data.txt"]) == dest.resolve()
    for name in ("../sibling", "nested/../../outside", "/absolute", "C:/file", r"..\outside", "file:stream"):
        with pytest.raises(ValueError, match="Unsafe ZIP member"):
            check_extract_paths(alias, [name])
    if os.name == "nt":
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(dest), buffer, len(buffer))
        if 0 < size < len(buffer):
            assert check_extract_paths(Path(buffer.value), ["valid.txt"]) == dest.resolve()
