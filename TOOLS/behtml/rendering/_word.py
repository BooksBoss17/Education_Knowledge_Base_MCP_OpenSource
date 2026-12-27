"""Private-profile, no-UI Word conversion. Never create or attach to COM Office."""
import hashlib
import copy
import json
from pathlib import Path

from ._common import MAX_WORD, MIB, RenderError, env_for, local, remaining, require
from ._prepare import prepare_doc, prepare_docx
from ._windows import run

_PROFILE = {
    "Common/Security/Scripting": {
        "DisableMacrosExecution": True, "MacroSecurityLevel": 3, "DisableActiveContent": True,
        "BlockUntrustedRefererLinks": True, "DisablePythonRuntime": True, "DisableOLEAutomation": True,
    },
    "Writer/Content/Update": {"Link": 2, "Field": False, "Chart": False},
    "Calc/Content/Update": {"Link": 2},
    "Jobs/Jobs/org.openoffice.Office.Jobs:Job['UpdateCheck']/Arguments": {"AutoCheckEnabled": False, "AutoDownloadEnabled": False},
    "Common/Misc": {"UseOpenCL": False},
}
_PDF = {"UseLosslessCompression": True, "ReduceImageResolution": False, "ExportNotes": False,
        "ExportNotesPages": False, "ExportFormFields": False, "ExportBookmarks": True,
        "ExportLinksRelativeFsys": False, "IsAddStream": False, "UseTaggedPDF": True}


def _profile(folder, *, native_math=False):
    user = folder / "user"
    user.mkdir(parents=True)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
             'xmlns:xs="http://www.w3.org/2001/XMLSchema">']
    profile = copy.deepcopy(_PROFILE)
    if native_math:
        # Writer creates an internal Math object from OMML. The generic active
        # content switch suppresses its rendering. Only permit Math after the
        # OOXML pass has removed OLE payloads, DDE fields, links and scripts.
        profile["Common/Security/Scripting"]["DisableActiveContent"] = False
    for path, props in profile.items():
        typed = ' oor:type="xs:boolean"' if path.startswith("Jobs/") else ""
        for key, value in props.items():
            lines.append(f'<item oor:path="/org.openoffice.Office.{path}">'
                         f'<prop oor:name="{key}" oor:op="fuse"{typed}><value>{str(value).lower()}'
                         '</value></prop></item>')
    lines.append("</oor:items>")
    xml = "\n".join(lines).encode("utf-8")
    (user / "registrymodifications.xcu").write_bytes(xml)
    return hashlib.sha256(xml).hexdigest()


def _office(exe, root, staged, deadline, format_spec, *, native_math=False, budget=2):
    profile = root / "profile"
    cfg = _profile(profile, native_math=native_math)
    env = env_for(root)
    env.update(SAL_DISABLE_OPENCL="1", SAL_DISABLESKIA="1", SAL_DISABLE_CRASHREPORT="1",
               SAL_DISABLE_SYNCHRONOUS_PRINTER_DETECTION="1",
               SAL_USE_VCLPLUGIN="svp", OOO_DISABLE_RECOVERY="1",
               OOO_DISABLE_JAVA="1", SAL_NOOPENGL="1", OMP_NUM_THREADS="1")
    extensions = root / "extensions"
    extensions.mkdir()
    cmd = [str(exe), "-env:BUNDLED_EXTENSIONS=" + extensions.as_uri(),
           "-env:UNO_SHARED_PACKAGES=" + extensions.as_uri(), "-env:UserInstallation=" + profile.as_uri(),
           "--headless", "--invisible", "--nologo", "--nodefault",
           "--norestore", "--nofirststartwizard", "--convert-to", format_spec,
           "--outdir", str(root), str(staged)]
    remaining(deadline)
    status, peak = run(cmd, root, env, deadline, max_processes=2, budget=budget)
    metrics = dict(office_exit=status, office_peak_commit_bytes=peak, budget_gib=budget)
    # The internal compatibility test also asks Writer for a Word 97 fixture.
    extension = format_spec.partition(":")[0]
    require(extension in ("doc", "pdf"), "office")
    produced = root / (staged.stem + "." + extension)
    if status != 0 or not produced.is_file():
        exc=RenderError("office")
        exc.metrics=metrics
        raise exc
    return cfg, metrics


def convert(source, exe, deadline, budget=2):
    root = Path.cwd() / "office"
    root.mkdir()
    ext = source.suffix.lower()
    require(ext in (".doc", ".docx"), "bad_word")
    staged = root / ("preview" + ext)
    raw = Path("original")
    h = hashlib.sha256()
    with source.open("rb") as inp, raw.open("xb") as out:
        while chunk := inp.read(MIB):
            require(out.tell() + len(chunk) <= MAX_WORD, "limit")
            h.update(chunk)
            out.write(chunk)
    with raw.open("rb") as f:
        header = f.read(8)
    if ext == ".docx":
        require(header.startswith(b"PK\x03\x04"), "bad_word")
        warnings, native_math = prepare_docx(raw, staged)
    else:
        require(header == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "bad_word")
        warnings, native_math = prepare_doc(raw)
        raw.rename(staged)
    opts = {k: {"type": "boolean", "value": str(v).lower()} for k, v in _PDF.items()}
    spec = "pdf:writer_pdf_Export:" + json.dumps(opts, separators=(",", ":"))
    cfg, metrics = _office(exe, root, staged, deadline, spec, native_math=native_math,budget=budget)
    require((root / "preview.pdf").is_file(), "office")
    local(root / "preview.pdf").rename("preview.pdf")
    return {**metrics, "engine": "libreoffice", "warnings": warnings,
            "source_sha256": h.hexdigest(), "profile_sha256": cfg}
