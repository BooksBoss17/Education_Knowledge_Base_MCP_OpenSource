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
BEMARKDOWN_MODELS = ("PP-DocLayoutV3", "Xiaomi-OCR-0", "ovisocr3")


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

    def model_name(value):
        # Python 3.11 validates an empty nargs="*" list against choices, even for --list.
        if value not in models and value not in ("bemarkdown", "all"):
            raise argparse.ArgumentTypeError(f"Unknown model: {value}. Use --list.")
        return value

    parser.add_argument("model", nargs="*", type=model_name, metavar="MODEL",
                        help="Model ID, bemarkdown (layout, formula, table and text), or all")
    parser.add_argument("--destination", type=Path, default=ROOT / "MODELS")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()
    if not args.model and not args.list:
        parser.error("Choose a model or use --list")
    selected = {}
    for key in args.model or ["all"]:
        if key == "all":
            names = models
        elif key == "bemarkdown":
            names = BEMARKDOWN_MODELS
        else:
            names = (key,)
        for name in names:
            if name not in models:
                parser.error(f"Missing model in catalog: {name}")
            selected[name] = models[name]
    for key, model in selected.items():
        if args.list:
            print(key, model["upstream"], model["revision"], sum(f["bytes"] for f in model["files"]))
        else:
            install(model, args.destination.resolve())


if __name__ == "__main__":
    main()

