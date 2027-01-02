"""Verify the four release files, then install and test the exact connection ZIP in isolation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from build_core import ROOT
from package_onboarding import NAME, PACKAGES
from verify_release import MANIFEST, digest, verify


def check_assets(folder):
    info, wheel, generated = verify(ROOT, building=True)
    whl = Path(wheel).name
    names = [whl, NAME, NAME + ".sha256"]
    if {p.name for p in folder.iterdir()} != set(names) | {"SHA256SUMS.txt"}:
        raise ValueError("Expected exactly the wheel, connection ZIP and their checksum files")
    hashes = {name: digest((folder / name).read_bytes()) for name in names}
    if (folder / "SHA256SUMS.txt").read_bytes() != "".join(
            f"{value}  {name}\n" for name, value in hashes.items()).encode("ascii"):
        raise ValueError("Release checksum inventory mismatch")
    if (folder / names[2]).read_bytes() != f"{hashes[NAME]}  {NAME}\n".encode("ascii"):
        raise ValueError("Connection ZIP checksum mismatch")
    if hashes[whl] != info["sha256"]:
        raise ValueError("Release wheel is not the one built from this source")
    manifest = (ROOT / MANIFEST).read_bytes()
    members = json.loads(manifest)["files"].copy()
    members[MANIFEST] = digest(manifest)
    members.update({"packages/" + n: expected for n, (_, expected) in PACKAGES.items()})
    with zipfile.ZipFile(folder / NAME) as package:
        if sorted(package.namelist()) != sorted(members):
            raise ValueError("Missing, additional or duplicated ZIP member")
        for name, expected in members.items():
            if digest(package.read(name)) != expected:
                raise ValueError("ZIP member mismatch: " + name)
        if package.read(wheel) != generated:
            raise ValueError("Embedded wheel changed")
    return {**info, "zip_members": len(members), "zip_sha256": hashes[NAME]}


def check_extract_paths(root, members):
    # Windows may expose TEMP through an 8.3 alias. Compare canonical paths on both sides.
    base = root.resolve(strict=True)
    for name in members:
        if (not name or "\\" in name or any(p in ("", ".", "..") or ":" in p for p in name.split("/"))
                or not (base / name).resolve().is_relative_to(base)):
            raise ValueError("Unsafe ZIP member: " + name)
    return base


def install_test(folder, dependency_runtime=None):
    if sys.version_info[:2] != (3, 11) or os.name != "nt":
        raise RuntimeError("Run the installation check on Windows with CPython 3.11")
    with tempfile.TemporaryDirectory(prefix="ekb-") as scratch:
        root = Path(scratch) / "app"
        root.mkdir()
        with zipfile.ZipFile(folder / NAME) as package:
            root = check_extract_paths(root, package.namelist())
            package.extractall(root)
        env = dict(os.environ, EKB_RUN_MANAGER_HOME=str(root.parent/"jobs"), PYTHONDONTWRITEBYTECODE="1",
                   EDUKB_TEST_BUNDLE=str(folder/NAME), BEMARKDOWN_GATEWAY_TOKEN="ci-fixture-token-not-a-secret",
                   PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONUTF8="1", HF_HUB_OFFLINE="1")
        # Keep temp paths short. Test data, client configuration and queues stay inside the disposable area.
        for key in ("PYTHONPATH", "PYTHONHOME", "EKB_MANAGED_JOB_ID"):
            env.pop(key, None)
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            dest = root.parent/key[:2]
            dest.mkdir(exist_ok=True)
            env[key] = str(dest)
        env["TMP"] = env["TEMP"] = str(root.parent)
        def run(*cmd):
            subprocess.run(cmd, env=env, cwd=root, check=True, timeout=900)
        reuse = ["--dependency-runtime", str(dependency_runtime.resolve())] if dependency_runtime else []
        run(sys.executable, "-B", "scripts/setup.py", "--api-config", "config/model-api.example.json",
            "--workspace", root.parent/"work", *reuse)
        receipt = json.loads((root/".local/runtime-selection.json").read_bytes())
        python = (root / receipt["python"]).resolve(strict=True)
        if not python.is_relative_to(root):
            raise ValueError("Expected an isolated interpreter")
        if not reuse:
            run(python, "-m", "pip", "install", "pytest>=8,<10", "PyYAML==6.0.3", "python-docx==1.2.0")
            run(python, "-m", "pip", "check")
        run(python, "-B", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider")
        run(python, "-B", "tests/managed_smoke.py")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--assets", type=Path, required=True)
    cli.add_argument("--install-test", action="store_true")
    cli.add_argument("--dependency-runtime", type=Path, help="Optional prepared, test-capable CPython 3.11 runtime")
    args = cli.parse_args()
    assets = args.assets.resolve(strict=True)
    summary = check_assets(assets)
    if args.install_test:
        install_test(assets, args.dependency_runtime)
    print(json.dumps({**summary, "installation_tested": args.install_test}))
