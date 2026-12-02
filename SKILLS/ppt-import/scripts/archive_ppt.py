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
    path = root.joinpath(*parts).resolve()
    require(path.is_relative_to(root), f"路径超出工作区：{path}")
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


def prepare(root, source):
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
        record = {"schema":1,"name":source.name,"sha256":key,"profile":source_profile(target)}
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


def bound(root,args):
    original(root,args.job)
    job=inside(root,"tmp","ppt-import",args.job)
    require(re.fullmatch("[0-9a-f]{32}",args.deck) and args.revision >= 0,"无效的可页文稿 ID 或修订号")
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
    attempt=getattr(args,"attempt",None)
    require(attempt is None or re.fullmatch("[a-zA-Z0-9_-]{1,40}",attempt),"无效导出批次名")
    revision_dir="r"+str(args.revision)+("-"+attempt if attempt else "")
    dest=inside(root,"tmp","ppt-import",args.job,"exports",args.deck,revision_dir)
    dest.mkdir(exist_ok=True,parents=True)
    return dest


MARKER=b"<script type='application/json' id='classpage-data'>"


def inspect_pack(path):
    with path.open("rb") as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as body:
        start=body.find(MARKER)
        require(start>=0 and body.find(MARKER,start+1)<0,"需要可页原生单文件导出")
        end=body.find(b"</script>",start+len(MARKER))
        require(end>start,"导出文件不完整")
        data=json.loads(body[start+len(MARKER):end])
        shell=hashlib.sha256(re.sub(br"<meta name='keye-copy' content='[0-9a-f-]+'>",b"",body[:start]))
        shell.update(body[end:])
    deck=data["deck"]; assets=data["assets"]
    require(deck["format"]=="classpage/1" and deck["order"],"可页文稿为空或格式不支持")
    types={}
    for key,url in assets.items():
        head,content=url.split(",",1)
        require(head.startswith("data:") and head.endswith(";base64"),"检测到外置资产")
        require(hashlib.sha256(base64.b64decode(content,validate=True)).hexdigest()==key,"素材内容与 ID 不符")
        types[key]=head
    def ordered(obj,field):
        order=obj["order"];items=obj[field]
        require(len(order)==len(items) and set(order)==set(items),f"无效层序/页序：{field}")
        return [(i,items[i]) for i in order]
    pages=[]
    for sid,s in ordered(deck,"slides"):
        refs=[s.get(k) for k in ("reference","backdrop","webPage")]
        require(s.get("reference") in assets,f"{sid} 缺少 WPS 原页参考图")
        media=0
        for _,obj in ordered(s,"elements"):
            refs.extend(obj.get(k) for k in ("asset","poster"))
            if obj["type"] in {"audio","video"}:
                require(obj.get("asset") in assets,f"{sid} 媒体未内嵌")
                media+=1
        require(all(k in assets for k in refs if k),f"{sid} 素材引用缺失")
        require(all(step["target"] in s["elements"] for step in s["steps"]),f"{sid} 动画指向不存在的对象")
        pages.append({"id":sid,"title":s["title"],"reference":s["reference"],"objects":len(s["order"]),
                      "sequence":[{"target":e["target"],"trigger":e["trigger"]} for e in s["steps"]],
                      "steps":len(s["steps"]),"clicks":sum(x["trigger"]=="click" for x in s["steps"]),"media":media})
    identity=hashlib.sha256(json.dumps([deck,types],sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    return {"content_sha256":identity,"player_sha256":shell.hexdigest(),"pages":pages,
            "notes":[deck["slides"][k].get("notes","") for k in deck["order"]],"import_report":deck.get("importReport",[])}


def audit(root,args):
    folder=bound(root,args)
    copies={}
    pack=None
    for fmt in ("htmlppt","html"):
        files=list(folder.glob("*."+fmt))
        require(len(files)==1,f"该修订应有唯一的 .{fmt} 导出")
        file=files[0]
        before=digest(file); parsed=inspect_pack(file)
        require(before==digest(file),"读取期间导出已改变")
        if pack is not None:
            require(pack==parsed,"两份导出的文稿、素材或播放器不一致，请重新导出同一修订")
        pack=parsed
        copies[fmt]={"file":file.name,"sha256":before}
    meta=read(folder.parents[2]/"source.json")
    src_pages=meta["profile"]["slides"]
    if src_pages is not None:
        require(len(src_pages)==len(pack["pages"]),"原件和可页的页数不一致")
    binding={"source_sha256":args.job,"deck":args.deck,"revision":args.revision,"exports":copies,
             "content_sha256":pack["content_sha256"],"player_sha256":pack["player_sha256"]}
    review={"binding":binding,"pages":[{"id":p["id"],"status":"pending","visual":"","playback":"","limits":[]} for p in pack["pages"]]}
    template=folder/"review-template.json"
    immutable_file(template,lambda t:t.write_bytes(encode(review)))
    details={"binding":binding,"source_record":str(folder.parents[2]/"source.json"),"pages":pack["pages"],"import_report":pack["import_report"]}
    immutable_file(folder/"audit.json",lambda t:t.write_bytes(encode(details)))
    if src_pages is not None:
        comparisons=[]
        for i,(src,out) in enumerate(zip(src_pages,pack["pages"]),1):
            expected=[{"target":f"s{i}-{e['shape']}","trigger":e["trigger"]} for e in src["sequence"]]
            comparisons.append({"id":out["id"],"hidden_in_source":src["hidden"],
                                "source_sequence_matches":expected==out["sequence"],
                                "speaker_notes_exact":pack["notes"][i-1].strip()==src["speaker_notes"].strip(),
                                "source_media_targets":src["media_targets"],"export_media_objects":out["media"],
                                "source_click_actions":src["click_actions"],"source_external_links":src["external_links"]})
        # This is a derived diagnostic; a newer checker may expose more fields for the same export.
        with tempfile.NamedTemporaryFile(dir=folder,delete=False) as output:
            output.write(encode(comparisons))
        os.replace(output.name,folder/"source-comparison.json")
    return folder,details,review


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
    review=read(args.review)
    require(review.get("binding")==template["binding"],"审查记录与当前来源、文稿、修订和双导出不符")
    rows=review["pages"]
    require([r["id"] for r in rows]==[r["id"] for r in template["pages"]],"审查页缺失、重复或顺序错误")
    for row in rows:
        require(row.get("status") in ("verified","limited") and all(isinstance(row.get(k),str) and row[k].strip() for k in ("visual","playback")),f"{row['id']} 缺少实际审查结论")
        limits=row.get("limits")
        require(isinstance(limits,list) and all(isinstance(v,str) and v.strip() for v in limits) and (row["status"]=="limited")==bool(limits),f"{row['id']} 的局部限制与状态不符")
    meta,src=original(root,args.job)
    require(meta["profile"]["slides"] is not None or review.get("source_slide_count")==len(rows),"旧 PPT 需要按 WPS 原件核对页数并填写 source_slide_count")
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
              "source_profile":meta["profile"],"source_slide_count":len(rows)}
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
    for action in ("bind","audit","publish"):
        cmd=subs.add_parser(action)
        cmd.add_argument("--job",required=True);cmd.add_argument("--deck",required=True);cmd.add_argument("--revision",type=int,required=True)
        cmd.add_argument("--attempt",help="同一修订需重新导出时使用的独立批次名")
        if action=="bind":cmd.add_argument("--previous-deck",help="已核实不能续用的同来源文稿 ID")
        if action=="publish":cmd.add_argument("--review",type=Path,required=True)
    args=cli.parse_args();root=args.workspace.resolve(strict=True)
    for parent in ("KNOWLEDGE_BASE","Original_Backup","tmp"):
        require(inside(root,parent).is_dir(),"请选择已初始化的教育知识库工作区")
    if args.action=="prepare":result=prepare(root,args.source)
    elif args.action=="bind":result={"directory":str(bound(root,args))}
    elif args.action=="audit":
        folder,details,_=audit(root,args)
        comparison=folder/"source-comparison.json"
        result={"audit":str(folder/"audit.json"),"source_comparison":str(comparison) if comparison.is_file() else None,
                "review_template":str(folder/"review-template.json"),"pages":len(details["pages"]),"import_report":details["import_report"]}
    else:result=publish(root,args)
    if args.action=="publish":
        result["index_handoff"]=index_handoff(root,dict(result))
    print(json.dumps(result,ensure_ascii=False))


if __name__=="__main__":main()

