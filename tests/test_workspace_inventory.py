import os
from pathlib import Path
import runpy

import pytest


module = Path(__file__).resolve().parents[1] / "TOOLS/education_mcp/workspace_manager.py"
api = runpy.run_path(str(module))


def workspace(tmp_path):
    return api["WorkspaceManager"](tmp_path, gpu_detector=lambda: {})


def test_summary_and_listing_follow_same_business_scope(tmp_path, monkeypatch):
    manager = workspace(tmp_path)
    manager.bootstrap()
    state = manager.state_path.read_bytes()
    for folder in ["tmp/private", "课程/空目录", "课程/tmp", "新建空目录", ".education-mcp/jobs"]:
        (tmp_path / folder).mkdir(parents=True)
    for name in ["tmp/private/skip.md", ".education-mcp/jobs/a.json", "课程/tmp/题一.PDF", "备课.md", "README"]:
        (tmp_path / name).touch()
    original = os.scandir
    def guard(path):
        assert Path(path) != tmp_path / "tmp"
        return original(path)
    monkeypatch.setattr(os, "scandir", guard)
    summary = manager.call(action="summary")
    listing = manager.inventory()
    assert summary["complete"] and listing["complete"]
    assert summary["total_directories"] == 4 and summary["total_files"] == listing["total_files"] == 3
    assert listing["counts_by_type"] == summary["counts_by_type"] == {".pdf": 1, ".md": 1, "[no extension]": 1}
    assert summary["direct_files"] == 2 and summary["child_directory_count"] == 2
    assert summary["internal_metadata"] == {"total_files": 3, "total_directories": 2}
    assert summary["directories"] == [
        {"path": "新建空目录", "total_files": 0, "total_directories": 1, "complete": True},
        {"path": "课程", "total_files": 1, "total_directories": 3, "complete": True},
    ]
    assert [f["path"] for f in listing["files"]] == sorted(["课程/tmp/题一.PDF", "备课.md", "README"])
    assert manager.summary("课程")["internal_metadata"] is None
    assert manager.summary("课程", limit=1)["next_offset"] == 1
    last = manager.summary("课程", offset=1, limit=1)
    assert last["directories"][0]["path"] == "课程/空目录" and last["next_offset"] is None
    (tmp_path / "新建空目录" / "新增.txt").touch()
    assert manager.summary()["total_files"] == 4
    (tmp_path / "备课.md").unlink()
    assert manager.inventory()["total_files"] == 3 and manager.state_path.read_bytes() == state


@pytest.mark.parametrize("prefix", ["tmp", "tmp/private", ".education-mcp/jobs", "../parent", "a//b", "/abs", "C:/escape"])
def test_internal_and_unsafe_prefixes(tmp_path, prefix):
    manager = workspace(tmp_path)
    for scan in [manager.summary, manager.inventory]:
        with pytest.raises(ValueError):
            scan(prefix)


def test_errors_do_not_turn_into_successful_empty_counts(tmp_path, monkeypatch):
    manager = workspace(tmp_path)
    blocked = tmp_path / "restricted"
    blocked.mkdir()
    (tmp_path / "ok.txt").touch()
    original = os.scandir
    def deny(path):
        if Path(path) == blocked:
            raise PermissionError("test access policy")
        return original(path)
    monkeypatch.setattr(os, "scandir", deny)
    summary = manager.summary()
    assert summary["directories"][0]["complete"] is False
    for result in [summary, manager.inventory()]:
        assert not result["complete"] and result["total_files"] == 1
        assert result["error_count"] == 1 and result["errors"] == [{"path": "restricted", "error": "PermissionError"}]


def test_long_prefix_and_quick_inspection(tmp_path, monkeypatch):
    manager = workspace(tmp_path)
    manager.bootstrap()
    parts = [str(n) + "x" * 65 for n in range(4)]
    deep = tmp_path.joinpath(*parts)
    deep.mkdir(parents=True)
    (deep / "长路径.txt").touch()
    assert manager.summary("/".join(parts))["total_files"] == 1
    monkeypatch.setattr(api["WorkspaceScan"], "report", lambda *args: pytest.fail("startup performed a full scan"))
    assert manager.inspect() == manager.bootstrap()


def test_page_order_total_and_distant_offsets(tmp_path):
    manager = workspace(tmp_path)
    names = ["a--", "a.txt", "a/one", "a0", "Z", "中", ".config", "a!/nested"]
    for name in reversed(names):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.touch()
    assert [f["path"] for i in range(0, 8, 2) for f in manager.inventory(offset=i, limit=2)["files"]] == sorted(names)
    assert manager.inventory(offset=10**20)["files"] == []
    rows = ((f"课程/{n:06}", n, 1, True) for n in reversed(range(6000)))
    assert api["ordered_page"](rows, 5234, 2) == [("课程/005234", 5234, 1, True), ("课程/005235", 5235, 1, True)]
