"""Preview complete lessons, bind review decisions, and publish an immutable package."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import sys
# Isolated -I execution does not put the script directory on sys.path.
sys.path.insert(0,str(Path(__file__).resolve().parent))
try:
    from lesson_docx import read_lesson
finally:
    sys.path.pop(0)

CATEGORY = "LESSON_PLANS"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()


def checked(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"Redirected path: {path}")
    return path


def inventory(root):
    checked(root)
    result = {}
    for path in sorted(root.rglob("*")):
        checked(path)
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path)
    return result


def slug(title):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:64].rstrip(" .")
    return text or "教案"


def put_directory(candidate, target):
    if not target.exists():
        try:
            candidate.rename(target)
            return
        except OSError:
            if not target.exists():
                raise
    if inventory(target) != inventory(candidate):
        raise ValueError(f"Existing package differs: {target}")


def validate_review(review, preview, required):
    if review.get("preview_sha256") != preview:
        raise ValueError("Review is for a different preview")
    notes = review.get("notes")
    if not isinstance(notes, dict) or set(notes) != set(required):
        raise ValueError("Review must cover every source block")
    if any(not isinstance(note, str) or not note.strip() for note in notes.values()):
        raise ValueError("Missing source review notes")
    if review.get("unresolved") != []:
        raise ValueError("Unresolved review items remain")
    return {
        "preview_sha256": preview,
        "notes": {k: notes[k] for k in required},
        "unresolved": [],
    }


def process(source, workspace, review_path=None, edits_path=None):
    workspace = workspace.resolve(strict=True)
    source = source.resolve(strict=True)
    if source.suffix.lower() != ".docx":
        raise ValueError("Native lesson import requires DOCX")
    scratch = checked(workspace / "tmp" / "lesson-plan-import")
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        work = Path(temp)
        original = work / "input.docx"
        shutil.copyfile(source, original)
        source_hash = sha(original)
        if sha(source) != source_hash:
            raise ValueError("Source changed during preparation")
        package = work / "lesson"
        package.mkdir()
        amendments = {}
        if edits_path is not None:
            amendments = json.loads(edits_path.read_text("utf-8-sig"))
            if amendments.get("source_sha256") != source_hash or not isinstance(
                amendments.get("paragraphs"), dict
            ):
                raise ValueError("Corrections must be bound to this source")
        document, trace = read_lesson(
            original, package, work, amendments.get("paragraphs", {})
        )
        (package / "教案.md").write_bytes(document.encode())
        chapter = re.match(r"^\s*(\d+(?:\.\d+)+)", trace["title"])
        filename_chapter = re.match(r"^\s*(\d+(?:\.\d+)+)", source.stem)
        conflict = bool(
            chapter and filename_chapter and chapter[1] != filename_chapter[1]
        )
        required = list(
            dict.fromkeys(
                p["anchor"].rsplit("-p", 1)[0].rsplit("-c", 1)[0]
                if p["anchor"].startswith("t")
                else p["anchor"]
                for p in trace["paragraphs"]
            )
        )
        for margin in trace["page_margins"]:
            required.append(margin)
        if conflict:
            required.append("chapter-discrepancy")
        backup_relative = Path("Original_Backup") / CATEGORY / source_hash / source.name
        manifest = dict(
            schema="lesson-plan-import-v1",
            source_name=source.name,
            source_sha256=source_hash,
            original_backup=backup_relative.as_posix(),
            filename_chapter=filename_chapter[1] if filename_chapter else None,
            body_chapter=chapter[1] if chapter else None,
            chapter_discrepancy=conflict,
            required_review=required,
            files=inventory(package),
            **trace,
        )
        manifest_path = package / "manifest.json"
        manifest_path.write_bytes(encoded(manifest))
        token = sha(manifest_path)
        preview = checked(scratch / "previews" / token)
        if review_path is None:
            preview.parent.mkdir(exist_ok=True)
            put_directory(package, preview)
            return dict(
                preview_sha256=token,
                preview=str(preview),
                stages=len(trace["stages"]),
                images=len(trace["images"]),
                formulas=len(trace["formulas"]),
                chapter_discrepancy=conflict,
            )
        if not preview.is_dir() or inventory(preview) != inventory(package):
            raise ValueError("Create and verify the current preview before publishing")
        manifest["review"] = validate_review(
            json.loads(review_path.read_text("utf-8-sig")), token, required
        )
        manifest_path.write_bytes(encoded(manifest))
        category = checked(workspace / "KNOWLEDGE_BASE" / CATEGORY)
        category.mkdir(parents=True, exist_ok=True)
        target = checked(category / (slug(trace["title"]) + "--" + source_hash[:16]))
        backup = checked(workspace / backup_relative)
        if target.exists():
            existing = inventory(target)
            if existing != inventory(package):
                raise ValueError(f"Existing lesson or review differs: {target}")
        backup.parent.mkdir(parents=True, exist_ok=True)
        # Install only complete bytes. A retry can finish a publication interrupted after backup.
        try:
            os.link(original, backup)
        except FileExistsError:
            pass
        if sha(backup) != source_hash:
            raise ValueError("Original backup differs")
        put_directory(package, target)
        return dict(
            preview_sha256=token,
            published=str(target),
            manifest_sha256=sha(target / "manifest.json"),
            original_backup=str(backup),
        )


def index(workspace):
    category = checked(workspace.resolve(strict=True) / "KNOWLEDGE_BASE" / CATEGORY)
    entries = []
    for path in sorted(category.glob("*/manifest.json")):
        value = json.loads(checked(path).read_bytes())
        if value.get("schema") == "lesson-plan-import-v1":
            entries.append(
                dict(
                    title=value["title"],
                    source_sha256=value["source_sha256"],
                    source_name=value["source_name"],
                    body_chapter=value["body_chapter"],
                    filename_chapter=value["filename_chapter"],
                    chapter_discrepancy=value["chapter_discrepancy"],
                    document=(path.parent / "教案.md").relative_to(category).as_posix(),
                    stages=[
                        {k: s[k] for k in ("id", "title")} for s in value["stages"]
                    ],
                )
            )
    return entries


def preview_handoff(workspace,receipt):
    """Independent post-publication handoff; missing optional host never rolls back content."""
    import sys
    path=Path(__file__).resolve().parents[3]
    roots=(path/"TOOLS",path.parent/"behtml")
    package=next((r for r in roots if (r/"behtml/jobs.py").is_file()),None)
    if not package or not (path/"TOOLS/runtime_manager/bootstrap.py").is_file():
        return {"state":"needs_reconcile","reason":"未连接受管预览宿主"}
    sys.path.insert(0,str(package))
    try:
        from behtml.jobs import handoff
        return handoff(Path(workspace),"lesson-plan-import",receipt)
    except Exception:
        return {"state":"needs_reconcile","reason":"预览暂时不可用，内容已发布"}
    finally:
        sys.path.remove(str(package))


def index_handoff(workspace, receipt):
    import os
    import sys
    here=Path(__file__).resolve()
    locations=[here.parents[3]/"TOOLS/education_mcp",here.parents[4]/"education_mcp"]
    if os.environ.get("EKB_MCP_ROOT"):
        locations.insert(0,Path(os.environ["EKB_MCP_ROOT"])/"TOOLS/education_mcp")
    for location in locations:
        if (location/"index_maintenance.py").is_file():
            sys.path.insert(0,str(location))
            from index_maintenance import handoff
            return handoff(workspace,["lesson_plans"],receipt,defer=os.environ.get("EKB_DEFER_INDEX")=="1")
    return {"state":"needs_sync","scope":["lesson_plans"],"detail":"Use knowledge_index sync in the installed MCP."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "publish", "index"))
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--edits", type=Path, help="Source-bound paragraph corrections")
    args = parser.parse_args()
    if (
        (args.action == "index" and args.edits is not None)
        or (args.action != "index") != (args.source is not None)
        or (args.action == "publish") != (args.review is not None)
    ):
        parser.error(
            "preview needs --source; publish needs --source and --review; index takes only --workspace"
        )
    value = (
        index(args.workspace)
        if args.action == "index"
        else process(args.source, args.workspace, args.review, args.edits)
    )
    if args.action=="publish":
        value["index_handoff"]=index_handoff(args.workspace,dict(value))
        value["preview_handoff"]=preview_handoff(args.workspace,value)
    print(json.dumps(value, ensure_ascii=False))
