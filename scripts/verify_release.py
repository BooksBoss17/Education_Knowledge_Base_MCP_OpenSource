"""Validate the release inventory and require a byte-exact core rebuilt from source."""
from pathlib import Path
import argparse
import hashlib
import json
import subprocess
import sys

from build_core import build, regular, source_files

TOOL = "TOOLS/bemarkdown/"
HOST = "TOOLS/education_mcp/RELEASE_MANIFEST.json"
MANAGER = "TOOLS/runtime_manager/RELEASE_MANIFEST.json"
MANIFEST = "RELEASE_MANIFEST.json"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(root, name):
    if not name or "\\" in name or any(p in ("", ".", "..") or ":" in p for p in name.split("/")):
        raise ValueError("Invalid release path: " + name)
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise ValueError("Release path outside root: " + name)
    regular(path)
    return path.read_bytes()


def tracked(root):
    """An explicit release check. Installation from an extracted ZIP never needs Git."""
    data = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=root)
    names = set()
    for row in data.decode("utf8").split("\0"):
        if not row:
            continue
        header, name = row.split("\t", 1)
        mode, _, stage = header.split()
        if mode not in ("100644", "100755") or stage != "0":
            raise ValueError("Submodule, link or unresolved Git entry: " + name)
        names.add(name)
    if len(names) != len({n.casefold() for n in names}):
        raise ValueError("Case-insensitive filename collision")
    return names


def verify(root, *, strict_git=False, building=False):
    root = Path(root).resolve()
    release = json.loads(read_file(root, MANIFEST))
    files = release["files"]
    if strict_git and tracked(root) != set(files) | {MANIFEST}:
        raise ValueError("Release inventory and tracked Git files disagree")
    binary, wheel, version = build(root)
    wheel_path = TOOL + wheel["path"]
    if release["core_version"] != version or files.get(wheel_path) != wheel["sha256"]:
        raise ValueError("Rebuilt core disagrees with the release. Review and refresh the manifests.")
    expected_sources = {n for n in files if n.startswith("SOURCE/bemarkdown/")}
    if expected_sources != {"SOURCE/" + n for n in source_files(root)}:
        raise ValueError("Release source inventory mismatch")
    def get(name):
        if name == wheel_path:
            return binary
        return read_file(root, name)

    for name, expected in files.items():
        if digest(get(name)) != expected:
            raise ValueError("Release file changed: " + name)
    # Only build jobs can omit the generated copy. Installers always check the on-disk file.
    if not building or (root / wheel_path).exists():
        if read_file(root, wheel_path) != binary:
            raise ValueError("Bundled wheel differs from SOURCE")
    if {n for n in files if n.startswith(TOOL + "dist/")} != {wheel_path}:
        raise ValueError("Unexpected BeMarkdown release artifact")
    tool = json.loads(get(TOOL + "TOOL_MANIFEST.json"))
    if (tool["wheel"] != wheel or tool["version"] != version
            or tool["release_id"] != release["release_id"]):
        raise ValueError("BeMarkdown metadata mismatch")
    route = json.loads(get(TOOL + "ROUTE_MANIFEST.json"))
    if route["files"].get(wheel["path"]) != wheel["sha256"]:
        raise ValueError("Missing wheel in route manifest")
    def check(prefix, mapping):
        for name, expected in mapping.items():
            if files.get(prefix + name) != expected:
                raise ValueError("Nested manifest mismatch: " + prefix + name)
    check(TOOL, route["files"])
    for path in (MANAGER, HOST):
        record = json.loads(get(path))
        if (record["bemarkdown_wheel_sha256"] != wheel["sha256"]
                or record["release_id"] != release["release_id"]):
            raise ValueError("Adapter metadata mismatch: " + path)
        check(path.rpartition("/")[0] + "/", record["files"])
        for kind in ("skill_files", "tool_manifests"):
            check("", record.get(kind, {}))
    if record["bundle_version"] != record["version"] or "mcp-v" + record["version"] != release["release_id"]:
        raise ValueError("Host version mismatch")
    result = dict(verified=True, files=len(files), version=version, modules=wheel["python_modules"],
                  release=release["release_id"], sha256=wheel["sha256"])
    return (result, wheel_path, binary) if building else result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict-git", action="store_true")
    print(json.dumps(verify(Path(__file__).resolve().parents[1], strict_git=parser.parse_args().strict_git)))
