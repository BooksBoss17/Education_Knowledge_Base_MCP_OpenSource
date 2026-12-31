"""Download selected, revision-pinned optional models and check every file."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from urllib.request import Request, urlopen
from http.client import HTTPException
import os
import shutil
import sys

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


def _model_path(base, relative):
    """Only regular files in our managed tree. Do not follow directory junctions."""
    path = base
    for component in relative.parts:
        if component in ("", ".", "..") or "\\" in component or ":" in component:
            raise ValueError("Invalid model path")
        path = path / component
        if path.is_symlink() or (os.path.lexists(path) and
                getattr(path.lstat(), "st_file_attributes", 0) & 1024):
            raise ValueError("Linked model path")
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("Invalid model path")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("Unexpected model entry")
    return path


def _fetch_managed(url, path, record):
    """Keep partial transfers only in the installer's versioned cache, under its lock."""
    part = path.with_name(path.name + ".part")
    expected = record["bytes"]
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(part):
        if part.is_symlink() or getattr(part.lstat(), "st_file_attributes", 0) & 1024:
            raise ValueError("Linked partial download")
        if not part.is_file() or part.stat().st_nlink != 1:
            raise ValueError("Invalid partial download")
        if verify(part, record):
            part.replace(path)
            return
        if part.stat().st_size >= expected:
            part.unlink()
    offset = part.stat().st_size if part.exists() else 0
    request = Request(url, headers={"Range": f"bytes={offset}-"}) if offset else url
    with urlopen(request, timeout=90) as response:
        if response.status == 206:
            if response.headers.get("Content-Range") != f"bytes {offset}-{expected-1}/{expected}":
                raise ValueError("Unexpected range")
        elif response.status == 200:
            offset = 0
        else:
            raise ValueError("Unexpected response")
        size = offset
        with part.open("ab" if offset else "wb") as output:
            while block := response.read(1024**2):
                size += len(block)
                if size > expected:
                    raise ValueError("File size mismatch")
                output.write(block)
    if size != expected:
        raise OSError("Incomplete download")
    if not verify(part, record):
        part.unlink()
        raise ValueError("Model fingerprint mismatch")
    part.replace(path)


def prepare_recommended(base, *, human=False):
    """Called after registration, while Connect.ps1 holds the installation lock."""
    state = {"status": "pending", "verified_files": 0, "downloaded_files": 0}
    try:
        catalog = {m["id"]: m for m in json.loads(CATALOG.read_bytes())["models"]}
        models = [catalog[key] for key in BEMARKDOWN_MODELS]
        stamp = hashlib.sha256(json.dumps(models, sort_keys=True).encode()).hexdigest()[:16]
        folder = Path("models") / stamp
        root = base / folder
        config = _model_path(base, folder / "local-model-server.json")
        template = json.loads((ROOT / "config/local-model-server.example.json").read_bytes())
        for role in template["roles"].values():
            name = Path(role["model_root"]).name
            if name not in BEMARKDOWN_MODELS:
                raise ValueError("Unknown model in template")
            role["model_root"] = str(root / name)
        state.update(directory=str(root), models=list(BEMARKDOWN_MODELS),
                     total_files=sum(len(m["files"]) for m in models),
                     total_bytes=sum(f["bytes"] for m in models for f in m["files"]))
        pending = []
        for model in models:
            prefix = f"https://huggingface.co/{model['upstream']}/resolve/{model['revision']}/"
            for record in model["files"]:
                rel = PurePosixPath(record["path"])
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError("Invalid model path")
                path = _model_path(base, folder / model["id"] / rel)
                if verify(path, record):
                    state["verified_files"] += 1
                else:
                    pending.append((prefix + quote(rel.as_posix()), path, record, model["id"]))
        needed = sum(item[2]["bytes"] for item in pending)
        if needed and shutil.disk_usage(base).free < needed + 64 * 1024**2:
            return dict(state, reason="disk_space", required_bytes=needed,
                        message="模型空间不足。保留已有文件，释放空间后再连接。")
        for url, path, record, name in pending:
            state["current_model"] = name
            if human:
                print(f"BeMarkdown {name}  {state['verified_files'] + 1}/{state['total_files']}",
                      file=sys.stderr, flush=True)
            _fetch_managed(url, path, record)
            state["downloaded_files"] += 1
            state["verified_files"] += 1
        state.pop("current_model", None)
        if not config.exists():
            with config.open("x", encoding="utf8") as output:
                json.dump(template, output, ensure_ascii=False, indent=2)
        if json.loads(config.read_bytes()) != template:
            return dict(state, reason="existing_config", message="模型已校验，保留已有配置，请核对路径。")
        return dict(state, status="verified", config=str(config),
                    message="三款推荐模型已校验。扫描识别还需完整推理环境和例页验证。")
    except (OSError, HTTPException) as exc:
        return dict(state, reason="transfer_or_storage", error=type(exc).__name__,
                    message="模型下载未完成。检查网络或磁盘后再连接，已校验的文件会复用。")
    except (ValueError, KeyError, RuntimeError) as exc:
        return dict(state, reason="validation", error=type(exc).__name__,
                    message="模型路径、配置或校验异常。保留现有连接，请核对后重试。")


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

