"""Office drawing coordinates, paint and vector outlines for both PowerPoint encodings."""
from __future__ import annotations

import colorsys
import math
import re
from dataclasses import dataclass

EMU = 12700
HEX = re.compile(r"^[0-9a-fA-F]{6}$")
BASIC = {"white":"FFFFFF","black":"000000","red":"FF0000","blue":"0000FF","green":"008000",
         "yellow":"FFFF00","gray":"808080","cyan":"00FFFF","magenta":"FF00FF","orange":"FFA500",
         "dkBlue":"00008B","ltGray":"D3D3D3","navy":"000080","lime":"00FF00","purple":"800080"}


def tag(e):
    return e.tag.rsplit("}",1)[-1] if e is not None else ""


def num(value, default=0, low=-1e12, high=1e12):
    try:
        v=float(value)
        return min(high,max(low,v)) if math.isfinite(v) else default
    except (TypeError,ValueError,OverflowError):
        return default


def fixed(x):
    return round(float(x),5)


def yes(x):
    return x in (True,"true","1","on")


@dataclass(frozen=True)
class Matrix:
    a: float=1
    b: float=0
    c: float=0
    d: float=1
    e: float=0
    f: float=0
    mirror_x: bool=False
    mirror_y: bool=False

    def __matmul__(s,t):
        return Matrix(s.a*t.a+s.c*t.b, s.b*t.a+s.d*t.b,
                      s.a*t.c+s.c*t.d, s.b*t.c+s.d*t.d,
                      *s.xy(t.e,t.f),s.mirror_x^t.mirror_x,s.mirror_y^t.mirror_y)

    def xy(s,x,y):
        return s.a*x+s.c*y+s.e,s.b*x+s.d*y+s.f

    @staticmethod
    def translate(x,y):
        return Matrix(e=x,f=y)

    @staticmethod
    def scale(x,y):
        return Matrix(a=x,d=y,mirror_x=x<0,mirror_y=y<0)

    @staticmethod
    def rotate(angle):
        angle=math.radians(angle)
        x,y=math.cos(angle),math.sin(angle)
        return Matrix(x,y,-y,x)

    def frame(self,x,y,w,h,r=0,flip_x=False,flip_y=False):
        # A rotated shape in a resized group remains orthogonal. Scale its
        # local extents before applying its own rotation, not the enclosing
        # axis-aligned rectangle after rotation (which would introduce shear).
        sx,sy=math.hypot(self.a,self.b),math.hypot(self.c,self.d)
        parent=Matrix(self.a/(sx or 1),self.b/(sx or 1),self.c/(sy or 1),self.d/(sy or 1),
                      *self.xy(x+w/2,y+h/2),self.mirror_x,self.mirror_y)
        if 45<=r%180<135:sx,sy=sy,sx
        return (parent @ Matrix.rotate(r) @ Matrix.scale(-sx if flip_x else sx,-sy if flip_y else sy)
                @ Matrix.translate(-w/2,-h/2))

    def group(self,x,y,w,h,cx,cy,cw,ch,r=0,flip_x=False,flip_y=False):
        return (self.frame(x,y,w,h,r,flip_x,flip_y) @ Matrix.scale(w/cw if cw else 1,h/ch if ch else 1)
                @ Matrix.translate(-cx,-cy))

    def box(self,x,y,w,h,r=0,flip_x=False,flip_y=False):
        m=self.frame(x,y,w,h,r,flip_x,flip_y)
        sx,sy=math.hypot(m.a,m.b),math.hypot(m.c,m.d)
        fx,fy=m.mirror_x,m.mirror_y
        angle=math.degrees(math.atan2(-m.b,-m.a) if fx else math.atan2(m.b,m.a))
        mid_x,mid_y=m.xy(w/2,h/2)
        bw=max(.01,w*sx);bh=max(.01,h*sy)
        box=dict(x=fixed(mid_x-bw/2),y=fixed(mid_y-bh/2),w=fixed(bw),h=fixed(bh),rotation=fixed(angle))
        if fx or fy:
            box["pptFlip"]=[fx,fy]
        return box


def color(node, theme, fallback="000000"):
    if node is None:
        return "#"+fallback.lstrip("#"), 1
    value=node.get("val","")
    key=tag(node)
    if key=="schemeClr":
        value=theme.get(value,fallback)
    elif key=="sysClr":
        value=node.get("lastClr",fallback)
    elif key=="prstClr":
        value=BASIC.get(value,fallback)
    elif key=="scrgbClr":
        value="".join(f"{round(255*num(node.get(c),0,0,100000)/100000):02X}" for c in "rgb")
    value=value.lstrip("#")
    if not HEX.fullmatch(value):
        value=fallback.lstrip("#")
    rgb=[int(value[i:i+2],16)/255 for i in (0,2,4)]
    alpha=1
    for mod in node:
        name=tag(mod)
        f=num(mod.get("val"))/100000
        if name in ("alpha","alphaMod","alphaOff"):
            alpha=f if name=="alpha" else alpha*f if name=="alphaMod" else alpha+f
        elif name in ("lumMod","lumOff","satMod","satOff","hueMod"):
            h,l,s=colorsys.rgb_to_hls(*rgb)
            if name=="lumMod":l*=f
            if name=="lumOff":l+=f
            if name=="satMod":s*=f
            if name=="satOff":s+=f
            if name=="hueMod":h*=f
            rgb=colorsys.hls_to_rgb(h%1,min(1,max(0,l)),min(1,max(0,s)))
        elif name in ("shade","tint"):
            rgb=[c*f+(1-f if name=="tint" else 0) for c in rgb]
    return "#"+"".join(f"{min(255,max(0,round(x*255))):02X}" for x in rgb),fixed(min(1,max(0,alpha)))


def paint(node,theme):
    if node is None or tag(node) in ("noFill","grpFill"):
        return {}
    if tag(node)=="gradFill":
        stops=[[fixed(num(e.get("pos"),0,0,100000)/100000),*color(e[0],theme)]
               for e in node.findall("./{*}gsLst/{*}gs") if len(e)]
        if stops:
            line=node.find("{*}lin")
            return {"stops":stops,"angle":num(line.get("ang"))/60000 if line is not None else 0,
                    "radial":node.find("{*}path") is not None}
    if tag(node)=="pattFill":
        node=node.find("{*}fgClr")
    if node is not None and len(node):
        value,alpha=color(node[0],theme)
        return {"color":value,"alpha":alpha}
    return {}


def get_fill(props):
    if props is not None:
        return next((node for node in props if tag(node) in
                     {"noFill","solidFill","gradFill","pattFill","blipFill","grpFill"}),None)
    return None


def stroke(line,theme,default=None):
    if line is None:
        return default or {}
    fill=get_fill(line)
    if tag(fill)=="noFill" or line.get("w")=="0":
        return {}
    result=dict(default or {"color":"#000000","width":.75})
    if fill is not None:
        result.update(paint(fill,theme))
    if "w" in line.attrib:
        result["width"]=fixed(max(.05,num(line.get("w"))/EMU))
    dash=line.find("{*}prstDash")
    if dash is not None:
        result["dash"]=dash.get("val")
    for key in ("headEnd","tailEnd"):
        end=line.find("{*}"+key)
        if end is not None:
            result[key]=end.get("type","none")
    return result


def path_data(command, *values):
    return command+" ".join(f"{x:.4f}".rstrip("0").rstrip(".") for x in values)


def _guides(geom,w,h):
    s=min(w,h)
    values=dict(w=w,h=h,l=0,t=0,r=w,b=h,hc=w/2,vc=h/2,ss=s,ls=max(w,h),
                cd2=10800000,cd4=5400000,cd8=2700000)
    for n in (2,3,4,5,6,8,10,12,16,20,32):
        values.update({k+str(n):m/n for k,m in (("wd",w),("hd",h),("ssd",s))})
    def number(val):
        return values.get(val,num(val))
    def evaluate(op,a,b=0,c=0):
        if op=="val":return a
        if op=="*/":return a*b/c if c else 0
        if op=="+-":return a+b-c
        if op=="+/":return (a+b)/c if c else 0
        if op=="?:":return b if a>0 else c
        if op=="pin":return min(c,max(a,b))
        if op=="abs":return abs(a)
        if op=="sqrt":return math.sqrt(max(a,0))
        if op=="mod":return math.hypot(a,b,c)
        if op=="min":return min(a,b)
        if op=="max":return max(a,b)
        if op=="at2":return math.degrees(math.atan2(b,a))*60000
        if op=="cat2":return a*math.cos(math.atan2(c,b))
        if op=="sat2":return a*math.sin(math.atan2(c,b))
        if op in ("sin","cos","tan"):return a*getattr(math,op)(math.radians(b/60000))
        return 0
    for group in ("avLst","gdLst"):
        for node in geom.findall("./{*}"+group+"/{*}gd"):
            parts=node.get("fmla","").split()
            if 2<=len(parts)<=4 and node.get("name"):
                values[node.get("name")]=num(evaluate(parts[0],*(number(x) for x in parts[1:])))
    return number


def custom_paths(geom, w, h):
    paths=[]
    for path in geom.findall("./{*}pathLst/{*}path"):
        pw=num(path.get("w")) or w*EMU
        ph=num(path.get("h")) or h*EMU
        lookup=_guides(geom,pw,ph)
        scale_x,scale_y=w/pw,h/ph
        elements=[]
        x=y=0
        for cmd in path:
            name=tag(cmd)
            args=[]
            if name=="close":
                elements.append("Z")
                continue
            if name=="arcTo":
                rx,ry=abs(lookup(cmd.get("wR"))*scale_x),abs(lookup(cmd.get("hR"))*scale_y)
                angle=math.radians(lookup(cmd.get("stAng"))/60000)
                delta=math.radians(lookup(cmd.get("swAng"))/60000)
                cx,cy=x-rx*math.cos(angle),y-ry*math.sin(angle)
                count=min(8,max(1,math.ceil(abs(delta)/math.pi)))
                for i in range(count):
                    angle+=delta/count
                    x,y=cx+rx*math.cos(angle),cy+ry*math.sin(angle)
                    elements.append(path_data("A",rx,ry,0,0,int(delta>=0),x,y))
                continue
            for pt in cmd:
                x=lookup(pt.get("x"))*scale_x
                y=lookup(pt.get("y"))*scale_y
                args.extend((x,y))
            letter={"moveTo":"M","lnTo":"L","cubicBezTo":"C","quadBezTo":"Q"}.get(name)
            if letter and args:elements.append(path_data(letter,*args))
        if elements:
            paths.append({"d":"".join(elements),"open":path.get("fill")=="none",
                          "noStroke":path.get("stroke") in ("0","false")})
    return paths


def shape_text_insets(obj,name):
    """Use the defined inner text rectangle in distinctive non-rectangular callouts."""
    doc=obj.get("richText")
    if not doc or doc.get("grid"):return
    # ECMA-376 DrawingML shape text rectangles, in 21600ths of the local axes.
    box={"cloudCallout":(2977,3262,17087,17337),"cloud":(2977,3262,17087,17337),
         "irregularSeal1":(4627,6320,16702,13937)}.get(name)
    if box is None:return
    l,t,r,b=box
    if obj.get("pptFlip",[False,False])[0]:l,r=21600-r,21600-l
    if obj.get("pptFlip",[False,False])[1]:t,b=21600-b,21600-t
    margins=doc.get("insets",[0,0,0,0])
    doc["insets"]=[fixed(base+inset*ext/21600) for base,inset,ext in
        zip(margins,(l,t,21600-r,21600-b),(obj["w"],obj["h"],obj["w"],obj["h"]))]
    doc["shapeRegion"]=True


def preset(name,w,h,adjust=None):
    """Construct numeric paths. Never take SVG markup or executable text from a document."""
    adj=adjust or {}
    s=min(w,h)
    def poly(*pairs):
        return path_data("M",*pairs)+"Z"
    def line(*pairs):
        return path_data("M",*pairs)
    def arc(rx,ry,x,y,sweep=1,large=0):
        return path_data("A",rx,ry,0,large,sweep,x,y)
    def pt(name,default):
        return adj.get(name,default*100000)/100000
    def polygon(a):return poly(*(c for xy in a for c in xy))
    opened=False
    if name in ("ellipse","flowChartConnector","actionButtonInformation"):
        path=line(0,h/2)+arc(w/2,h/2,w,h/2)+arc(w/2,h/2,0,h/2)+"Z"
    elif name.startswith("round") or name=="flowChartAlternateProcess":
        r=min(s/2,s*pt("adj",.16667))
        path=(line(r,0,w-r,0)+arc(r,r,w,r)+path_data("L",w,h-r)+arc(r,r,w-r,h)
              +path_data("L",r,h)+arc(r,r,0,h-r)+path_data("L",0,r)+arc(r,r,r,0)+"Z")
    elif name in ("triangle","rtTriangle"):
        path=poly(0,0 if name=="rtTriangle" else h,w if name=="rtTriangle" else w*pt("adj",.5),
                  h if name=="rtTriangle" else 0,0 if name=="rtTriangle" else w,h)
    elif name=="diamond":path=poly(w/2,0,w,h/2,w/2,h,0,h/2)
    elif name in ("hexagon","chevron","homePlate"):
        x=min(w/2,s*pt("adj",.25 if name=="hexagon" else .5))
        path=poly(x if name=="hexagon" else 0,0,w-x,0,w,h/2,w-x,h,
                  x if name=="hexagon" else 0,h,x if name=="chevron" else 0,h/2)
    elif name in ("arc","blockArc","chord","pie","pieWedge"):
        a=math.radians(adj.get("adj1",10800000 if name=="blockArc" else 16200000)/60000)
        b=math.radians(adj.get("adj2",0)/60000)
        delta=(b-a)%(2*math.pi) or math.tau
        def coord(a,t=0):
            rx,ry=max(.001,w/2-t),max(.001,h/2-t)
            phi=math.atan2(math.sin(a)*rx,math.cos(a)*ry)
            return w/2+rx*math.cos(phi),h/2+ry*math.sin(phi)
        path=line(*coord(a))+arc(w/2,h/2,*coord(b),large=int(delta>math.pi))
        if name=="blockArc":
            t=min(s/2,pt("adj3",.25)*s)
            path+=path_data("L",*coord(b,t))+arc(w/2-t,h/2-t,*coord(a,t),0,int(delta>math.pi))+"Z"
        elif name in ("pie","pieWedge"):path+=path_data("L",w/2,h/2)+"Z"
        elif name=="chord":path+="Z"
        else:opened=True
    elif "Brace" in name or "Bracket" in name or name=="bracePair":
        opened=True
        def side(f):
            x=w if f else 0
            a=-w if f else w
            m=h*pt("adj2",.5)
            r=max(.1,min(h*.25,w*.5,s*pt("adj1",.4)))
            if "Bracket" in name:return line(x+a,0,x,0,x,h,x+a,h)
            return (line(x+a,0)+path_data("Q",x+a*.5,0,x+a*.5,r)+path_data("L",x+a*.5,m-r)
                    +path_data("Q",x+a*.5,m,x,m)+path_data("Q",x+a*.5,m,x+a*.5,m+r)
                    +path_data("L",x+a*.5,h-r)+path_data("Q",x+a*.5,h,x+a,h))
        path=side(name.startswith("right"))
        if name=="bracePair":path+=side(True)
    elif name in ("line","lineInv") or "Connector" in name and not name.startswith("flowChart"):
        opened=True
        bend=w*pt("adj1",.5)
        if name=="bentConnector2":path=line(0,0,w,0,w,h)
        elif name.startswith("bent"):path=line(0,0,bend,0,bend,h,w,h)
        elif name.startswith("curved"):path=line(0,0)+path_data("C",bend,0,bend,h,w,h)
        elif name=="lineInv":path=line(0,h,w,0)
        else:path=line(0,0,w,h)
    elif name.endswith("Arrow") or name.endswith("ArrowCallout"):
        vertical=any(k in name.lower() for k in ("up","down"))
        reverse=name.startswith(("up","left","curvedUp","curvedLeft"))
        a,b=(h,w) if vertical else (w,h)
        l=min(a,max(0,s*pt("adj2",.5)))
        t=max(0,b*(1-pt("adj1",.5))/2)
        seq=[(0,t),(a-l,t),(a-l,0),(a,b/2),(a-l,b),(a-l,b-t),(0,b-t)]
        if name in ("leftRightArrow","upDownArrow"):
            seq=[(l,t),*seq[1:-1],(l,b-t),(l,b),(0,b/2),(l,0)]
        path=polygon([(y,a-x if reverse else x) if vertical else (a-x if reverse else x,y)for x,y in seq])
    elif name in ("cloudCallout","cloud"):
        # The cloud outline is a chain of tangent elliptical arcs in a
        # normalized frame. Leave the callout pointer outside the text area.
        profile=((.1563,.2127,.3242,.1204),(.1235,.1682,.5198,.0795),
                 (.101,.1376,.6906,.0574),(.1124,.1527,.887,.1291),
                 (.1235,.1684,.968,.3579),(.1568,.2134,.8658,.6991),
                 (.1339,.1821,.661,.8522),(.1563,.2133,.3815,.9089),
                 (.1787,.2441,.1344,.8211),(.1009,.137,.0489,.5914),
                 (.1006,.1376,.0903,.3326))
        shape=line(w*.0903,h*.3326)+"".join(arc(w*rx,h*ry,w*x,h*y)for rx,ry,x,y in profile)+"Z"
        result=[dict(d=shape)]
        dx,dy=pt("adj1",-.20833),pt("adj2",.625)
        if name=="cloudCallout" and math.hypot(dx,dy)>.5:
            edge=.48/math.hypot(dx,dy)
            for i in range(3):
                f=1-(1-edge)*i/3
                x,y=w*(.5+f*dx),h*(.5+f*dy)
                a=s*(i+1)/60
                result.append(dict(d=line(x-a,y)+arc(a,a,x+a,y)+arc(a,a,x-a,y)+"Z"))
        return result
    elif name=="irregularSeal1":
        points=((.5,.269),(.672,0),(.655,.247),(.851,.206),(.773,.339),(.977,.377),
                (.815,.485),(1,.615),(.78,.599),(.84,.838),(.649,.669),(.613,.914),
                (.488,.691),(.393,1),(.357,.723),(.22,.816),(.262,.645),(.006,.675),
                (.172,.545),(0,.399),(.214,.353),(.017,.106),(.339,.293),(.387,.106))
        path=polygon([(w*x,h*y)for x,y in points])
    elif name in ("wedgeRectCallout","wedgeRoundRectCallout"):
        tx=w*(.5+pt("adj1",-.20833));ty=h*(.5+pt("adj2",.625))
        if abs(tx/w-.5)>abs(ty/h-.5):
            tip=[(w,h*.36),(tx,ty),(w,h*.65)] if tx>w else []
            side=[(0,h*.65),(tx,ty),(0,h*.36)] if tx<0 else []
            path=polygon([(0,0),(w,0),*tip,(w,h),(0,h),*side])
        else:
            tip=[(w*.36,0),(tx,ty),(w*.65,0)] if ty<0 else []
            side=[(w*.65,h),(tx,ty),(w*.36,h)] if ty>h else []
            path=polygon([(0,0),*tip,(w,0),(w,h),*side,(0,h)])
    elif name in ("octagon","pentagon") or name.startswith(("star","irregularSeal")):
        count={"octagon":8,"pentagon":5,"star5":10}.get(name,24)
        path=polygon([(w/2+w/2*math.sin(i*math.tau/count)*r,h/2-h/2*math.cos(i*math.tau/count)*r)
                      for i in range(count) for r in [.5 if count>=10 and i%2 else 1]])
    elif name=="cube":
        t=s*.23
        return [dict(d=poly(0,t,t,0,w,0,w,h-t,w-t,h,0,h)),
                dict(d=line(0,t,w-t,t,w,0)+line(w-t,t,w-t,h),open=True)]
    elif name=="can":
        t=h*.1
        return [dict(d=line(0,t)+arc(w/2,t,w,t)+path_data("L",w,h-t)+arc(w/2,t,0,h-t)+"Z"),
                dict(d=line(0,t)+arc(w/2,t,w,t,0),open=True)]
    else:path=poly(0,0,w,0,w,h,0,h)
    return [{"d":path,"open":opened}]
