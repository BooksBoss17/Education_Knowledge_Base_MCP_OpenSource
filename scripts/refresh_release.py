"""Maintainer command: explicitly refresh generated artifacts after reviewing the staged public tree."""
from pathlib import Path
import argparse
import json
import re

from build_core import ROOT, atomic_write, build
from verify_release import HOST, MANAGER, MANIFEST, TOOL, digest, read_file, tracked, verify


def refresh(release):
    if not re.fullmatch(r"mcp-v\d+\.\d+\.\d+", release):
        raise ValueError("Expected a stable mcp-vX.Y.Z release identifier")
    version = release.removeprefix("mcp-v")
    files = tracked(ROOT)
    original = json.loads(read_file(ROOT, MANIFEST))
    tool = json.loads(read_file(ROOT, TOOL + "TOOL_MANIFEST.json"))
    original_wheel_hash = tool["wheel"]["sha256"]
    old = TOOL + tool["wheel"]["path"]
    binary, wheel, core_version = build()
    new = TOOL + wheel["path"]
    if old != new and not re.fullmatch(r"TOOLS/bemarkdown/dist/bemarkdown-[0-9a-z.+]+-py3-none-any\.whl", old):
        raise ValueError("Invalid previous wheel path")
    if old == new and tool["wheel"]["sha256"] != wheel["sha256"]:
        raise ValueError("Bump the core version before changing the wheel")
    if old != new and (ROOT / old).exists() and digest(read_file(ROOT, old)) != tool["wheel"]["sha256"]:
        raise ValueError("Unrecognized old binary. Refusing to replace it.")
    if (ROOT / new).exists() and read_file(ROOT, new) != binary:
        raise ValueError("An unrelated wheel is already at the destination")
    files.discard(old)
    files.add(new)
    files.remove(MANIFEST)
    code = read_file(ROOT, "TOOLS/education_mcp/server.py").decode("utf8")
    if f'VERSION = "{version}"' not in code:
        raise ValueError("Update the public host version first")
    for name in files:
        parts = name.casefold().split("/")
        if (set(parts) & {".local", ".venv", "__pycache__", "node_modules", ".env"} or
                name.lower().endswith((".safetensors", ".gguf", ".onnx", ".pyc", ".pem", ".key", ".private.json"))):
            raise ValueError(f"Private or generated input: {name}")
        if name != new:
            read_file(ROOT, name)
    def write(name, obj):
        atomic_write(ROOT/name, (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode())
    def hashes(names, base=""):
        return {n: digest(read_file(ROOT, base+n)) for n in sorted(names)}
    atomic_write(ROOT/new, binary)
    tool.update(version=core_version, release_id=release, wheel=wheel)
    write(TOOL+"TOOL_MANIFEST.json", tool)
    route = json.loads(read_file(ROOT, TOOL+"ROUTE_MANIFEST.json"))
    route["files"] = hashes([wheel["path"] if TOOL + n == old else n for n in route["files"]], TOOL)
    write(TOOL+"ROUTE_MANIFEST.json", route)
    for path in (MANAGER, HOST):
        record = json.loads(read_file(ROOT, path))
        record.update(release_id=release, bemarkdown_wheel_sha256=wheel["sha256"])
        if path == HOST:
            record.update(bundle_version=version, version=version)
            record["tool_manifests"] = hashes(record["tool_manifests"])
            record["skill_files"] = hashes(record["skill_files"])
        record["files"] = hashes(record["files"], path.rpartition("/")[0]+"/")
        write(path, record)
    original.update(release_id=release, core_version=core_version, files=hashes(files))
    write(MANIFEST, original)
    result = verify(ROOT)
    if old != new and (ROOT / old).exists():
        old_file = ROOT / old
        if old_file.resolve().parent != ROOT/"TOOLS/bemarkdown/dist" or digest(read_file(ROOT, old)) != original_wheel_hash:
            raise ValueError("Invalid retired wheel location")
        old_file.unlink()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    print(json.dumps(refresh(parser.parse_args().release)))
