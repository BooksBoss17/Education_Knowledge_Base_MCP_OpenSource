"""PresentationML package reader. Structural data goes directly into editable Keye objects."""
from __future__ import annotations

import math
import posixpath
import re
import threading
from collections import OrderedDict
from pathlib import PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from deck import slide, element, add_element, check
from motion import CATALOG
from pptx_media import MIME, REL
from pptx_motion import attach_motion
from ppt_native_video import SUPPORTED,clip_name,local_clip
from ppt_timing import restore
from ppt_richtext import A, P, MC, M
from ppt_native_draw import (Matrix, EMU, num, fixed, yes, tag, get_fill, color, paint, stroke,
                             custom_paths, preset, shape_text_insets)
from ppt_native_text import apply_text, text_body, table_body, CLEAN
from equations import input_for_omml

R = "{"+REL+"}"
DEFAULT = {"dk1":"000000","lt1":"FFFFFF","tx1":"000000","bg1":"FFFFFF","dk2":"1F497D",
           "lt2":"EEECE1","accent1":"4F81BD","accent2":"C0504D","accent3":"9BBB59",
           "accent4":"8064A2","accent5":"4BACC6","accent6":"F79646","hlink":"0000FF"}
MAX_XML = 32*1024*1024
STRICT = ((b"http://purl.oclc.org/ooxml/drawingml/main",A[1:-1].encode()),
          (b"http://purl.oclc.org/ooxml/presentationml/main",P[1:-1].encode()),
          (b"http://purl.oclc.org/ooxml/officeDocument/relationships",REL.encode()),
          (b"http://purl.oclc.org/ooxml/officeDocument/math",M[1:-1].encode()))


def read_xml(data):
    if len(data)>MAX_XML or re.search(rb"<!\s*(DOCTYPE|ENTITY)",data.replace(b"\0",b""),re.I):
        raise ValueError("无法读取不安全或过大的 XML 部件")
    if b"purl.oclc.org/ooxml/" in data:
        for old,new in STRICT:data=data.replace(old,new)
    root=ET.fromstring(data)
    stack=[(root,0)]
    while stack:
        node,depth=stack.pop()
        if depth>128:raise ValueError("演示文稿嵌套过深")
        stack.extend((c,depth+1) for c in node)
    return root


def children(node):
    """Keep one branch of AlternateContent, including editable embedded math."""
    for child in node:
        if child.tag!=MC+"AlternateContent":
            yield child
            continue
        choices=child.findall(MC+"Choice")
        preferred=next((v for v in choices if v.find(".//"+M+"oMath") is not None),None)
        if preferred is None:
            preferred=next((v for v in choices if len(v)),child.find(MC+"Fallback"))
        if preferred is not None:
            # A VML choice can point at an OLE server but carry no usable preview.
            # Take the matching embedded preview; never render both branches.
            ole=preferred.find(P+"oleObj")
            fallback=child.find(MC+"Fallback")
            alternate=fallback.find(P+"oleObj") if fallback is not None else None
            if (ole is not None and alternate is not None and ole.get(R+"id")
                    and ole.get(R+"id")==alternate.get(R+"id")
                    and ole.find(".//"+A+"blip") is None and alternate.find(".//"+A+"blip") is not None):
                preferred=fallback
            yield from children(preferred)


def active_tree(root):
    for parent in list(root.iter()):
        if any(c.tag==MC+"AlternateContent" for c in parent):
            parent[:]=list(children(parent))
    return root


def get_meta(node):
    meta=node.find("./*/{*}cNvPr")
    return meta if meta is not None else ET.Element(P+"cNvPr")


def placeholder(node):
    if node is None:return None
    return node.find("./*/{*}nvPr/{*}ph")


def ph_type(ph):
    return ph.get("type","obj") if ph is not None else ""


def find_in(chain, path):
    for node in reversed(chain):
        if node is not None:
            value=node.find(path)
            if value is not None:return value
    return None


def layout_box(transform):
    off=transform.find("{*}off")
    ext=transform.find("{*}ext")
    def v(obj,key):return num(obj.get(key))/EMU if obj is not None else 0
    return (v(off,"x"),v(off,"y"),v(ext,"cx"),v(ext,"cy"),
            num(transform.get("rot"))/60000,yes(transform.get("flipH")),yes(transform.get("flipV")))


def group_matrix(parent,xfrm):
    if xfrm is None:return parent
    x,y,w,h,r,fx,fy=layout_box(xfrm)
    offset=xfrm.find("{*}chOff")
    size=xfrm.find("{*}chExt")
    # Some producers omit a zero child origin. Child extents can still be in local units.
    child_x=num(offset.get("x"))/EMU if offset is not None else 0
    child_y=num(offset.get("y"))/EMU if offset is not None else 0
    cw=num(size.get("cx"))/EMU if size is not None else w
    ch=num(size.get("cy"))/EMU if size is not None else h
    return parent.group(x,y,w,h,child_x,child_y,cw,ch,r,fx,fy)


class OpenXML:
    def __init__(self, source, materials):
        self.assets=materials
        self.archive=ZipFile(source)
        self.messages=set()
        self.lock=threading.RLock()
        self.static={}
        self.links={}
        self.external={}
        try:
            files=self.archive.infolist()
            check(len(files)<=50000 and sum(f.file_size for f in files)<=3*1024**3,
                  "文件包含过多部件或解压后过大")
            check(not any(f.flag_bits&1 for f in files),"请先解密 PPTX 文件")
            self.index={f.filename.lower():f.filename for f in files}
            check(len(files)==len({f.filename for f in files}),"PPTX 包含同名部件")
            self.main=self.linked("","officeDocument") or "ppt/presentation.xml"
            self.root=self.xml(self.main)
            check(tag(self.root)=="presentation","不是有效的 PPTX 演示文稿")
            self.defaults=self.root.find(P+"defaultTextStyle")
            size=self.root.find(P+"sldSz")
            self.width=fixed(num(size.get("cx"))/EMU) if size is not None else 720
            self.height=fixed(num(size.get("cy"))/EMU) if size is not None else 540
            self.page_paths=[self.path(self.main,t.get(R+"id")) for t in
                             self.root.findall("./"+P+"sldIdLst/"+P+"sldId")]
            check(all(self.page_paths),"幻灯片引用丢失")
            self.count=len(self.page_paths)
        except BaseException:
            self.archive.close()
            raise

    def close(self):
        self.archive.close()

    def data(self, path, limit=256*1024**2):
        self.assets.check()
        if not path or path not in self.archive.NameToInfo:raise ValueError("文稿缺少部件 "+str(path)[:100])
        info=self.archive.getinfo(path)
        check(info.file_size<=limit,"文稿部件过大")
        return self.archive.read(info)

    def xml(self,path):
        if not path:return None
        with self.lock:
            if path in self.static:return self.static[path]
        node=active_tree(read_xml(self.data(path,MAX_XML)))
        if not path.startswith(("ppt/slides/","ppt/notesSlides/")):
            with self.lock:
                if len(self.static)<256:self.static[path]=node
        return node

    def relations(self,doc):
        with self.lock:
            if doc in self.links:return self.links[doc]
        parent,leaf=posixpath.split(doc)
        rel=posixpath.join(parent,"_rels",leaf+".rels")
        result={}
        if rel in self.archive.NameToInfo:
            for item in read_xml(self.data(rel,MAX_XML)):
                if item.get("TargetMode","").lower()=="external":
                    if item.get("Type","").endswith(("/video","/media")):
                        self.external[(doc,item.get("Id"))]=clip_name(item.get("Target",""))
                    continue
                value=item.get("Target","").replace("\\","/")
                path=posixpath.normpath(value.lstrip("/") if value.startswith("/") else posixpath.join(parent,value))
                if path.startswith("../") or ":" in path:continue
                name=self.index.get(path.lower()) or self.index.get(unquote(path).lower())
                if name:result[item.get("Id")]=(item.get("Type","").rsplit("/",1)[-1],name)
        with self.lock:self.links[doc]=result
        return result

    def path(self,part,rid):
        return self.relations(part).get(rid,("",""))[1] if part else ""

    def linked(self,part,role):
        return next((name for k,name in self.relations(part).values() if k==role),"")

    def page(self,index):
        self.assets.check()
        return XMLPage(self,index).load()


class XMLPage:
    def __init__(self,reader,index):
        self.reader=reader
        self.n=index+1
        self.part=reader.page_paths[index]
        self.layout=reader.linked(self.part,"slideLayout")
        self.master=reader.linked(self.layout,"slideMaster") if self.layout else ""
        self.parts=[p for p in (self.master,self.layout,self.part) if p]
        self.sources={p:reader.xml(p) for p in self.parts}
        self.xml=self.sources[self.part]
        self.theme=dict(DEFAULT)
        self.style={}
        self.messages=set()
        self.page=slide(f"第 {self.n} 页")
        self.page.update(transition="none",transitionDuration=.5)
        self.groups={}
        self.serial=0
        self.titles=[]
        self.link_map={}
        self.read_theme()

    def warn(self,message):
        self.messages.add(f"第 {self.n} 页{message}")

    def read_theme(self):
        r=self.reader
        path=r.linked(self.master,"theme") if self.master else ""
        path=path or r.linked(r.main,"theme")
        self.theme_path=path
        for p in [path,*(r.linked(doc,"themeOverride") for doc in self.parts)]:
            if not p:continue
            node=r.xml(p)
            if node is None:continue
            scheme=node.find(".//"+A+"clrScheme")
            if scheme is not None:
                for child in scheme:
                    if len(child):
                        self.theme[tag(child)]=color(child[0],self.theme)[0][1:]
            for prefix,kind in (("mj","majorFont"),("mn","minorFont")):
                fonts=node.find(".//"+A+kind)
                if fonts is None:continue
                for name,part in (("latin","lt"),("ea","ea"),("cs","cs")):
                    info=fonts.find(A+name)
                    face=info.get("typeface") if info is not None else None
                    if not face and name=="ea":
                        face=next((x.get("typeface") for x in fonts.findall(A+"font") if x.get("script")=="Hans"),"")
                    if face:self.theme["+"+prefix+"-"+part]=face
            for name in ("lnStyleLst","fillStyleLst","bgFillStyleLst","effectStyleLst"):
                v=node.find(".//"+A+name)
                if v is not None:self.style[name]=list(v)
        for doc in self.sources.values():
            for mapping in (doc.find(P+"clrMap"),doc.find(".//"+A+"overrideClrMapping")):
                if mapping is not None:
                    self.theme.update({k:self.theme[v] for k,v in mapping.attrib.items() if v in self.theme})
        self.theme.setdefault("bg2",self.theme["lt2"])
        self.theme.setdefault("tx2",self.theme["dk2"])

    def style_ref(self,ref,*,line=False,bg=False):
        if ref is None:return None,self.theme
        index=int(num(ref.get("idx")))
        if index<=0 or index==1000:return None,self.theme
        theme=self.theme
        if len(ref):
            theme={**theme,"phClr":color(ref[0],self.theme)[0][1:]}
        name="lnStyleLst" if line else "bgFillStyleLst" if index>1000 else "fillStyleLst"
        styles=self.style.get(name,[])
        slot=index%1000-1
        if 0<=slot<len(styles):return styles[slot],theme
        return ref,theme

    def inherited(self,part,node):
        chain=[node]
        ph=placeholder(node)
        if part!=self.part or ph is None:return chain
        for key in (self.layout,self.master):
            if not key:continue
            candidates=[(item,placeholder(item))for item in self.sources[key].findall("./{*}cSld/{*}spTree/{*}sp")]
            kind=ph_type(ph)
            if key==self.layout:
                match=next((t for t,h in candidates if h is not None and h.get("idx","0")==ph.get("idx","0")),None)
            else:
                role="title" if kind=="ctrTitle" else "body" if kind in ("obj","subTitle","chart","tbl","pic","dgm") else kind
                match=next((t for t,h in candidates if h is not None and ph_type(h)==role),None)
            if match is not None:
                chain.insert(0,match)
                ph=placeholder(match)
        return chain

    def media(self,node,doc):
        linked=None
        found=False
        for item in node.findall("./*/{*}nvPr//*"):
            if tag(item) not in ("videoFile","audioFile","media","wavAudioFile"):continue
            found=True
            rid=item.get(R+"embed") or item.get(R+"link")
            path=self.reader.path(doc,rid)
            if path:
                suffix=PurePosixPath(path).suffix.lower()
                if suffix in SUPPORTED or suffix in MIME:
                    return path,suffix,False
            else:linked=linked or self.reader.external.get((doc,rid))
        if linked:return linked,PurePosixPath(linked).suffix.lower(),True
        if found:self.warn("音视频未嵌入或格式不可用，请核对原文件。")
        return None

    def add_media(self,obj,source):
        path,suffix,linked=source
        materials=self.reader.assets
        if linked and materials.media_dir is None:
            self.warn(f"外链视频「{path}」未嵌入。把视频放在原稿旁，在设置中启用同目录视频后重新转换。")
            return
        try:
            value=local_clip(materials.media_dir,path) if linked else self.reader.data(path)
            if not value:
                self.warn(f"未找到同目录视频「{path}」，保留原封面。")
                return
            if suffix in (".mp4",".m4v") and value[4:8]==b"ftyp":
                # Keep the original stream even when a browser-safe copy is needed.
                original=materials.put("video/mp4",value)
                try:
                    mime,asset=materials.movie(value,suffix)
                except InterruptedError:
                    raise
                except (ValueError,OSError):
                    mime,asset="video/mp4",original
                    self.warn(f"「{posixpath.basename(path)}」已保留原视频。本机无法转换旧编码，部分播放器可能只有声音。")
                if asset!=original:
                    obj["pptOriginalMedia"]=original
                    self.warn(f"「{posixpath.basename(path)}」使用旧编码，已保留原视频，并生成 H.264 播放副本。")
            elif suffix in (".wmv",".avi",".m4v") or linked:
                mime,asset=materials.movie(value,suffix)
            else:
                mime=MIME[suffix]
                asset=materials.put(mime,value)
        except InterruptedError:
            raise
        except (ValueError,OSError) as exc:
            self.warn(f"媒体「{posixpath.basename(path)}」未能嵌入，保留原封面（{exc.__class__.__name__}）。")
            return
        if obj.get("asset"):obj["poster"]=obj["asset"]
        obj.update(type=mime.split("/")[0],asset=asset)
        if linked:
            obj["pptRelinked"]=True
            self.warn(f"已补入同目录视频「{path}」，请确认内容与原件一致。")

    def image(self,blip,doc,w,h):
        if blip is None:return ""
        path=self.reader.path(doc,blip.get(R+"embed") or blip.get(R+"link"))
        if not path:
            self.warn("的外部图片未嵌入，未访问外部链接。")
            return ""
        try:
            return self.reader.assets.picture(self.reader.data(path),w,h)
        except ValueError as e:
            self.warn(f"图片 {posixpath.basename(path)[:60]} 无法还原（{e}）。")
            return ""

    def background(self):
        for part in reversed(self.parts):
            node=self.sources[part].find("./{*}cSld/{*}bg")
            if node is None:continue
            ref=node.find("{*}bgRef")
            if ref is not None:
                fill,theme=self.style_ref(ref,bg=True)
                if fill is None and len(ref):
                    self.page["background"]=color(ref[0],self.theme,"FFFFFF")[0]
                    return
            else:
                fill,theme=get_fill(node.find("{*}bgPr")),self.theme
            if tag(fill)=="blipFill":
                asset=self.image(fill.find(A+"blip"),part if ref is None else self.theme_path,
                                 self.reader.width,self.reader.height)
                if asset:
                    self.page["backdrop"]=asset
                    tile=fill.find(A+"tile")
                    if tile is not None:
                        size=self.reader.assets.tile(asset,*(num(tile.get(k),100000,1,10000000)/100000
                                                            for k in ("sx","sy")))
                        if size:self.page["pptTile"]=size
            else:
                value=paint(fill,theme)
                if "color"in value:self.page["background"]=value["color"]
                if "stops"in value:self.page["pptBackground"]=value
            return

    def object_key(self,meta,prefix):
        self.serial+=1
        raw=meta.get("id","")
        sid=(raw if re.fullmatch(r"[0-9]{1,18}",raw) else f"x{self.serial}")
        key=f"{prefix}-{sid}"
        if key in self.page["elements"]:key+=f"-{self.serial}"
        return key

    def text(self,obj,chain,body,table,ph):
        kind=ph_type(ph)
        default=self.reader.defaults
        is_title=kind in ("title","ctrTitle")
        named="titleStyle" if is_title else "bodyStyle" if kind and kind not in ("dt","ftr","sldNum") else "otherStyle"
        styles=[default]
        if self.master:
            styles.append(self.sources[self.master].find("./{*}txStyles/{*}"+named))
        ancestors=[]
        for t in chain[:-1]:
            styles.append(t.find("./{*}txBody/{*}lstStyle"))
            ancestors.append(t.find("./{*}txBody/{*}bodyPr"))
        extra={}
        ref=find_in(chain,"./{*}style/{*}fontRef")
        if ref is not None:
            if len(ref):extra["color"]=color(ref[0],self.theme)[0]
            group="+mj-" if ref.get("idx")=="major" else "+mn-"
            extra["font"]=self.theme.get(group+"ea","宋体")
            extra["latin"]=self.theme.get(group+"lt","Calibri")
        if table is not None:
            doc=table_body(table,self.theme,page_num=self.n,width=obj["w"],height=obj["h"])
        else:
            doc=text_body(body,self.theme,inherit=styles,anchors=ancestors,page_num=self.n,fallback=extra)
        if not apply_text(obj,doc):return False
        if body is not None:
            props=body.find("{*}bodyPr")
            warp=body.find("./{*}bodyPr/{*}prstTxWarp")
            kind=warp.get("prst","") if warp is not None else ""
            if (props is not None and yes(props.get("fromWordArt"))) or kind in (
                    "textWave1","textWave2","textCurveDown","textCurveUp","textFadeUp","textFadeDown"):
                # Classic WordArt has already scaled its glyphs to the supplied
                # frame. Reusing ordinary text padding can reduce a single letter
                # to less than half size a second time.
                obj["pptWordArt"]=True
                doc.update(insets=[0,0,0,0],wrap=False,vertical="middle",fit=True)
            if kind and kind not in ("textNoShape","textPlain"):
                obj["pptTextWarp"]=kind[:64]
                self.warn(f"艺术字 {obj['name'][:56]} 保留可编辑文字，弯曲效果采用近似排版。")
        title=re.sub(r"\s+"," ",obj["text"]).strip()
        if title:self.titles.append((0 if is_title else 1,obj["y"],title))
        return True

    def appearance(self,obj,chain,shape,doc,has_text):
        props=[q.find("{*}spPr") for q in chain]
        geom=find_in(chain,"./{*}spPr/{*}prstGeom")
        custom=find_in(chain,"./{*}spPr/{*}custGeom")
        name=geom.get("prst","rect") if geom is not None else "rect"
        if tag(shape)=="cxnSp" and geom is None:name="line"
        if has_text:shape_text_insets(obj,name)
        fill=next((t for t in map(get_fill,reversed(props)) if t is not None),None)
        theme=self.theme
        if fill is None:
            fill,theme=self.style_ref(find_in(chain,"./{*}style/{*}fillRef"))
        background=paint(fill,theme)
        line,theme=self.style_ref(find_in(chain,"./{*}style/{*}lnRef"),line=True)
        border=stroke(find_in(chain,"./{*}spPr/{*}ln"),self.theme,stroke(line,theme))
        if tag(fill)=="blipFill":
            asset=self.image(fill.find(A+"blip"),doc,obj["w"],obj["h"])
            if asset:
                if has_text:obj.update(poster=asset,pptDecoration=[0,0,1,1])
                else:obj.update(type="image",asset=asset)
        if not has_text and obj["type"]!="image":
            obj["type"]="ellipse" if name in ("flowChartConnector","ellipse") else "line" if name in ("line","lineInv","straightConnector1") else "rect"
        if not (background or border):
            return
        w,h=obj["w"],obj["h"]
        if background.get("color") and background.get("alpha",1)==1:
            obj["fill"]=background["color"]
        if name=="rect" and not border and obj["fill"]!="transparent" and custom is None:
            return
        if custom is not None:paths=custom_paths(custom,w,h)
        else:
            mods={node.get("name"):num(node.get("fmla","").split(" ")[-1])
                  for node in geom.findall("./{*}avLst/{*}gd")} if geom is not None else {}
            paths=preset(name,w,h,mods)
        if paths:
            obj["pptDrawing"]=dict(width=w,height=h,paint=background,stroke=border,
                                   paths=paths,base=obj["fill"],name=name)

    def picture(self,obj,node,part):
        placement=node.find(".//{*}blipFill")
        if placement is None:return False
        asset=self.image(placement.find("{*}blip"),part,obj["w"],obj["h"])
        if not asset:return False
        obj.update(type="image",asset=asset)
        crop=placement.find("{*}srcRect")
        if crop is not None:
            ratios=[fixed(num(crop.get(k),0,-5000000,5000000)/100000) for k in ("l","t","r","b")]
            if any(ratios):obj["pptCrop"]=ratios
        replace=placement.find(".//{*}clrChange")
        if replace is not None and len(replace)>=2 and len(replace[0]) and len(replace[1]):
            before,_=color(replace[0][0],self.theme)
            after,opacity=color(replace[1][0],self.theme)
            if before==after and opacity==0:obj["pptChroma"]=before
        lum=placement.find(".//{*}lum")
        if lum is not None:
            obj["pptLuminance"]=[num(lum.get(k),0,-100000,100000)/100000 for k in ("bright","contrast")]
        geometry=node.find("./{*}spPr/{*}prstGeom")
        if geometry is not None and geometry.get("prst")=="ellipse":obj["pptRound"]=True
        alpha=placement.find(".//{*}alphaModFix")
        if alpha is not None:obj["pptOpacity"]=num(alpha.get("amt"),100000,0,100000)/100000
        return True

    def legacy(self,obj,ole,part):
        name=ole.get("progId","")
        source=self.reader.path(part,ole.get(R+"id"))
        payload=None
        if source and self.reader.archive.getinfo(source).file_size<=8*1024**2:
            if name.casefold().startswith("word.document"):
                from ppt_native_word import attach
                if attach(obj,self.reader.data(source,8*1024**2)):return
            elif re.search(r"equation|mathtype",name,re.I):
                payload=self.reader.data(source,8*1024**2)
        if re.search(r"equation|mathtype",name,re.I):
            markup=self.reader.assets.formula(payload) if payload else None
            if markup:
                obj["pptEquationSource"]="ole"
            elif obj.get("asset"):
                from ppt_equation_recovery import from_metafile
                blip=ole.find(".//"+A+"blip")
                preview=self.reader.path(part,blip.get(R+"embed")) if blip is not None else ""
                if preview and preview.lower().endswith(".wmf"):
                    recovered=from_metafile(self.reader.data(preview))
                    if recovered:
                        markup,obj["pptEquationSource"]=recovered
                        if obj["pptEquationSource"]=="metafile-text":
                            self.warn("部分旧公式由矢量文字记录还原为 OMML，保留原图，编辑前请核对上下标。")
            if markup:
                equation=ET.fromstring(markup)
                obj.update(type="formula",text=input_for_omml(equation),omml=markup)
                if obj.get("asset"):
                    obj["original"]={k:obj[k] for k in ("type","omml","text","size","color","font","bold","fill")}
                return
            self.warn(f"旧式公式 {obj['name']} 保留原始预览，无法还原为可编辑 OMML。")
        elif name:
            self.warn(f"嵌入的 {name[:70]} 以预览显示，未运行外部程序。")

    def data_chart(self,node,part,obj):
        from ppt_native_chart import chart
        link=node.find(".//{*}chart")
        if link is None:return False
        source=self.reader.path(part,link.get(R+"id"))
        if not source:return False
        try:
            return chart(self.reader.xml(source),obj,self.theme,self.warn)
        except (ValueError,ET.ParseError,OverflowError) as error:
            self.warn(f"图表无法完整读取（{str(error)[:50]}），请核对预览。")
            return False

    def diagram(self,child,doc,matrix,prefix,group):
        ids=child.find(".//{*}relIds")
        if ids is None:return False
        data=self.reader.path(doc,ids.get(R+"dm"))
        drawing=self.reader.linked(data,"diagramDrawing") if data else ""
        if not drawing and data:
            candidate=data.replace("/data","/drawing")
            if candidate!=data and candidate in self.reader.archive.NameToInfo:drawing=candidate
        if not drawing:return False
        xml=self.reader.xml(drawing)
        tree=xml.find(".//{*}spTree")
        if tree is None:return False
        off=child.find("./{*}xfrm/{*}off")
        if off is not None:
            matrix=matrix@Matrix.translate(num(off.get("x"))/EMU,num(off.get("y"))/EMU)
        self.walk(tree,drawing,matrix,prefix+"d",group)
        return True

    def walk(self,tree,part,matrix,prefix,parent_group=None,*,inherited=False,level=0):
        if tree is None:return
        check(level<64,"组合图形层次过多")
        for node in children(tree):
            k=tag(node)
            if k not in ("sp","pic","cxnSp","grpSp","graphicFrame","contentPart"):continue
            self.reader.assets.check()
            ph=placeholder(node)
            if inherited and ph is not None:
                # Unpopulated layout placeholders are instructions rather than visible content.
                continue
            meta=get_meta(node)
            key=self.object_key(meta,prefix)
            if k=="grpSp":
                group=node.find("./{*}grpSpPr/{*}xfrm")
                self.walk(node,part,group_matrix(matrix,group),prefix,key,inherited=inherited,level=level+1)
                continue
            if k=="graphicFrame" and self.diagram(node,part,matrix,prefix,key):continue
            chain=self.inherited(part,node)
            # A graphicFrame stores xfrm directly, while a placeholder in
            # the inherited layout stores spPr/xfrm. Prefer the local node.
            trans=next((t for source in reversed(chain)
                        for t in (source.find("./{*}xfrm"),source.find("./{*}spPr/{*}xfrm"))
                        if t is not None),None)
            if trans is None:trans=node.find(".//{*}xfrm")
            if trans is None:
                self.warn(f"对象 {meta.get('name','')[:60]} 缺少尺寸，按占位区域显示。")
                box=dict(x=0,y=0,w=self.reader.width,h=self.reader.height,rotation=0)
            else:
                box=matrix.box(*layout_box(trans))
            obj=element("rect",name=(meta.get("name") or "对象")[:500],color="#000000",**box)
            if yes(meta.get("hidden")):obj["pptHidden"]=True
            if inherited:obj["pptMaster"]=True
            shadow=node.find("./{*}spPr/{*}effectLst/{*}outerShdw")
            if shadow is not None and len(shadow):
                angle=math.radians(num(shadow.get("dir"))/60000)
                distance=num(shadow.get("dist"),0,0,2540000)/EMU
                col,opacity=color(shadow[0],self.theme)
                obj["pptShadow"]=[fixed(distance*math.cos(angle)),fixed(distance*math.sin(angle)),
                                  fixed(num(shadow.get("blurRad"),0,0,2540000)/EMU),col,opacity]
            if parent_group:obj["group"]=parent_group
            if meta.get("descr"):obj["altText"]=meta.get("descr")[:2000]
            click=meta.find("{*}hlinkClick")
            if click is not None:
                to=self.reader.path(part,click.get(R+"id"))
                if to in self.reader.page_paths:
                    pos=self.reader.page_paths.index(to)
                    obj.update(pptJump=pos,pptJumpId=f"p{pos+1}")
                elif click.get("action","").startswith("ppaction://hlinkfile"):
                    self.warn("外部文件链接不会自动打开，请在演示前核对。")
                elif click.get("action","").startswith("ppaction://hlinkshowjump?jump="):
                    obj["pptJump"]=click.get("action").split("=")[-1][:30]
            table=node.find(".//{*}tbl")
            raw=node.find("{*}txBody")
            has_text=False
            if table is not None or raw is not None:
                has_text=self.text(obj,chain,raw,table,ph)
            ole=node.find(".//{*}oleObj")
            if k=="pic" or ole is not None:
                self.picture(obj,node,part)
                if ole is not None:self.legacy(obj,ole,part)
                media=self.media(node,part)
                if media:
                    self.add_media(obj,media)
                elif k=="pic" and not obj.get("asset"):
                    self.warn(f"图片 {obj['name']} 没有可用的嵌入内容。")
            elif table is None:
                self.appearance(obj,chain,node,part,has_text)
            if k=="graphicFrame" and ole is None and table is None:
                if not self.data_chart(node,part,obj) and not self.picture(obj,node,part):
                    self.warn(f"对象 {obj['name']} 无预览，请核对源文件。")
            add_element(self.page,obj,key)
            check(len(self.page["order"])<=5000,"单页对象过多")

    def notes(self):
        note=self.reader.linked(self.part,"notesSlide")
        if not note:return ""
        notes=self.reader.xml(note)
        parts=[]
        for shape in notes.findall(".//{*}sp"):
            if ph_type(placeholder(shape)) not in ("body",""):continue
            for line in shape.findall("./{*}txBody/{*}p"):
                parts.append("".join(t.text or "" for t in line.findall(".//{*}t")))
        return CLEAN.sub("","\n".join(parts)).strip()[:200000]

    def load(self):
        self.background()
        for i,part in enumerate(self.parts):
            inherited=part!=self.part
            if part==self.master and (self.xml.get("showMasterSp") in ("0","false") or
                    (self.layout and self.sources[self.layout].get("showMasterSp") in ("0","false"))):continue
            tree=self.sources[part].find("./{*}cSld/{*}spTree")
            prefix=("m"+str(i)) if inherited else ("s"+str(self.n))
            self.walk(tree,part,Matrix(),prefix,inherited=inherited)
        page=self.page
        named=self.xml.find("{*}cSld")
        title=(named.get("name","").strip() if named is not None else "")
        if not title and self.titles:title=min(self.titles,key=lambda a:a[:2])[2]
        if title:page["title"]=title[:120]
        page["notes"]=self.notes()
        if self.xml.get("show") in ("0","false"):page["pptSkip"]=True
        self.messages.update(restore(self.xml,page,self.n))
        attach_motion(self.xml,page,self.n)
        self.transition()
        return page,self.messages

    def transition(self):
        transition=self.xml.find("{*}transition")
        if transition is None:return
        if not any(k.rsplit("}",1)[-1]=="dur" for k in transition.attrib):
            self.page["transitionDuration"]={"slow":1.5,"med":1,"fast":.5}.get(transition.get("spd"),.5)
        if not len(transition):return
        effect=transition[0]
        variant=effect.get("dir","l")
        orientation={"l":"Left","r":"Right","u":"Up","d":"Down","lu":"LeftUp","ru":"RightUp",
                     "ld":"LeftDown","rd":"RightDown"}.get(variant,"Left")
        choices={"blinds":"Blinds"+("Vertical" if variant=="vert" else "Horizontal"),
                 "checker":"Checkerboard"+("Down" if variant=="vert" else "Across"),
                 "randomBar":"RandomBars"+("Vertical" if variant=="vert" else "Horizontal"),
                 "pull":"Uncover"+orientation, "circle":"CircleOut", "diamond":"DiamondOut",
                 "cover":"Cover"+orientation, "cube":"Cube"+orientation,"dissolve":"Dissolve",
                 "wedge":"Wedge","newsflash":"Newsflash","random":"Random",
                 "wheel":"Wheel"+effect.get("spokes","1")+("Spoke" if effect.get("spokes","1")=="1" else "Spokes"),
                 "fade":"Fade" if yes(effect.get("thruBlk")) else "FadeSmoothly",
                 "prism":("Box" if yes(effect.get("isInverted")) else "Cube")+orientation,
                 "vortex":"Vortex"+orientation}
        kind=tag(effect)
        name="page-"+choices.get(kind,"")
        if name in CATALOG["transitions"]:
            self.page["transition"]=name
            self.messages.discard(f"第 {self.n} 页切换 {kind} 使用淡入替代。")
