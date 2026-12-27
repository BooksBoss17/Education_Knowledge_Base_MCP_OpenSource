"""Stage a source and publish reviewed, self-contained Keye exports. Python 3.11+."""
import argparse
import base64
import hashlib
import json
import mmap
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encode(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf8")


def read(path):
    return json.loads(path.read_bytes())


def immutable_file(path, writer):
    """Publish a complete file without replacing a concurrent winner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
    try:
        writer(tmp)
        expected=digest(tmp)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
        except OSError:
            if os.name!="nt":
                raise
            # On Windows rename also refuses to overwrite, including on volumes without hard links.
            try:tmp.rename(path)
            except FileExistsError:pass
        require(expected == digest(path), f"既有文件冲突：{path}")
    finally:
        tmp.unlink(missing_ok=True)


def inside(root, *parts):
    # Resolve one existing ancestor at a time. Concurrent writers can make
    # Windows realpath return a mix of extended and ordinary drive prefixes.
    path = root
    for part in parts:
        piece = Path(part)
        require(not piece.drive and not piece.root and ".." not in piece.parts, "路径超出工作区")
        for name in piece.parts:
            require(name == name.rstrip(". ") and ":" not in name, "路径分量无效")
            path = path / name
            try:
                attributes = path.lstat()
            except FileNotFoundError:
                continue
            require(not path.is_symlink() and not (getattr(attributes,"st_file_attributes",0) & 1024),
                    "发布路径不能引用联接或符号链接")
    require(path.is_relative_to(root),"路径超出工作区")
    return path


def source_profile(source):
    if source.suffix.lower() == ".ppt":
        return {"format": "ppt", "slides": None}
    with ZipFile(source) as z:
        def xml(part):
            return ET.fromstring(z.read(part))
        def relationships(part):
            parent, name = posixpath.split(part)
            location = f"{parent}/_rels/{name}.rels"
            if location not in z.namelist():
                return {}
            return {r.get("Id"): r for r in xml(location)}
        def part_path(parent, target):
            return posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(parent), target))
        presentation = "ppt/presentation.xml"
        relationships_by_id = relationships(presentation)
        order = xml(presentation).findall("./{*}sldIdLst/{*}sldId")
        require(order, "PPTX 中未找到有效页序")
        pages = []
        for entry in order:
            rid = entry.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            part = part_path(presentation, relationships_by_id[rid].get("Target"))
            slide = xml(part)
            rels = relationships(part).values()
            notes = []
            for rel in rels:
                if rel.get("Type", "").endswith("/notesSlide") and rel.get("TargetMode") != "External":
                    note = xml(part_path(part, rel.get("Target")))
                    for shape in note.findall(".//{*}sp"):
                        ph = shape.find("./{*}nvSpPr/{*}nvPr/{*}ph")
                        if ph is not None and ph.get("type") != "body":
                            continue
                        for para in shape.findall("./{*}txBody/{*}p"):
                            line = "".join(t.text or "" for t in para.iterfind(".//{*}t"))
                            if line.strip():
                                notes.append(line)
            effects = []
            for node in slide.iterfind(".//{*}cTn"):
                trigger = {"clickEffect":"click","withEffect":"with","afterEffect":"after"}.get(node.get("nodeType"))
                if trigger:
                    target = node.find(".//{*}spTgt")
                    effects.append({"trigger":trigger,"shape":target.get("spid") if target is not None else None})
            # Expose the referenced filename, without copying private URLs, tokens or paths into receipts.
            links = [{"relationship":r.get("Id"), "type":r.get("Type","").rsplit("/",1)[-1],
                      "filename":posixpath.basename(unquote(urlsplit(r.get("Target","").replace("\\","/")).path))}
                     for r in rels if r.get("TargetMode")=="External"]
            actions=sorted({(e.get("action") or "hyperlink").split("?",1)[0] for e in slide.iterfind(".//{*}hlinkClick")})
            pages.append({"source_part": part, "hidden": slide.get("show", "1") in ("0","false"),
                          "has_timeline": slide.find("{*}timing") is not None,
                          "sequence":effects,"click_actions":actions,
                          "media_targets": len({r.get("Target") for r in rels if r.get("Type","").rsplit("/",1)[-1] in {"media","audio","video"}}),
                          "external_links":links,
                          "speaker_notes": "\n".join(notes)})
    return {"format":"pptx", "slides":pages}


def prepare(root, source, *, direct=False):
    source = source.resolve(strict=True)
    require(source.is_file() and source.suffix.lower() in {".ppt",".pptx"} and not source.name.startswith("~$"), "请选择 PPT/PPTX 原件")
    key = digest(source)
    job = inside(root, "tmp", "ppt-import", key)
    source_record = job/"source.json"
    # An identical renamed file reuses the canonical original in this workspace.
    if not source_record.exists():
        target = inside(root,"tmp","ppt-import",key,"source",source.name)
        def stage(tmp):
            shutil.copyfile(source,tmp)
            require(digest(tmp)==key, "原件在复制时发生变化")
        if not target.exists():
            immutable_file(target,stage)
        require(digest(target)==key,"暂存副本与原件不符")
        profile = {"format":target.suffix.lower()[1:],"slides":None} if direct else source_profile(target)
        record = {"schema":1,"name":source.name,"sha256":key,"profile":profile}
        immutable_file(source_record,lambda t:t.write_bytes(encode(record)))
    meta, stored = original(root, key)
    location={"source":str(source),"sha256":key}
    alias=hashlib.sha256(encode(location)).hexdigest()
    immutable_file(job/"origins"/(alias+".json"),lambda t:t.write_bytes(encode(location)))
    return {"job":key,"source":str(stored),"source_record":str(source_record),
            "pages":len(meta["profile"]["slides"]) if meta["profile"]["slides"] is not None else None,
            "binding":read(job/"keye.json") if (job/"keye.json").is_file() else None,
            "additional_bindings":[read(p) for p in sorted((job/"alternate-decks").glob("*.json"))]}


def original(root, key):
    require(re.fullmatch("[0-9a-f]{64}",key),"无效来源 SHA256")
    job = inside(root,"tmp","ppt-import",key)
    meta = read(job/"source.json")
    name = meta["name"]
    require(Path(name).name==name and meta["sha256"]==key,"无效的原件记录")
    src = inside(root,"tmp","ppt-import",key,"source",name)
    require(digest(src)==key,"暂存原件校验失败")
    return meta, src


def export_directory(root,args):
    attempt=getattr(args,"attempt",None)
    require(attempt is None or re.fullmatch("[a-zA-Z0-9_-]{1,40}",attempt),"无效导出批次名")
    require(args.revision >= 0,"无效修订号")
    revision_dir="r"+str(args.revision)+("-"+attempt if attempt else "")
    dest=inside(root,"tmp","ppt-import",args.job,"exports",args.deck or "direct",revision_dir)
    dest.mkdir(exist_ok=True,parents=True)
    return dest


def bound(root,args):
    original(root,args.job)
    job=inside(root,"tmp","ppt-import",args.job)
    if args.deck is None and args.action!="bind":
        return export_directory(root,args)
    require(args.deck and re.fullmatch("[0-9a-f]{32}",args.deck) and args.revision >= 0,"无效的可页文稿 ID 或修订号")
    expected={"job":args.job,"deck":args.deck}
    binding=job/"keye.json"
    alternate=job/"alternate-decks"/(args.deck+".json")
    if args.action=="bind" and not binding.exists():
        immutable_file(binding,lambda t:t.write_bytes(encode(expected)))
    if read(binding)!=expected:
        if args.action=="bind" and args.previous_deck:
            previous=args.previous_deck
            require(re.fullmatch("[0-9a-f]{32}",previous) and previous!=args.deck,"前序文稿 ID 无效")
            known=read(binding)["deck"]==previous or (job/"alternate-decks"/(previous+".json")).is_file()
            require(known,"前序文稿未与该原件绑定")
            immutable_file(alternate,lambda t:t.write_bytes(encode({**expected,"previous":previous})))
        require(alternate.is_file() and all(read(alternate).get(k)==v for k,v in expected.items()),"来源与文稿绑定不匹配")
    return export_directory(root,args)


def bundled_converter():
    """Use only the host's own installed plugin, never the business workspace."""
    base = Path(__file__).resolve().parents[3]
    plugin = base / "TOOLS/slide_studio"
    manifest = plugin / "RELEASE_MANIFEST.json"
    host = base / "TOOLS/education_mcp/RELEASE_MANIFEST.json"
    if not manifest.is_file() or not host.is_file():
        return None
    expected = read(host)["tool_manifests"]["TOOLS/slide_studio/RELEASE_MANIFEST.json"]
    require(digest(manifest) == expected, "可页插件登记与发布清单不匹配")
    files = read(manifest)["files"]
    if "plugin/direct.py" not in files:
        return None
    direct = plugin / "plugin/direct.py"
    require(direct.resolve() == direct and digest(direct) == files["plugin/direct.py"], "可页直转入口校验失败")
    selection = base / ".local/runtime-selection.json"
    runtime = Path(sys.executable)
    if selection.is_file():
        rel = Path(read(selection)["python"])
        require(not rel.is_absolute() and ".." not in rel.parts and rel.parts[:2] == (".local", "runtimes"),
                "请检查知识库运行环境设置")
        runtime = base / rel
        require(runtime.is_file(), "找不到知识库运行环境，请先完成安装")
    return runtime, direct


def keye_installation(location):
    location=location or os.environ.get("EKB_KEYE_HOME")
    if not location and os.name=="nt":
        import winreg
        key=r"Software\Microsoft\Windows\CurrentVersion\Uninstall\ClasspageStudio.Desktop_is1"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key) as handle:
                location=winreg.QueryValueEx(handle,"InstallLocation")[0]
        except FileNotFoundError:
            pass
    require(location,"请安装支持 PPT 直转的可页，或用 --keye 指定可页安装目录")
    home=Path(location).resolve(strict=True)
    python=home/"runtime/python.exe"
    studio=home/"app/studio.py"
    require(python.is_file() and studio.is_file(),"可页安装目录缺少运行环境或转换程序")
    return python,studio


def is_native(path):
    require(path.is_file() and path.resolve(strict=True) == path.absolute(), "文稿不可重定向")
    with path.open("rb") as f:
        return f.read(4) == b"PK\x03\x04"


def native_tool(path, output=None):
    converter = bundled_converter()
    require(converter, "二进制工作文件需要随教育 MCP 安装可页知识库插件 1.9.0 或更新版本")
    python, direct = converter
    cmd = [python, "-I", "-B", "-X", "utf8", direct,
           "inspect-native" if output is None else "render", "--input", path]
    if output is not None:
        cmd.extend(["--output", output])
    proc = subprocess.run(cmd, capture_output=True, timeout=600)
    require(proc.returncode == 0, "原生文稿校验或导出失败：" +
            proc.stderr.decode("utf8", errors="replace")[-400:])
    return json.loads(proc.stdout) if output is None else None


def validate_pair(work, web):
    native = inspect_pack(work)
    html = inspect_pack(web)
    require(html["player_sha256"], "离线 HTML 缺少播放器")
    if native["player_sha256"] is None:
        native["player_sha256"] = html["player_sha256"]
    require(native == html, "两份导出的文稿、素材或播放器不一致，请重新导出同一修订")


def convert(root,args):
    staged=prepare(root,args.source,direct=True)
    args.job=staged["job"]
    folder=bound(root,args)
    source=Path(staged["source"])
    output=folder/(source.stem+".htmlppt")
    html=output.with_suffix(".html")
    for existing in (output, html):
        require(existing.resolve() == existing.absolute() and not existing.is_symlink(), "成品路径不可重定向")
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        candidate = output
        if not output.exists():
            bundled = None if args.keye or os.environ.get("EKB_KEYE_HOME") else bundled_converter()
            python,studio = bundled or keye_installation(args.keye)
            candidate=Path(scratch)/"converted.htmlppt"
            command=[python, *(["-I"] if bundled else []), "-B","-X","utf8",studio,"convert","--input",source,"--output",candidate]
            run=subprocess.run(command,capture_output=True,encoding="utf8",errors="replace")
            require(run.returncode==0 and candidate.is_file(),"可页直转失败："+run.stderr[-1000:])
        if candidate != output or not html.exists():
            before = digest(candidate)
            web = html
            if not html.exists():
                web = Path(scratch)/"converted.html"
                if is_native(candidate):
                    native_tool(candidate, web)
                else:
                    shutil.copyfile(candidate, web)
            digest_web = digest(web)
            validate_pair(candidate, web)
            require(before == digest(candidate) and digest_web == digest(web), "验证期间成品已变化")
            if candidate != output:
                immutable_file(output,lambda path:shutil.copyfile(candidate,path))
            if web != html:
                immutable_file(html,lambda path:shutil.copyfile(web,path))
    try:
        return audit_result(root,args)
    except ValueError as error:
        raise ValueError(f"成品需检查或修订，保留已生成的文稿：{error}") from error


MARKER=b"<script type='application/json' id='classpage-data'>"
MATH="{http://schemas.openxmlformats.org/officeDocument/2006/math}"


def check_formula(obj,location):
    markup=obj.get("omml")
    if obj.get("type")!="formula" and markup is None:
        if obj.get("type") in {"text","table","rect"}:
            require(not re.search(r"\\(?:d?frac|sqrt|begin)\b|<(?:math|m:oMath(?:Para)?)\b",obj.get("text","")),
                    f"{location} 发现未转为 OMML 的公式标记")
        return 0
    require(isinstance(markup,str) and markup.strip() and "<!DOCTYPE" not in markup.upper(),
            f"{location} 缺少有效 OMML")
    try:
        math=ET.fromstring(markup)
    except ET.ParseError as exc:
        raise ValueError(f"{location} OMML XML 无法解析") from exc
    require(math.tag in {MATH+"oMath",MATH+"oMathPara"},f"{location} 公式的 OMML 根节点或命名空间无效")
    equations=[math] if math.tag==MATH+"oMath" else math.findall(MATH+"oMath")
    require(equations and all(any((t.text or "").strip() for t in eq.iter(MATH+"t")) for eq in equations),
            f"{location} OMML 公式为空")
    require(not any("MathML" in element.tag for element in math.iter()),f"{location} OMML 中混入 MathML")
    for t in math.iter(MATH+"t"):
        text=(t.text or "").strip()
        require(not re.search(r"\\(?:d?frac|sqrt|begin)\b",text),f"{location} OMML 中仍有未转换的 LaTeX")
        require(not re.fullmatch(r"[+-]?\d+(?:\.\d+)?\s*/\s*\d+(?:\.\d+)?",text),
                f"{location} OMML 数值分式须使用 m:f")
    for fraction in math.iter(MATH+"f"):
        for field in ("num","den"):
            parts=fraction.findall(MATH+field)
            require(len(parts)==1 and any((t.text or "").strip() for t in parts[0].iter(MATH+"t")),
                    f"{location} OMML 缺少分子或分母")
    return len(equations)


def inspect_pack(path):
    shell = None
    if is_native(path):
        require(path.suffix.lower()==".htmlppt", "浏览器版必须是真正的 HTML，请重新导出")
        data = native_tool(path)
        deck, types = data["deck"], data["types"]
    else:
        with path.open("rb") as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as body:
            start=body.find(MARKER)
            require(start>=0 and body.find(MARKER,start+1)<0,"需要可页原生单文件导出")
            end=body.find(b"</script>",start+len(MARKER))
            require(end>start and body.find(b"Classpage.playOffline()",end)>end and
                    body[-64:].strip().lower().endswith(b"</html>"),"导出文件缺少离线播放器或不完整")
            data=json.loads(body[start+len(MARKER):end])
            shell=hashlib.sha256(re.sub(br"<meta name='keye-copy' content='[0-9a-f-]+'>",b"",body[:start]))
            shell.update(body[end:])
        deck=data["deck"]
        types={}
        for key,url in data["assets"].items():
            head,content=url.split(",",1)
            require(head.startswith("data:") and head.endswith(";base64"),"检测到外置资产")
            require(hashlib.sha256(base64.b64decode(content,validate=True)).hexdigest()==key,"素材内容与 ID 不符")
            types[key]=head
    assets=types
    require(deck["format"] in ("classpage/1","classpage/2") and deck["order"],"可页文稿为空或格式不支持")
    require(all(f["asset"] in types for f in deck.get("pptFonts",[])), "内嵌字体缺失")
    def ordered(obj,field):
        order=obj["order"];items=obj[field]
        require(len(order)==len(items) and set(order)==set(items),f"无效层序/页序：{field}")
        return [(i,items[i]) for i in order]
    pages=[]
    for sid,s in ordered(deck,"slides"):
        refs=[s.get(k) for k in ("reference","backdrop","webPage")]
        media=0
        equations=0
        for oid,obj in ordered(s,"elements"):
            equations+=check_formula(obj,f"{path.name} {sid}/{oid}")
            refs.extend(obj.get(k) for k in ("asset","poster","pptOriginalMedia"))
            refs.extend(dep["asset"] for dep in obj.get("dependencies",[]))
            if obj["type"] in {"audio","video"}:
                require(obj.get("asset") in assets,f"{sid} 媒体未内嵌")
                media+=1
        require(all(k in assets for k in refs if k),f"{sid} 素材引用缺失")
        require(all(step["target"] in s["elements"] for step in s["steps"]),f"{sid} 动画指向不存在的对象")
        pages.append({"id":sid,"title":s["title"],"reference":s.get("reference",""),"objects":len(s["order"]),"omml":equations,
                      "sequence":[{"target":e["target"],"trigger":e["trigger"]} for e in s["steps"]],
                      "steps":len(s["steps"]),"clicks":sum(x["trigger"]=="click" for x in s["steps"]),"media":media})
    identity=hashlib.sha256(json.dumps([deck,types],sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    for notice in deck.get("importReport",[]):
        require(not ("未能解析为 OMML" in notice), f"{path.name} 需修正公式：{notice}")
    return {"content_sha256":identity,"player_sha256":shell.hexdigest() if shell is not None else None,"pages":pages,
            "import_report":deck.get("importReport",[])}


def audit(root,args):
    folder=bound(root,args)
    copies={}
    pack=None
    for fmt in ("htmlppt","html"):
        files=list(folder.glob("*."+fmt))
        require(len(files)==1,f"该修订应有唯一的 .{fmt} 导出")
        file=files[0]
        require(file.resolve()==file.absolute() and file.is_file(),"成品路径不可重定向")
        before=digest(file); parsed=inspect_pack(file)
        require(before==digest(file),"读取期间导出已改变")
        if pack is not None:
            require(parsed["player_sha256"],"缺少网页播放器")
            if pack["player_sha256"] is None:
                pack["player_sha256"]=parsed["player_sha256"]
            require(pack==parsed,"两份导出的文稿、素材或播放器不一致，请重新导出同一修订")
        pack=parsed
        copies[fmt]={"file":file.name,"sha256":before}
    binding={"source_sha256":args.job,"deck":args.deck,"revision":args.revision,"exports":copies,
             "content_sha256":pack["content_sha256"],"player_sha256":pack["player_sha256"]}
    review={"binding":binding,"pages":[{"id":p["id"],"status":"pending","visual":"","limits":[]} for p in pack["pages"]]}
    details={"binding":binding,"pages":pack["pages"],"import_report":pack["import_report"]}
    immutable_file(folder/"output-review-template.json",lambda t:t.write_bytes(encode(review)))
    immutable_file(folder/"output-audit.json",lambda t:t.write_bytes(encode(details)))
    return folder,details,review


def audit_result(root,args):
    folder,details,_=audit(root,args)
    outputs=details["binding"]["exports"]
    return {"job":args.job,"revision":args.revision,"attempt":args.attempt,
            "htmlppt":str(folder/outputs["htmlppt"]["file"]),"html":str(folder/outputs["html"]["file"]),
            "audit":str(folder/"output-audit.json"),"review_template":str(folder/"output-review-template.json"),
            "check_id":digest(folder/"output-audit.json"),"pages":len(details["pages"]),
            "omml":sum(p["omml"] for p in details["pages"]),"import_report":details["import_report"]}


def commit_directory(destination,build,verify):
    destination.parent.mkdir(exist_ok=True,parents=True)
    if not destination.exists():
        stage=Path(tempfile.mkdtemp(prefix=".pending-",dir=destination.parent))
        try:
            build(stage)
            verify(stage)
            try:stage.rename(destination)
            except OSError:
                if not destination.is_dir():raise
        finally:
            if stage.exists():shutil.rmtree(stage)
    verify(destination)


def publish(root,args):
    folder,aud,template=audit(root,args)
    if getattr(args,"checked",None):
        require(args.checked==hashlib.sha256(encode(aud)).hexdigest(),"检查记录与当前双格式成品不符，请重新检查")
        review=template
        for row in review["pages"]:
            row.update(status="verified",visual="HTMLPPT 与 HTML 文字位置检查通过",omml="verified")
    else:
        review=read(args.review)
    require(review.get("binding")==template["binding"],"审查记录与当前来源、文稿、修订和双导出不符")
    rows=review["pages"]
    require([r["id"] for r in rows]==[r["id"] for r in template["pages"]],"审查页缺失、重复或顺序错误")
    for row in rows:
        if args.deck is None:
            require(row.get("status")=="verified",f"{row['id']} 双格式文字位置尚未通过检查")
        require(row.get("status") in ("verified","limited") and isinstance(row.get("visual"),str) and row["visual"].strip(),f"{row['id']} 缺少文字位置检查结论")
        limits=row.get("limits")
        require(isinstance(limits,list) and all(isinstance(v,str) and v.strip() for v in limits) and (row["status"]=="limited")==bool(limits),f"{row['id']} 的局部限制与状态不符")
    meta,src=original(root,args.job)
    backup=inside(root,"Original_Backup","PPT",args.job,meta["name"])
    if not backup.exists():
        def copy_backup(tmp):
            shutil.copyfile(src,tmp)
            require(digest(tmp)==args.job,"原件备份提交前校验失败")
        immutable_file(backup,copy_backup)
    require(digest(backup)==args.job,"归档原件校验失败")
    origins=backup.parent/"origins"
    aliases=sorted((folder.parents[2]/"origins").glob("*.json"))
    require(aliases,"缺少来源位置登记；请先执行 prepare")
    for alias in aliases:
        raw=alias.read_bytes()
        require(alias.stem==hashlib.sha256(raw).hexdigest() and json.loads(raw)["sha256"]==args.job,"来源位置记录不匹配")
        immutable_file(origins/alias.name,lambda t:t.write_bytes(raw))
    stem=src.stem.rstrip(" .")[:64]
    copies=aud["binding"]["exports"]
    manifest={"schema":"keye-ppt-import-v1","original":meta["name"],"backup":backup.relative_to(root).as_posix(),
              "backup_origins":origins.relative_to(root).as_posix(),
              **aud["binding"],"pages":aud["pages"],"import_report":aud["import_report"],"review":rows,
              "source_profile":meta["profile"],"source_slide_count":len(meta["profile"]["slides"]) if meta["profile"]["slides"] is not None else None}
    version=hashlib.sha256(encode(manifest)).hexdigest()[:16]
    dest=inside(root,"KNOWLEDGE_BASE","PPT",stem+"__"+args.job[:16],"r"+str(args.revision)+"-"+version)
    def build(stage):
        for item in copies.values():shutil.copyfile(folder/item["file"],stage/item["file"])
        (stage/"manifest.json").write_bytes(encode(manifest))
    def verify(where):
        stored=read(where/"manifest.json")
        require(stored==manifest,"已有归档与本次导出或审查记录冲突；保留既有版本")
        require(all(digest(where/v["file"])==v["sha256"] for v in copies.values()),"发布文件回读失败")
    commit_directory(dest,build,verify)
    return {"directory":str(dest),"htmlppt":str(dest/copies["htmlppt"]["file"]),"html":str(dest/copies["html"]["file"]),
            "manifest":str(dest/"manifest.json"),"backup":str(backup),"pages":len(rows),"limited_pages":[r["id"] for r in rows if r["status"]=="limited"]}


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
        return handoff(Path(workspace),"ppt-import",receipt)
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
            return handoff(workspace,["slides"],receipt,defer=os.environ.get("EKB_DEFER_INDEX")=="1")
    return {"state":"needs_sync","scope":["slides"],"detail":"Use knowledge_index sync in the installed MCP."}


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--workspace",type=Path,required=True)
    subs=cli.add_subparsers(dest="action",required=True)
    subs.add_parser("prepare").add_argument("--source",type=Path,required=True)
    direct=subs.add_parser("convert",help="用可页桌面版直转并校验两份成品")
    direct.add_argument("--source",type=Path,required=True)
    direct.add_argument("--keye",type=Path,help="指定桌面版可页覆盖默认的知识库插件转换器")
    direct.add_argument("--attempt")
    direct.set_defaults(deck=None,revision=1)
    for action in ("bind","audit","publish"):
        cmd=subs.add_parser(action)
        cmd.add_argument("--job",required=True)
        cmd.add_argument("--deck",required=action=="bind")
        cmd.add_argument("--revision",type=int,required=action=="bind",default=1)
        cmd.add_argument("--attempt",help="同一修订需重新导出时使用的独立批次名")
        if action=="bind":cmd.add_argument("--previous-deck",help="已核实不能续用的同来源文稿 ID")
        if action=="publish":
            proof=cmd.add_mutually_exclusive_group(required=True)
            proof.add_argument("--review",type=Path)
            proof.add_argument("--checked",help="已逐页完成双格式文字检查的 check_id")
    args=cli.parse_args();root=args.workspace.resolve(strict=True)
    for parent in ("KNOWLEDGE_BASE","Original_Backup","tmp"):
        require(inside(root,parent).is_dir(),"请选择已初始化的教育知识库工作区")
    if args.action=="prepare":result=prepare(root,args.source)
    elif args.action=="bind":result={"directory":str(bound(root,args))}
    elif args.action=="convert":result=convert(root,args)
    elif args.action=="audit":result=audit_result(root,args)
    else:result=publish(root,args)
    if args.action=="publish":
        result["index_handoff"]=index_handoff(root,dict(result))
        result["preview_handoff"]=preview_handoff(root,result)
    print(json.dumps(result,ensure_ascii=False))


if __name__=="__main__":main()

