"""CPU-only original image reads for task-scoped review."""
import argparse
import json
from pathlib import Path
import runpy
import sys


def memory_requirement(source, options):
    """Estimate the decoded image, PNG encoding and JSON/base64 copies."""
    from PIL import Image
    from zipfile import ZipFile
    from math import ceil
    extra_bytes = 0
    if source.suffix.lower() == ".pdf":
        import fitz
        with fitz.open(source) as doc:
            page = options.get("page", 1)
            if type(page) is not int or not 1 <= page <= len(doc):
                raise ValueError("PDF page is outside source page tree")
            rect = doc[page - 1].rect
            dpi = options.get("dpi", 144)
            if dpi not in (144, 216, 288):
                raise ValueError("Unsupported render resolution")
            width, height = ceil(rect.width * dpi / 72), ceil(rect.height * dpi / 72)
            region = options.get("region")
            if region is not None:
                if not (len(region) == 4 and 0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1):
                    raise ValueError("Invalid source region")
                width = ceil(width * (region[2] - region[0])) + 2
                height = ceil(height * (region[3] - region[1])) + 2
    elif source.suffix.lower() == ".docx":
        with ZipFile(source) as archive:
            name = options.get("image_name") or ""
            if (not isinstance(name, str) or not name.startswith("word/media/")
                    or name.endswith("/") or name not in archive.namelist()):
                raise ValueError("Expected embedded Word image")
            extra_bytes = archive.getinfo(name).file_size
            with archive.open(name) as member, Image.open(member) as image:
                width, height = image.size
    else:
        with Image.open(source) as image:
            width, height = image.size
    peak = 160 * 1024**2 + extra_bytes + width * height * 24
    return {"extra_private_bytes": peak, "extra_physical_bytes": peak, "extra_gpu_mib": 0}


def read_in_queue(service, arguments):
    options = dict(arguments)
    source_job = options.pop("job_id")
    state = service.state(source_job)
    source = Path(state["source"]).resolve(strict=True)
    if not any(source.is_relative_to(root) for root in service.allowed):
        raise ValueError("Original input is outside configured input roots")
    service.validate_source_location(source, options["kind"], options.get("page", 1), options.get("image_name"))
    requirement = memory_requirement(source, options)
    bridge = runpy.run_path(str(Path(__file__).with_name("managed_bridge.py")))
    manager = bridge["bootstrap"](service)["existing_client"](service.mcp_root)
    job = manager.submit("education-source-image", service.workspace,
        {"source": str(source), "source_sha256": state["source_sha256"],
         "source_job": source_job, "view": options},
        requirement=requirement, task_run_id=service._task_run.get())
    while job["state"] in {"QUEUED", "WAITING_RESOURCES", "STARTING", "RUNNING", "CANCEL_REQUESTED"}:
        if service.closing.wait(0.25):
            raise RuntimeError("Review connection closed; managed job " + job["job_id"])
        job = manager.status(job["job_id"], workspace=service.workspace)
    if job["state"] != "SUCCEEDED":
        raise RuntimeError(f"Source image job {job['job_id']}: {job['state']} {job.get('error')}")
    return json.loads((Path(job["job_folder"]) / "source-image.json").read_bytes())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manager-job-id", required=True)
    parser.add_argument("--manager-request", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    helpers = runpy.run_path(str(root / "TOOLS/runtime_manager/bootstrap.py"))
    owner = helpers["trusted_context"](root)
    if not owner or owner["job_id"] != args.manager_job_id:
        raise ValueError("Source reader requires an owned worker")
    folder = Path(owner["home"]) / "jobs" / args.manager_job_id
    if args.manager_request.resolve(strict=True) != (folder / "request.json").resolve(strict=True):
        raise ValueError("Invalid managed request path")
    request = json.loads(args.manager_request.read_bytes())
    payload = request["payload"]
    if request["job_id"] != args.manager_job_id or payload["view"].get("kind") != "image":
        raise ValueError("Invalid managed image request")
    # Reuse the installed reader and its source hash, path and page checks.
    server = runpy.run_path(str(Path(__file__).with_name("server.py")))
    service = server["Service"](root, request["workspace"], sys.executable, [Path(payload["source"])])
    try:
        state = service.state(payload["source_job"])
        if (Path(state["source"]).resolve() != Path(payload["source"]) or
                state["source_sha256"] != payload["source_sha256"]):
            raise ValueError("Source job does not match submission")
        result = service.source(job_id=payload["source_job"], **payload["view"])
        server["atomic_json"](folder / "source-image.json", result)
    finally:
        service.close()


if __name__ == "__main__":
    main()
