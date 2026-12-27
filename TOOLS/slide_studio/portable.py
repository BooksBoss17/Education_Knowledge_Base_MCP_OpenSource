"""Read native PowerPoint files, optional WPS layers, legacy packages and Keye HTML."""

import base64
from contextlib import nullcontext
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import struct
import sys
import subprocess
import tempfile
import threading

from deck import add_element, asset_ids, blank, check, element, slide, valid_path, validate
from ppt_fonts import font_css
from motion import NATIVE_EFFECT, NATIVE_TRANSITION, player_script
import component_resources as libraries

ROOT = Path(__file__).resolve().parent


class PackageReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_data = False
        self.has_package = False
        self.has_markup = False
        self.in_title = False
        self.title = ""
        self.numbered_image = False
        self.templates = 0
        self.text = []
        self.articles = []
        self.part = ""
        self.article = False

    def handle_starttag(self, tag, attrs):
        self.has_markup = True
        if tag == "template":
            self.templates += 1
        if tag == "title" and not self.title:
            self.in_title = True
        if tag == "img" and re.fullmatch(r"(?:\./)?images/[0-9]{3,}\.png",dict(attrs).get("src") or "",re.I):
            self.numbered_image = True
        if tag == "script" and dict(attrs).get("id") == "classpage-data":
            self.has_package = True
            self.in_data = True
        if tag == "article":
            self.article = True
            self.articles.append({"h2": "", "pre": ""})
        elif self.article and tag in {"h2", "pre"}:
            self.articles[-1]["has_"+tag] = True
            self.part = tag

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag == "script":
            self.in_data = False
        if tag == "article":
            self.article = False
        if tag == self.part:
            self.part = ""

    def handle_data(self, text):
        if self.in_title:
            self.title = (self.title + text)[:500]
        if self.in_data:
            self.text.append(text)
        if self.article and self.part:
            self.articles[-1][self.part] += text


def source_fingerprint(name, digests):
    identity = [Path(name).name.casefold(), *digests]
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def decode_assets(assets):
    for key, url in assets.items():
        head, b64 = url.split(",", 1)
        check(head.startswith("data:") and head.endswith(";base64"), "素材编码无效")
        data = base64.b64decode(b64, validate=True)
        check(hashlib.sha256(data).hexdigest() == key, "素材校验失败")
        yield head[5:-7], data


def install_document(store, load, working_file, fingerprint):
    # Assets, document and working-file binding must all roll back together.
    with store.db() as db:
        if hasattr(store, "prepare_write"):
            store.prepare_write()
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        deck = load(db)
        if working_file:
            from save_as import open_working_file
            return open_working_file(store, deck, *working_file, fingerprint, connection=db)
        return store.create(deck, fingerprint, connection=db)


def read_html(store, html, name, images=None, *, reopen=False, working_file=None):
    p = PackageReader()
    p.feed(html)
    p.close()
    if working_file and not p.has_package:
        with store.db() as db:
            check(not db.execute("SELECT 1 FROM working_files WHERE path=? COLLATE NOCASE",
                                 (str(working_file[0]),)).fetchone(), "原文件已被替换为其他格式")
    legacy = bool(p.articles and all(a.get("has_h2") and a.get("has_pre") for a in p.articles))
    if isinstance(images, Path):
        legacy = legacy and (p.numbered_image or p.templates == len(p.articles))
        images = {f"{n:03}.png": (images / f"{n:03}.png").read_bytes()
                  for n in range(1,len(p.articles)+1) if (images / f"{n:03}.png").is_file()} if legacy and not p.has_package else None
    if legacy and (p.numbered_image or images) and not p.has_package:
        check(images and all(f"{n:03}.png" in images for n in range(1,len(p.articles)+1)),
              "旧版幻灯片缺少页图，请打开包含 images 的完整目录")
    legacy = legacy and bool(images)
    fingerprint = None
    if reopen:
        digests = [hashlib.sha256(html.encode("utf8")).hexdigest()]
        if not p.has_package and legacy:
            for n in range(1, len(p.articles) + 1):
                digests.append(hashlib.sha256(images[f"{n:03}.png"]).hexdigest())
        fingerprint = source_fingerprint(name, digests)
        if not (working_file and p.has_package):
            existing = store.source_deck(fingerprint)
            if existing:
                return existing
    if p.has_package:
        pack = json.loads("".join(p.text))
        d = pack["deck"]
        validate(d)
        check(isinstance(pack.get("assets"), dict) and asset_ids(d) <= pack["assets"].keys(),
              "文稿缺少内嵌素材，请使用完整文件")
        check_package_libraries(pack)

        def load(db):
            for mime, data in decode_assets(pack["assets"]):
                store.asset(mime, data, connection=db)
            return d

        return install_document(store, load, working_file, fingerprint)
    if not legacy:
        check(Path(name).suffix.lower() == ".html" and p.has_markup, "请选择 HTML 网页或有效的可页幻灯片")
        d = blank(Path(name).stem[:160] or "网页")
        d.update(width=1280,height=800)
        page = d["slides"]["p1"]
        page.update(title=p.title.strip() or d["title"], transition="none",
                    webPage=store.asset("application/octet-stream",html.encode("utf8")))
        return store.create(d,fingerprint)
    d = blank(Path(name).stem)
    d["slides"] = {}
    d["order"] = []
    for n, art in enumerate(p.articles, 1):
        page = slide(art["h2"])
        page["notes"] = art["pre"]
        png = images[f"{n:03}.png"]
        check(png[:8] == b"\x89PNG\r\n\x1a\n", "旧版页图损坏")
        w, h = (int.from_bytes(png[k : k + 4], "big") for k in (16, 20))
        d["height"] = round(d["width"] * h / w, 3)
        page["reference"] = store.asset("image/png", png)
        add_element(
            page,
            element(
                "image",
                name="原版画面",
                x=0,
                y=0,
                w=d["width"],
                h=d["height"],
                asset=page["reference"],
            ),
        )
        key = f"p{n}"
        d["slides"][key] = page
        d["order"].append(key)
    d["importReport"] = [
        "从已发布的静态页面恢复逐页画面和文字稿。要恢复对象与动画，请导入原始 PPT。"
    ]
    return store.create(d, fingerprint)


def import_text_layout(obj, item):
    """Keep one editable string. WPS provides visual line breaks and run geometry.

    Offsets in the saved layout are UTF-16 units, as used by the DOM. If the
    ranges do not cover the string, retain normal editable flowing text.
    """
    text=obj["text"]
    native=item["native"]
    obj["rotation"]=item.get("rotation",0)
    obj["align"]={2:"center",3:"right"}.get(native["align"],"left")
    lines=[]
    fonts={}
    position=0
    unit=0
    paragraph=0
    for line in native["lines"]:
        runs=[]
        for part in line["runs"]:
            value=part["text"]
            offset=text.find(value,position)
            if offset<0 or text[position:offset].strip():
                return
            gap=text[position:offset]
            paragraph+=gap.count("\n")
            unit+=len(gap.encode("utf-16-le"))//2
            end=unit+len(value.encode("utf-16-le"))//2
            family=part["font"] or obj["font"]
            fonts[family]=fonts.get(family,0)+len(value.strip())
            runs.append(dict(start=unit,end=end,x=round(part["x"]-obj["x"],4),
                width=round(part["w"],4),font=family,size=round(part["size"],3),
                color=part["color"],bold=part["bold"],italic=part["italic"],
                underline=part["underline"],shift=round(part["shift"],4)))
            unit=end
            position=offset+len(value)
        # WPS sometimes returns a tight ink rectangle for a single italic
        # glyph, even when the other runs cover the full line advance.
        normal=[p for p in line["runs"] if not p["shift"] and p["h"]>=p["size"]*.9] or line["runs"]
        size=max(p["size"] for p in normal)
        full=[p for p in normal if p["size"]==size]
        top=min(p.get("y",line["top"]) for p in full)
        bottom=min(p.get("y",line["top"])+p["h"] for p in full)
        spacing=line.get("spacing") or 0
        advance=size*1.2*spacing if line.get("relative") else spacing
        if any(r["shift"] < 0 for r in runs) and abs(bottom-top-advance-size*.2)<.3:
            bottom-=size*.2
        lines.append(dict(top=round(top-obj["y"],4),height=round(bottom-top,4),
                          paragraph=paragraph,runs=runs))
    if text[position:].strip() or not lines or not fonts:
        return
    obj["font"]=max(fonts,key=fonts.get)
    base=max((r for line in lines for r in line["runs"]),key=lambda r:r["end"]-r["start"])
    obj["size"]=base["size"]
    obj["bold"]=base["bold"]
    obj["color"]=base["color"]
    obj["pptText"]=dict(lines=lines,width=obj["w"],height=obj["h"],
                         lengths=[len(p.encode("utf-16-le"))//2 for p in text.split("\n")],
                         original={k:obj[k] for k in ("font","size","bold","color","align")})


def from_layers(store, folder, title, source=None, *, fingerprint=None, progress=None, refresh_key=None):
    raw = json.loads((folder / "deck.json").read_text("utf-8-sig"))
    d = blank(title)
    d.update(width=raw["width"], height=raw["height"], slides={}, order=[])
    notices = set()

    def asset(name):
        file = (folder / name).resolve(strict=True)
        check(file.is_relative_to(folder.resolve()), "无效素材路径")
        return store.asset("image/png", file.read_bytes())

    for s in raw["slides"]:
        n = s["page"]
        if progress:
            total=len(raw["slides"])
            progress(90+4*(n-1)//total,f"整理幻灯片 · 第 {n} / {total} 页")
        page = slide(f"第 {n} 页")
        page.update(
            reference=asset(s["reference"]),
            backdrop=asset(s["background"]),
            background="#FFFFFF",
            transition="none",
        )
        if s["transition"]:
            page["transition"] = NATIVE_TRANSITION.get(s["transition"], "fade")
            if page["transition"] == "fade":
                notices.add(f"第 {n} 页未登记的切换 {s['transition']} 按淡入放映。")
            page["transitionDuration"] = min(20, max(0, s.get("transitionDuration", 0.3)))
        notes = []
        for item in sorted(s["elements"], key=lambda o: o["z"]):
            text = re.sub(r"[\x00-\x08\x0c\x0e-\x1f]", "", item["text"]).replace(
                "\r\n", "\n").replace("\r", "\n").replace("\x0b", "\n")
            kind = "text" if text else "image"
            if item["type"] == 19:
                kind = "table"
            elif not text and item["type"] in (1, 9):
                kind = (
                    "line"
                    if item["type"] == 9
                    else {1: "rect", 9: "ellipse", 33: "arrow"}.get(
                        item.get("geometry"), "image"
                    )
                )
            if text and any(c in item["text"] for c in ("\x1a", "\x1b")):
                kind = "formula"
            if "asset" not in item and not text and item["type"] != 14 and not item.get("hidden"):
                notices.add(f"第 {n} 页未导出对象 {item['name']}，请对照原图。")
            o = element(
                kind,
                name=item["name"],
                text=text,
                x=item["x"],
                y=item["y"],
                w=item["w"],
                h=item["h"],
                size=item["fontSize"],
                font=item.get("font") or "system-ui",  # Preserve legacy PPT fallback.
            )
            for k in ("font", "color", "bold"):
                if item.get(k):
                    o[k] = item[k]
            if item.get("hidden"):
                o["pptHidden"]=True
            if kind=="text" and item.get("native"):
                import_text_layout(o,item)
                if item.get("asset"):
                    # Only the shape's decoration is rasterized, never its text.
                    o["poster"]=asset(item["asset"])
                    x,y,w,h=item["ink"]
                    o["pptDecoration"]=[(x-o["x"])/o["w"],(y-o["y"])/o["h"],w/o["w"],h/o["h"]]
            elif item.get("asset"):
                o["asset"] = asset(item["asset"])
                # WPS exports line heads outside the zero-width geometry of a connector.
                # Restore their aspect ratio around the original line centre.
                if item.get("ink"):
                    o["x"], o["y"], o["w"], o["h"] = item["ink"]
                elif min(o["w"], o["h"]) <= 1:
                    with (folder / item["asset"]).open("rb") as image:
                        header = image.read(24)
                    pw, ph = struct.unpack(">II", header[16:24])
                    if o["w"] <= 1 and o["h"] > 1:
                        width = o["h"] * pw / ph
                        o["x"] -= (width - o["w"]) / 2
                        o["w"] = width
                    elif o["h"] <= 1 and o["w"] > 1:
                        height = o["w"] * ph / pw
                        o["y"] -= (height - o["h"]) / 2
                        o["h"] = height
                o["original"] = {
                    k: o[k]
                    for k in (
                        "text",
                        "font",
                        "size",
                        "color",
                        "fill",
                        "align",
                        "bold",
                        "type",
                    )
                }
            if not o.get("pptText") and item.get("lines") and "".join("".join(item["lines"]).split()) == "".join(text.split()) and text:
                o["pptLines"] = item["lines"]
            if item.get("units") and (item.get("ink") or item.get("native")):
                x,y,w,h=(o[k] for k in ("x","y","w","h"))
                o["pptUnits"]={unit:[[round((left-x)/w,6),round((top-y)/h,6),
                                      round(width/w,6),round(height/h,6)]
                                     for left,top,width,height in boxes]
                               for unit,boxes in item["units"].items()}
            add_element(page, o, item["id"])
            if text:
                notes.append(text)
        page["notes"] = "\n".join(notes)
        page["title"] = next(
            (t.splitlines()[0][:56] for t in notes if t.strip()), page["title"]
        )
        group_targets={}
        for item in s["elements"]:
            for group in item.get("groups",[]):
                group_targets.setdefault(group,[]).append(item["id"])
        sequence=[]
        for step in s["sequence"]:
            members=group_targets.get(step.get("target"))
            if members:
                sequence.extend(dict(step,target=member,**({"trigger":2,"delay":0} if i else {}))
                                for i,member in enumerate(members))
            else:
                sequence.append(step)
        for step in sequence:
            if step.get("target") not in page["elements"]:
                notices.add(f"第 {n} 页部分动画的目标不可用。")
                continue
            effect = NATIVE_EFFECT.get((step["effect"], bool(step["exit"])))
            if step["effect"] == 153 and page["elements"][step["target"]]["text"]:
                effect = "in-NumberReveal"
            path = step.get("path", "").strip()
            if path and not valid_path(path):
                notices.add(f"第 {n} 页对象 {step['target']} 的非标准路径使用预设动画。")
                path = ""
            if path and not effect:
                effect = "custom-path"
            if not effect:
                notices.add(f"第 {n} 页效果 {step['effect']} 使用兼容放映。")
                effect = "exit" if step["exit"] else "appear"
            page["steps"].append(
                dict(
                    target=step["target"],
                    effect=effect,
                    **({"path": path} if path and (effect.startswith("path-") or effect == "custom-path") else {}),
                    **({"direction": step["direction"]} if step.get("direction") else {}),
                    **({"unit": {1:"char", 2:"word"}[step["textUnit"]]} if step.get("textUnit") in (1, 2) else {}),
                    trigger={2: "with", 3: "after"}.get(step["trigger"], "click"),
                    duration=max(0, min(20, step["duration"])),
                    delay=max(0, min(120, step["delay"])),
                )
            )
        key = f"p{n}"
        d["slides"][key] = page
        d["order"].append(key)
    if source and source.suffix.lower() == ".pptx":
        from pptx_media import attach

        notices.update(attach(store, d, source, progress=progress))
    if source and source.suffix.lower()==".ppt":
        notices.add("旧式 PPT 未能生成 OOXML 副本，媒体和旧式嵌入公式保留原外观。")
    d["importReport"] = sorted(notices)
    from ppt_fonts import apply_import_fonts
    apply_import_fonts(d)
    d["pptImportVersion"] = 2  # Native text + high-resolution WPS layers.
    if progress:
        progress(98,"正在保存幻灯片数据")
    if refresh_key is not None:
        return store.refresh_ppt_import(refresh_key, fingerprint, d)
    return store.create(d, fingerprint)


def _wps_host():
    import winreg

    for view, sub in [
        (winreg.KEY_WOW64_32KEY, "SysWOW64"),
        (winreg.KEY_WOW64_64KEY, "System32"),
    ]:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CLASSES_ROOT,
                r"KWPP.Application\CLSID",
                0,
                winreg.KEY_READ | view,
            ) as key:
                clsid = winreg.QueryValue(key, None)
            with winreg.OpenKey(
                winreg.HKEY_CLASSES_ROOT,
                "CLSID\\" + clsid + "\\LocalServer32",
                0,
                winreg.KEY_READ | view,
            ):
                host = (
                    Path(os.environ["WINDIR"])
                    / sub
                    / "WindowsPowerShell/v1.0/powershell.exe"
                )
                if host.exists():
                    break
        except FileNotFoundError:
            continue
    else:
        raise ValueError("本机未注册 WPS 演示接口。请在主页设置的「幻灯片库 → PPT 转换」中选择「可页原生」。")
    return host


def _wps_progress(line, progress):
    match=re.fullmatch(rb"KEYE (page|scan|render|timing) (\d+) (\d+) (\d+) (\d+)",line.strip())
    if not match:
        return
    stage=match[1]
    page,total,done,count=map(int,match.groups()[1:])
    if not (1<=page<=total and done<=count):
        return
    # The two matte renders per object dominate conversion. Reserve the last 10% for assembly.
    fraction=done/max(1,count)
    within={b"page":0,b"scan":.12*fraction,b"render":.12+.86*fraction,b"timing":.98}[stage]
    label={b"page":"读取页面",b"scan":"分析对象",b"render":"渲染对象",b"timing":"提取动画"}[stage]
    detail=f"第 {page} / {total} 页 · {label}"
    if count and stage in (b"scan",b"render"):
        detail+=f" {done} / {count}"
    progress(5+int(85*(page-1+within)/total),detail)


def _run_wps(command, env, progress):
    # Keep stderr separate so a warning cannot corrupt the progress records or fill the pipe.
    # The desktop backend blocks on its stdin until its window closes. Inheriting
    # that pipe can stall the legacy PPT metadata helper before Python starts.
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as process, (progress.rendering(process, env["ST_OUT"])
                   if hasattr(progress, "rendering") else nullcontext()):
        deadline=threading.Timer(1200,process.kill)
        deadline.start()
        try:
            for line in process.stdout:
                if progress:
                    _wps_progress(line,progress)
            exit_code=process.wait()
            if not deadline.is_alive() and exit_code:
                raise TimeoutError("WPS 转换超时，请检查文件后重试")
        except BaseException:
            if process.poll() is None:
                process.kill()
            raise
        finally:
            deadline.cancel()
        if exit_code:
            errors.seek(0)
            raise ValueError("WPS 导出失败："+errors.read().decode(errors="replace")[-600:])


def _stage_ppt(source, copy, reopen, progress, native):
    """Take one cancellable snapshot. Hash exactly the bytes passed to the reader."""
    digest = hashlib.sha256() if reopen else None
    poll = getattr(progress, "check", None)
    with source.open("rb") as src, copy.open("xb") as dest:
        before = os.fstat(src.fileno())
        if native:
            check(0 < before.st_size <= 2 * 1024**3, "演示文稿为空或超过 2 GiB")
        while block := src.read(1024 * 1024):
            if poll:
                poll()
            check(dest.tell() + len(block) <= before.st_size, "读取时原文稿发生变化，请重新选择")
            dest.write(block)
            if digest:
                digest.update(block)
        after = os.fstat(src.fileno())
        check(before.st_size == dest.tell() == after.st_size and before.st_mtime_ns == after.st_mtime_ns,
              "读取时原文稿发生变化，请重新选择")
    if poll:
        poll()
    return source_fingerprint(source.name, [digest.hexdigest()]) if digest else None


def import_ppt(store, source, *, reopen=False, progress=None, save_converted=False, ppt_mode=None, ppt_engine=None, local_video=None):
    check(source.suffix.lower() in {".ppt", ".pptx"}, "请选择 PPT 或 PPTX")
    check(not save_converted or reopen, "转换文件需要关联原始文稿")
    # Snapshot once per file. A preference change never switches an in-flight renderer.
    if ppt_engine is None or ppt_mode is None or local_video is None:
        preferences = getattr(progress, "preferences", None) or store.home_preferences()
        if ppt_mode is None:
            ppt_mode = preferences["pptMode"]
        if ppt_engine is None:
            ppt_engine = preferences["pptEngine"]
        if local_video is None:
            local_video = preferences["pptLocalVideo"]
    check(type(local_video) is bool,"同目录视频设置无效")
    check(ppt_engine in ("native", "wps"), "未知的 PPT 转换引擎")
    check(ppt_mode in ("auto", "serial", "parallel"), "请选择自动、串行或并行")
    # The queue schedules whole documents in auto. Do not stack page workers
    # on top of the document pool or send a new flag to older WPS hosts.
    if ppt_mode == "auto":
        ppt_mode = "serial"
    if progress:
        progress(1,"正在读取原文件")
    with tempfile.TemporaryDirectory(prefix="classpage-wps-" if ppt_engine == "wps" else "keye-source-") as tmp:
        folder = Path(tmp)
        copy = folder / ("source" + source.suffix)
        fingerprint = _stage_ppt(source, copy, reopen, progress, ppt_engine == "native")
        existing = None
        if reopen:
            existing = store.source_deck(fingerprint)
            if existing and not store.needs_ppt_refresh(existing,fingerprint):
                if progress:
                    progress(99,"正在打开已有的幻灯片")
                if save_converted:
                    from save_as import save_ppt_conversion
                    save_ppt_conversion(store, existing, source.name, fingerprint, progress)
                return existing
            if save_converted:
                from save_as import conversion_folder
                conversion_folder(store, check_writable=True)
        try:
            if ppt_engine == "native":
                from ppt_native import convert
                key = convert(store, copy, source.stem, mode=ppt_mode, progress=progress,
                              fingerprint=fingerprint, refresh_key=existing,
                              media_dir=source.absolute().parent if local_video else None)
            else:
                if progress:
                    progress(3,"正在更新旧版 PPT 的文字和高清图层" if existing else "正在启动 WPS 并读取页面")
                _export_ppt(copy, folder, progress, ppt_mode)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # Refresh is opportunistic. A missing WPS installation should not
            # prevent opening a previously usable local document.
            if not existing or store.source_deck(fingerprint)!=existing:
                raise
            with store.db() as db:
                store.log_change(db, existing, "PPT 更新未完成", str(exc)[:300])
            if progress:
                progress(99,"无法更新转换，正在打开已保留的幻灯片")
            return existing
        if ppt_engine == "wps":
            upgraded = folder / "legacy.pptx"
            key = from_layers(store, folder, source.stem, upgraded if upgraded.is_file() else copy,
                              fingerprint=fingerprint, progress=progress, refresh_key=existing)
        if save_converted:
            from save_as import save_ppt_conversion
            save_ppt_conversion(store, key, source.name, fingerprint, progress)
        return key


def _export_ppt(copy, folder, progress, ppt_mode):
    host = _wps_host()
    if copy.suffix.lower()==".pptx":
        from pptx_media import groups_for_export
        from xml.etree.ElementTree import ParseError
        from zipfile import BadZipFile
        try:
            groups=groups_for_export(copy)
        except (BadZipFile,ParseError,KeyError) as exc:
            raise ValueError("无法读取 PPTX，请检查原文件是否损坏或需要密码。") from exc
        (folder/"groups.json").write_text(json.dumps(groups),encoding="utf8")
    if hasattr(progress, "check"):
        progress.check()
    _run_wps(
        [
            str(host),
            "-Sta",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "& ([ScriptBlock]::Create([IO.File]::ReadAllText($env:ST_SCRIPT))) -Source $env:ST_SRC -Output $env:ST_OUT",
        ],
        env={
            **os.environ,
            "ST_SRC": str(copy),
            "ST_OUT": str(folder),
            "ST_SCRIPT": str(ROOT / "wps_layers.ps1"),
            "ST_PPT_MODE": ppt_mode,
            "ST_PYTHON": sys.executable,
        },
        progress=progress,
    )


def offline(store, key, *, deck=None):
    pack = store.portable(key)
    if deck is not None:
        check(asset_ids(deck).issubset(pack["assets"]), "批注引用了幻灯片中不存在的素材")
        pack["deck"] = deck
    return offline_pack(pack)


def check_package_libraries(pack):
    # A portable document must never borrow a missing library from the host.
    for digest, ref in libraries.references(pack["deck"]).items():
        value = pack["assets"].get(digest)
        check(isinstance(value, str) and value.startswith("data:application/octet-stream;base64,"),
              "文稿缺少内嵌资源：" + ref["id"])
        data = base64.b64decode(value.split(",", 1)[1], validate=True)
        check(hashlib.sha256(data).hexdigest() == digest, "内嵌资源校验失败：" + ref["id"])


def offline_parts(deck, copy_id=None):
    """One shell for in-memory exports and the streaming import writer."""
    ui = ROOT / "ui"
    marker = f"<meta name='keye-copy' content='{copy_id}'>" if copy_id else ""
    head = (
        "<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>幻灯片</title>"
        + marker
        + "<link rel='icon' type='image/png' href='data:image/png;base64,"
        + base64.b64encode((ui / "studio-mark.png").read_bytes()).decode("ascii")
        + "'><style>"
        + (ui / "player.css").read_text("utf8")
    )
    body = ("</style><main id='stage'></main><nav id='controls'></nav>"
            "<script type='application/json' id='classpage-data'>")
    tail = ("</script><script>" + player_script(deck)
            + "</script><script>Classpage.playOffline();</script></html>")
    return head, body, tail


def offline_json(value):
    return (json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def offline_pack(pack, copy_id=None):
    check_package_libraries(pack)
    head, body, tail = offline_parts(pack["deck"], copy_id)
    return "".join((head, font_css(pack["deck"]), body, offline_json(pack), tail))


def export_suffix(args):
    format_name = args.get("format", "html")
    check(format_name in ("html", "htmlppt"), "请选择 html 或 htmlppt 导出格式")
    return "." + format_name


def filename(title, suffix=".html"):
    result = (
        re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip().rstrip(". ")[:140]
        or "幻灯片"
    )
    if result.split(".")[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        result = "_" + result
    return result + suffix
