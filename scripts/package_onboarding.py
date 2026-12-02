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


def build(out, cache=None):
    verify(ROOT)
    names = json.loads((ROOT/"RELEASE_MANIFEST.json").read_bytes())["files"]
    out.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        target=Path(scratch)/NAME
        with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_DEFLATED) as archive:
            def add(name,data):
                entry=zipfile.ZipInfo(name,(2020,1,1,0,0,0))
                archive.writestr(entry,data,compress_type=zipfile.ZIP_DEFLATED)
            for name in sorted([*names,"RELEASE_MANIFEST.json"]):
                add(name,(ROOT/name).read_bytes())
            for name,(url,expected) in PACKAGES.items():
                if cache:
                    data=(cache/name).read_bytes()
                else:
                    with urllib.request.urlopen(url,timeout=120) as response:data=response.read()
                if hashlib.sha256(data).hexdigest()!=expected:raise ValueError("Package checksum mismatch: "+name)
                add("packages/"+name,data)
        digest=hashlib.sha256(target.read_bytes()).hexdigest()
        os.replace(target,out/NAME)
        (out/(NAME+".sha256")).write_text(digest+"  "+NAME+"\n",encoding="ascii")
    return digest


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--package-cache",type=Path)
    args=p.parse_args()
    print(build(args.output,args.package_cache))
