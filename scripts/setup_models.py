"""Download selected, revision-pinned optional models and check every file."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "MODELS/upstream-models.json"


def verify(path, expected):
    if not path.is_file() or path.stat().st_size != expected["bytes"]:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected["sha256"]


def install(model, destination):
    target = (destination / model["id"]).resolve()
    if target.parent != destination:
        raise ValueError("Invalid model destination")
    source = f"https://huggingface.co/{model['upstream']}/resolve/{model['revision']}/"
    for record in model["files"]:
        rel = PurePosixPath(record["path"])
        path = (target / rel.as_posix()).resolve()
        if rel.is_absolute() or ".." in rel.parts or not path.is_relative_to(target):
            raise ValueError("Invalid model file path")
        if verify(path, record):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as transfer:
            temporary = Path(transfer.name)
            try:
                digest = hashlib.sha256()
                size = 0
                with urlopen(source + quote(rel.as_posix()), timeout=90) as response:
                    while block := response.read(1024**2):
                        size += len(block)
                        if size > record["bytes"]:
                            raise ValueError(f"File exceeds expected size: {rel}")
                        transfer.write(block)
                        digest.update(block)
                if size != record["bytes"] or digest.hexdigest() != record["sha256"]:
                    raise ValueError(f"Model fingerprint mismatch: {rel}")
                transfer.close()
                temporary.replace(path)
            finally:
                transfer.close()
                temporary.unlink(missing_ok=True)
    if model["id"] == "Qwen3-Embedding-4B":
        manifest = ROOT / "MODELS/manifests/Qwen3-Embedding-4B.json"
        with NamedTemporaryFile(dir=target, delete=False) as receipt:
            temp = Path(receipt.name)
            receipt.write(manifest.read_bytes())
        try:
            temp.replace(target / "MODEL_MANIFEST.json")
        finally:
            temp.unlink(missing_ok=True)
    print(f"{model['id']}: {len(model['files'])} files verified in {target}")


def main():
    models = {v["id"]:v for v in json.loads(CATALOG.read_bytes())["models"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", nargs="*", choices=(*models, "all"))
    parser.add_argument("--destination", type=Path, default=ROOT / "MODELS")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if args.list:
        for key, model in models.items():
            print(key, model["upstream"], model["revision"], sum(f["bytes"] for f in model["files"]))
        return
    if not args.model:
        parser.error("Choose a model or use --list")
    for name in models if "all" in args.model else dict.fromkeys(args.model):
        install(models[name], args.destination.resolve())


if __name__ == "__main__":
    main()

