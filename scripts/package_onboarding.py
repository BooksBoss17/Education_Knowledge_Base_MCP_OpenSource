"""Build the offline Windows first-connection release asset from verified sources."""
import argparse
import hashlib
import json
from pathlib import Path
import urllib.request
import zipfile
import os
import tempfile

from verify_release import verify

ROOT = Path(__file__).resolve().parents[1]
NAME = "EducationKnowledgeBase-Connect-Windows-x64.zip"
PACKAGES = {
    "python-3.13.11-embed-amd64.zip": ("https://www.python.org/ftp/python/3.13.11/python-3.13.11-embed-amd64.zip", "1ec066fb61ba5e8c73e29e048cd07c26850f74585e3a116005135b31b8004890"),
    "pyyaml-6.0.3-cp313-cp313-win_amd64.whl": ("https://files.pythonhosted.org/packages/97/c9/39d5b874e8b28845e4ec2202b5da735d0199dbe5b8fb85f91398814a9a46/pyyaml-6.0.3-cp313-cp313-win_amd64.whl","79005a0d97d5ddabfeeea4cf676af11e647e41d81c9a7722a193022accdb6b7c")
}


def build(out, cache=None, *, strict_git=False):
    _, member, binary = verify(ROOT, strict_git=strict_git, building=True)
    release = json.loads((ROOT / "RELEASE_MANIFEST.json").read_bytes())
    inventory = release["files"]
    wheel = Path(member).name
    out = Path(out).resolve()
    if out.is_relative_to(ROOT / "SOURCE") or out.is_relative_to(ROOT / "TOOLS"):
        raise ValueError("Choose an output directory outside SOURCE and TOOLS")
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        folder = Path(scratch)
        target = folder / NAME
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            def add(name, data):
                entry = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
            for name in sorted([*inventory, "RELEASE_MANIFEST.json"]):
                data = binary if name == member else (ROOT / name).read_bytes()
                if name in inventory and hashlib.sha256(data).hexdigest() != inventory[name]:
                    raise ValueError("Release input changed during build: " + name)
                add(name, data)
            for name, (url, expected) in PACKAGES.items():
                if cache:
                    data = (cache / name).read_bytes()
                else:
                    with urllib.request.urlopen(url, timeout=120) as response:
                        data = response.read()
                if hashlib.sha256(data).hexdigest() != expected:
                    raise ValueError("Package checksum mismatch: " + name)
                add("packages/" + name, data)
        with zipfile.ZipFile(target) as archive:
            if archive.testzip() is not None or archive.read(member) != binary:
                raise ValueError("Connection bundle verification failed")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        (folder / wheel).write_bytes(binary)
        (folder / (NAME + ".sha256")).write_bytes(f"{digest}  {NAME}\n".encode("ascii"))
        assets = [wheel, NAME, NAME + ".sha256"]
        sums = "".join(hashlib.sha256((folder / n).read_bytes()).hexdigest() + "  " + n + "\n" for n in assets)
        (folder / "SHA256SUMS.txt").write_bytes(sums.encode("ascii"))
        for name in [*assets, "SHA256SUMS.txt"]:
            os.replace(folder / name, out / name)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--package-cache", type=Path)
    parser.add_argument("--strict-git", action="store_true", help="Check the full Git release inventory")
    args = parser.parse_args()
    print(build(args.output, args.package_cache, strict_git=args.strict_git))
