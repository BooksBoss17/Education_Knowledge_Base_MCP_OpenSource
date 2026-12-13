"""PowerPoint 97–2003 reader built on the published MS-PPT and MS-ODRAW record layouts."""
from __future__ import annotations

import math
import re
import threading
from collections import defaultdict
from io import BytesIO
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree as ET

from deck import slide,element,add_element,check,valid_path
from equations import input_for_omml
from motion import NATIVE_EFFECT,CATALOG
from ppt_native_draw import Matrix,fixed,num,EMU,preset,path_data,shape_text_insets
from ppt_native_btext import (BASIC, master_styles,records_for,decode_piece,shape_xml,formatted_text,
                              unicode_text,safe_font,CLEAN)
from ppt_native_ooxml import DEFAULT, read_xml
from ppt_native_records import Streams,bit,unpack,dword,word,signed,properties
from ppt_native_text import apply_text

KINDS={1:"rect",2:"roundRect",3:"ellipse",4:"diamond",5:"triangle",6:"rtTriangle",
       7:"parallelogram",8:"trapezoid",9:"hexagon",10:"octagon",11:"plus",12:"star5",
       13:"rightArrow",14:"rightArrow",15:"homePlate",16:"cube",17:"wedgeRectCallout",
       19:"arc",20:"line",32:"straightConnector1",33:"bentConnector2",34:"bentConnector3",
       37:"curvedConnector2",38:"curvedConnector3",56:"pentagon",57:"irregularSeal1",
       62:"wedgeRectCallout",63:"wedgeRoundRectCallout",64:"wedgeRectCallout",
       66:"leftArrow",67:"downArrow",68:"upArrow",69:"leftRightArrow",70:"upDownArrow",
       71:"irregularSeal1",76:"quadArrow",77:"leftArrowCallout",78:"rightArrowCallout",
       85:"bevel",87:"rightBracket",88:"leftBrace",89:"rightBrace",95:"blockArc",
       106:"cloudCallout",108:"ellipse",128:"rect",202:"rect"}
ARROWS={1:"triangle",2:"stealth",3:"diamond",4:"oval",5:"arrow"}
DASH={1:"sysDash",2:"sysDot",3:"sysDashDot",4:"sysDashDotDot",5:"dot",6:"dash",7:"lgDash",8:"dashDot",9:"lgDashDot",10:"lgDashDotDot"}


def scheme(sl):
    scheme=next((v for v in sl.children() if v.code==0x7f0 and v.instance==1 and len(v.data)>=32),None)
    if not scheme:return BASIC[:]
    return ["#"+bytes(scheme.data[k:k+3]).hex().upper() for k in range(0,32,4)]


def rgb(col,palette):
    index=col&255
    if col&0x08000000 and index<len(palette):return palette[index]
    if col&0x10000000:
        return "#FFFFFF" if index in (5,14,20,24,240,241) else "#000000"
    return "#"+bytes([col&255,(col>>8)&255,(col>>16)&255]).hex().upper()


def options(sp):
    return properties(sp) if sp is not None else {}


def box_of(sp,props):
    atom=sp.find(0xf00a)
    if atom is None:return None
    flags=dword(atom.data,4)
    client=sp.find(0xf010)
    child=sp.find(0xf00f)
    if child and len(child.data)>=16:
        x,y,r,b=unpack("4i",child.data)
    elif client and len(client.data)==16:
        # RectStruct has a different coordinate order from SmallRectStruct.
        x,y,r,b=unpack("4i",client.data)
    elif client and len(client.data)==8:
        y,x,r,b=unpack("4h",client.data)
    else:return None
    angle=signed(props.get(4,0))/65536
    x,y,w,h=min(x,r),min(y,b),abs(r-x),abs(b-y)
    if 45<=angle%180<135:
        x,y,w,h=x+(w-h)/2,y+(h-w)/2,h,w
    fx,fy=bool(flags&64),bool(flags&128)
    # The binary anchor mirrors in the parent coordinate system. Moving
    # the reflection to local coordinates reverses the rotation exactly once.
    return x,y,w,h,-angle if fx!=fy else angle,fx,fy


def freeform(props,w,h):
    vertices=props.get(325)
    segments=props.get(326)
    if not isinstance(vertices,memoryview) or len(vertices)<6:return []
    n,_,size=unpack("HHH",vertices)
    if size==0xfff0:size=4
    if size not in (4,8) or n<2 or 6+size*n>len(vertices):return []
    left=signed(props.get(320,0));top=signed(props.get(321,0))
    sx=w/max(.01,signed(props.get(322,21600))-left)
    sy=h/max(.01,signed(props.get(323,21600))-top)
    coords=[unpack("ii" if size==8 else "hh",vertices,6+k*size)for k in range(n)]
    points=[((x-left)*sx,(y-top)*sy)for x,y in coords]
    if not isinstance(segments,memoryview) or len(segments)<6:
        return [{"d":path_data("M",*(c for pt in points for c in pt))}]
    count=word(segments)
    index=0;commands=[]
    for k in range(min(count,(len(segments)-6)//2)):
        item=word(segments,6+k*2)
        cmd=item>>13
        times=item&8191
        if cmd==4:break
        if cmd==3:commands.append("Z");continue
        if cmd>=5:continue
        step=3 if cmd==1 else 1
        for _ in range(max(1,times)):
            if index+step>len(points):break
            commands.append(path_data({0:"L",1:"C",2:"M"}[cmd],*(c for pt in points[index:index+step] for c in pt)))
            index+=step
    if not commands:return []
    return [{"d":"".join(commands)}]


def brush(props,palette):
    value=rgb(props.get(385,0x08000004),palette)
    alpha=fixed(min(1,props.get(386,65536)/65536))
    if props.get(384,0) in (4,5,6,7,8):
        back=rgb(props.get(387,0x08000000),palette)
        other=fixed(min(1,props.get(388,65536)/65536))
        entries=[]
        colors=props.get(407)
        if isinstance(colors,memoryview) and len(colors)>=6:
            for i in range(min(word(colors),(len(colors)-6)//8)):
                v,f=unpack("II",colors,6+i*8)
                entries.append([fixed(f/65536),rgb(v&0xffffff,palette),alpha])
        return dict(stops=entries or [[0,value,alpha],[1,back,other]],angle=90-signed(props.get(395,0))/65536,
                    radial=props.get(384)==6)
    return dict(color=value,alpha=alpha)


def decorate(obj,props,palette,shape):
    name=KINDS.get(shape,"rect")
    shape_text_insets(obj,name)
    line=name in ("line","straightConnector1","bentConnector2","bentConnector3","curvedConnector2","curvedConnector3")
    text=obj["type"] in ("text","formula")
    has_fill=bit(props,447,16,not line and shape not in (75,202)) and not line
    has_line=bit(props,511,8,shape not in (75,202)) and props.get(459,1)>0
    background=brush(props,palette) if has_fill and props.get(384,0)!=3 else {}
    outline={}
    if has_line:
        outline=dict(width=fixed(props.get(459,9525)/EMU),color=rgb(props.get(448,0x08000001),palette),
                     alpha=fixed(min(1,props.get(449,65536)/65536)),dash=DASH.get(props.get(462)),
                     headEnd=ARROWS.get(props.get(464)),tailEnd=ARROWS.get(props.get(465)))
    if not text and not obj.get("asset"):
        obj["type"]="ellipse" if shape==3 else "line" if line else "rect"
    if background.get("alpha")==1 and background.get("color"):obj["fill"]=background["color"]
    if not outline and not background:return
    if shape in (1,202) and obj["fill"]!="transparent" and not outline:return
    w,h=obj["w"],obj["h"]
    paths=freeform(props,w,h) if shape==0 else []
    if not paths:paths=preset(name,w,h)
    obj["pptDrawing"]=dict(brush=shape,width=w,height=h,paint=background,stroke=outline,
                           paths=paths,base=obj["fill"],name=name)


def text_effects(obj,shape,props,palette):
    # Preserve the original string and approximate the classic WordArt effect
    # with a curve and a bounded extrusion in slide units. No outlined image.
    warp={152:"textCurveUp",153:"textCurveDown",154:"textCascadeUp",155:"textCascadeDown",
          156:"textWave1",157:"textWave2",170:"textFadeUp",171:"textFadeDown"}.get(shape)
    if warp:obj["pptTextWarp"]=warp
    if not bit(props,703,8,False):return
    depth=max(0,min(36,signed(props.get(645,457200))/EMU))
    slope=signed(props.get(720,0xff790000))/65536
    skew=max(-1,min(1,signed(props.get(721,50))/100))
    distance=min(depth,max(0,min(obj["h"]*.22,obj["w"]*.15)))*skew
    if not distance:return
    angle=math.radians(slope)
    color=rgb(props[647],palette) if bit(props,703,2,False) and 647 in props else obj["color"]
    obj["pptExtrusion"]=[fixed(-math.cos(angle)*distance),fixed(math.sin(angle)*distance),color]


def shows_master_shapes(master):
    # A down-saved PPT may carry one Office 2007 layout that explicitly disables
    # the master drawing even though the older slide flags request inheritance.
    parts=[t for t in master.children() if t.code==0x41e]
    if len(parts)!=1 or len(parts[0].data)>8*1024**2:return True
    try:
        with ZipFile(BytesIO(parts[0].data)) as z:
            xml=[item for item in z.infolist() if "/slideLayouts/" in item.filename
                 and item.filename.endswith(".xml") and item.file_size<=8*1024**2]
            if len(xml)==1:
                return read_xml(z.read(xml[0])).get("showMasterSp") not in ("0","false")
    except (BadZipFile, ET.ParseError, ValueError, OSError):
        pass
    return True


class Binary:
    def __init__(self,path,materials):
        self.assets=materials
        self.source=Streams(path)
        self.count=len(self.source.lists[0])
        self.messages=set()
        atom=self.source.doc.find(0x3e9)
        check(atom and len(atom.data)>=8,"未找到 PPT 文档尺寸")
        self.width,self.height=(v/8 for v in unpack("ii",atom.data))
        env=self.source.doc.find(0x3f2)
        self.fonts={}
        self.defaults={}
        if env:
            for f in env.descend(0xfb7):
                self.fonts[f.instance]=safe_font(unicode_text(f.data[:64]).split("\0",1)[0])
            self.defaults=master_styles(env)
        self.masters={uid:sl for uid,sl,_ in self.source.lists[1]}
        self.master_enabled={id(node):shows_master_shapes(node) for node in self.masters.values()}
        self.notes={uid:(sl,txt) for uid,sl,txt in self.source.lists[2]}
        self.cache={}
        self.lock=threading.RLock()

    def close(self):
        self.cache.clear()

    def page(self,index):
        self.assets.check()
        return BinaryPage(self,index).load()


class BinaryPage:
    def __init__(self,reader,index):
        self.reader=reader
        self.n=index+1
        uid,self.slide,self.text_sections=reader.source.lists[0][index]
        check(self.slide.code==0x3ee,"PPT 页面引用无效")
        atom=self.slide.find(0x3ef)
        check(atom and len(atom.data)>=22,"PPT 页面参数无效")
        master_id,self.notes_id,self.flags=unpack("IIH",atom.data,12)
        self.master=reader.masters.get(master_id)
        self.palette=scheme(self.master if self.master and self.flags&2 else self.slide)
        self.theme={**DEFAULT,**{k:v[1:] for k,v in zip(("bg1","tx1","dk2","tx2","lt2","accent1","hlink","folHlink"),self.palette)}}
        # Style 4 is the document's default for non-placeholder shapes. A slide
        # master's title and body levels apply to their respective placeholders.
        self.styles={**master_styles(self.master),**reader.defaults}
        self.master_props={}
        if self.master:
            for sp in self.master.descend(0xf004):
                meta=sp.find(0xf00a)
                if meta:self.master_props[dword(meta.data)]=options(sp)
        self.page=slide(f"第 {self.n} 页")
        self.page["transition"]="none"
        self.ids=defaultdict(list)
        self.legacy=[]
        self.messages=set()
        self.titles=[]

    def warn(self,message):
        self.messages.add(f"第 {self.n} 页{message}")

    def image(self,index,obj):
        try:return self.reader.assets.picture(self.reader.source.image(index),obj["w"],obj["h"])
        except ValueError as e:
            self.warn(f"图片 {index} 无法读取（{e}）。")
            return None

    def background(self):
        source=self.master if self.master and self.flags&4 else self.slide
        self.page["background"]=self.palette[0]
        drawing=source.find(0x40c)
        if not drawing:return
        layer=drawing.find(0xf002)
        if not layer:return
        for bg in layer.children():
            if bg.code!=0xf004:continue
            atom=bg.find(0xf00a)
            if not atom or not (dword(atom.data,4)&0x400):continue
            props=properties(bg)
            if 390 in props and isinstance(props[390],int):
                img=self.image(props[390],dict(w=self.reader.width,h=self.reader.height))
                if img:
                    self.page["backdrop"]=img
                    if props.get(384)==2:
                        tile=self.reader.assets.tile(img)
                        if tile:self.page["pptTile"]=tile
            elif 385 in props:
                fill=brush(props,self.palette)
                if "color"in fill:self.page["background"]=fill["color"]
                else:self.page["pptBackground"]=fill

    def attach_ole(self,obj,client):
        ref=client.find(0xbc1) if client else None
        if not ref:return
        try:
            data=self.reader.source.ole_data(dword(ref.data))
            if data is not None:
                markup=self.reader.assets.formula(data)
                if markup:
                    obj.update(type="formula",text=input_for_omml(ET.fromstring(markup)),omml=markup,
                               pptEquationSource="ole")
                    if obj.get("asset"):
                        obj["original"]={k:obj[k]for k in ("type","omml","text","size","color","font","bold","fill")}
                    return
                from ppt_native_word import attach
                if attach(obj,data):return
        except (ValueError,ET.ParseError):pass
        self.warn(f"嵌入对象 {obj['name']} 沿用源文件预览，未启动嵌入程序。")

    def object(self,shape,matrix,source_master,parent):
        atom=shape.find(0xf00a)
        if not atom:return
        sid,flags=unpack("II",atom.data)
        if flags&(1|4|8|0x400):return
        props=properties(shape)
        if not source_master and 769 in props:
            base=self.master_props.get(props[769],{})
            props={**base,**props}
        client=shape.find(0xf011)
        if source_master and client and client.find(0xbc3):return
        geom=box_of(shape,props)
        if geom is None:return
        box=matrix.box(*geom)
        text_name=props.get(896)
        name=unicode_text(text_name).split("\0")[0] if isinstance(text_name,memoryview)else ""
        obj=element("rect",name=name[:500] or f"对象 {sid}",color=self.palette[1],**box)
        if parent:obj["group"]=parent
        if bit(props,959,2,False):obj["pptHidden"]=True
        if source_master:obj["pptMaster"]=True
        records=records_for(shape,[] if source_master else self.text_sections)
        if records:
            extension=shape_xml(props)
            doc=formatted_text(records,props,self.styles,self.reader.fonts,self.palette,self.theme,extension,self.warn)
            if doc and decode_piece(records).strip()=="*":
                field=next((item.code for item in records if item.code in (0xfd8,0xff7,0xff8,0x1015)),0)
                if field:
                    from datetime import date
                    for p in doc["paragraphs"]:
                        for r in p["runs"]:
                            if r.get("text","").strip()=="*":
                                r["field"]={"type":"slidenum" if field==0xfd8 else "datetime"}
                                today=date.today()
                                lang=next((word(t.data,8) for t in records if t.code==0xfaa
                                           and len(t.data)>=10 and dword(t.data,4)&3==2),0)
                                fmt=f"{today.month}/{today.day}/{today.year}" if lang==0x0409 else today.isoformat()
                                r["text"]=str(self.n) if field==0xfd8 else fmt
            if doc:doc["legacyLayout"]=True
            if doc and apply_text(obj,doc) and not source_master:
                self.titles.append((obj["y"],obj["text"].strip()))
        if isinstance(props.get(192),memoryview):
            wordart=CLEAN.sub("",unicode_text(props[192]).replace("\r","\n")).strip()
            if not obj["text"].strip() and wordart:
                face=safe_font(unicode_text(props[197])) if isinstance(props.get(197),memoryview)else "宋体"
                run=dict(kind="text",text=wordart,font=face,size=max(1,props.get(195,36*65536)/65536),
                         color=rgb(props.get(385,0),self.palette))
                apply_text(obj,dict(version=1,native=True,wrap=False,vertical="middle",fit=True,
                                    paragraphs=[dict(align="center",runs=[run])]))
            if obj["text"].strip():
                obj["pptWordArt"]=True
                text_effects(obj,atom.instance,props,self.palette)
                obj["richText"].update(insets=[0,0,0,0],wrap=False,vertical="middle",fit=True)
                for p in obj["richText"]["paragraphs"]:p["align"]="center"
        image=props.get(260)
        if image and isinstance(image,int):
            aid=self.image(image,obj)
            if aid:
                obj.update(type="image",asset=aid)
                crop=[fixed(signed(props.get(n,0))/65536)for n in (258,256,259,257)]
                if any(crop):obj["pptCrop"]=crop
                self.attach_ole(obj,client)
        elif props.get(390) and isinstance(props[390],int):
            aid=self.image(props[390],obj)
            if aid and obj["text"]:obj.update(poster=aid,pptDecoration=[0,0,1,1])
            elif aid:obj.update(type="image",asset=aid)
        if obj["type"] not in ("image","formula") and not obj.get("pptWordArt"):
            decorate(obj,props,self.palette,atom.instance)
        key=(f"master-{sid}" if source_master else f"s{self.n}-{sid}")
        if key in self.page["elements"]:key+=f"-{len(self.page['order'])}"
        check(len(self.page['order'])<5000,"单页图形过多")
        add_element(self.page,obj,key)
        if not source_master:
            self.ids[sid].append(key)
            self.old_animation(client,sid)

    def old_animation(self,client,sid):
        anim=client.find(0x1014)if client else None
        info=anim.find(0xff1)if anim else None
        if info and len(info.data)>=22:self.legacy.append((word(info.data,16),sid,info.data))

    def walk(self,group,matrix,master=False,parent=None,depth=0):
        check(depth<=60,"PPT 组合层数过多")
        parts=list(group.children())
        if not parts:return
        first=parts[0]
        sid=None
        start=len(self.page["order"])
        if first.code==0xf004:
            atom=first.find(0xf00a)
            if atom and dword(atom.data,4)&1:
                sid=dword(atom.data)
                head=first.find(0xf009)
                props=options(first)
                outer=box_of(first,props)
                if depth>0 and outer and head:
                    x,y,w,h,r,fx,fy=outer
                    l,t,right,bottom=unpack("4i",head.data)
                    matrix=matrix.group(x,y,w,h,l,t,right-l,bottom-t,r,fx,fy)
                    parent=f"{'m' if master else 'g'}{sid}"
                    if not master:self.old_animation(first.find(0xf011),sid)
        for rec in parts:
            self.reader.assets.check()
            if rec.code==0xf003:self.walk(rec,matrix,master,parent,depth+1)
            if rec.code==0xf004:self.object(rec,matrix,master,parent)
        if sid is not None and not master:self.ids[sid]=self.page["order"][start:]

    def draw(self,node,master=False):
        if not node:return
        drawing=node.find(0x40c)
        drawing=drawing.find(0xf002) if drawing else None
        if not drawing:return
        matrix=Matrix.scale(1/8,1/8)
        for item in drawing.children():
            if item.code==0xf003:self.walk(item,matrix,master)
            if item.code==0xf004:self.object(item,matrix,master,None)

    def notes(self):
        if self.notes_id not in self.reader.notes:return ""
        note,outline=self.reader.notes[self.notes_id]
        parts=[]
        for sp in note.descend(0xf004):
            client=sp.find(0xf011)
            ph=client.find(0xbc3) if client else None
            if ph and len(ph.data)>4 and ph.data[4] not in (0,12):continue
            value=decode_piece(records_for(sp,outline))
            if value.strip():parts.append(value)
        return CLEAN.sub("","\n".join(parts).replace("\r","\n"))[:200000]

    def load(self):
        self.background()
        if self.flags&1 and self.master and self.reader.master_enabled.get(id(self.master),True):
            slot=(id(self.master),tuple(self.palette))
            with self.reader.lock:
                cache=self.reader.cache
                if slot not in cache:
                    self.draw(self.master,True)
                    cache[slot]=dict(self.page["elements"])
                else:
                    self.page["elements"].update(cache[slot])
                    self.page["order"].extend(cache[slot])
        self.draw(self.slide)
        if self.titles:self.page["title"]=re.sub(r"\s+"," ",min(self.titles)[1])[:120]
        self.page["notes"]=self.notes()
        from ppt_native_time import restore_binary
        restore_binary(self)
        return self.page,self.messages
