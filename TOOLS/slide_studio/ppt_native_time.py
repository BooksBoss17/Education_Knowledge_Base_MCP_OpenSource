"""Translate persisted Office animation trees and legacy build records to Keye steps."""
from __future__ import annotations
import re

from deck import valid_path
from motion import NATIVE_EFFECT,CATALOG
from ppt_native_records import dword,unpack,signed,unicode_text
from ppt_native_draw import fixed
from ppt_timing import EMPH,motion_preset,direction_for


def _parameters(node):
    props=node.find(0xf13d)
    if not props:return {}
    return {v.instance:dword(v.data,1) for v in props.children()
            if v.code==0xf142 and len(v.data)>=5 and v.data[0]==1}


def _traverse(node,trigger=None,depth=0):
    if depth>64:raise ValueError("PPT 动画嵌套层次过多")
    tags=_parameters(node)
    kind=tags.get(20)
    if kind in (1,2,3):
        yield node,tags,trigger
        return
    if kind==5:
        for cond in node.children():
            if cond.code==0xf125:
                click=next(cond.descend(0x2afb),None)
                if click and len(click.data)>=12:trigger=dword(click.data,8)
    for c in node.children():
        if c.code==0xf144:yield from _traverse(c,trigger,depth+1)


def _paragraph(obj,lo,hi):
    if lo<0 or hi<=lo:return None
    import richtext
    bodies=obj.get("richText",{}).get("paragraphs",[])
    if not bodies:return None
    n=0;active=[];covered=[]
    for i,p in enumerate(bodies):
        count=1+sum(len(richtext.part_text(r).encode("utf-16-le"))//2 for r in p["runs"])
        overlap=min(hi,n+count)-max(lo,n)
        if overlap>0:
            covered.append((overlap,i))
            # Some binary writers count a different number of paragraph marks.
            # Avoid repeating the preceding row when only its tail intersects.
            if overlap*2>=count:active.append(i)
        n+=count
    if not active and covered:active=[max(covered)[1]]
    return [min(active),max(active)] if active else None


def _start(node):
    for c in node.children():
        if c.code==0xf125 and c.instance==1:
            condition=c.find(0xf128)
            if condition and len(condition.data)>=16:
                return max(0,signed(dword(condition.data,12)))
    return 0


def _timing(node):
    duration=offset=0
    for child in node.descend(0xf144):
        clock=child.find(0xf127)
        if not clock or len(clock.data)<32:continue
        value=signed(dword(clock.data,24))
        start=_start(child)
        if -1<=value<=20000:
            duration=max(duration,start+value)
            if value in (-1,0,1):offset=max(offset,start)
    return min(120,_start(node)/1000),min(20,duration/1000),min(20,offset/1000)


def _transition(ctx):
    atom=ctx.slide.find(0x3f9)
    if not atom and ctx.master:
        atom=ctx.master.find(0x3f9)
    if not atom or len(atom.data)<13:return
    direction,kind,flags,speed=unpack("BBHB",atom.data,8)
    if flags&4:ctx.page["pptSkip"]=True
    if flags&0x400:ctx.page["pptAdvanceMs"]=min(86400000,dword(atom.data))
    if not (flags&1):ctx.page["pptAdvanceClick"]=False
    if kind==255 or (kind==0 and direction not in (0,1)):return
    orient=("Left","Up","Right","Down","LeftUp","RightUp","LeftDown","RightDown")[direction%8]
    variant=("Vertical" if direction==1 else "Horizontal")
    effects={0:"CutThroughBlack" if direction else "Cut",1:"Random",2:"Blinds"+("Horizontal" if direction else "Vertical"),
             3:"Checkerboard"+("Across" if direction==0 else "Down"),4:"Cover"+orient,
             5:"Dissolve",6:"Fade",7:"Uncover"+orient,8:"RandomBars"+variant,9:"Strips"+orient,
             10:"Wipe"+orient,11:"BoxIn" if direction else "BoxOut",
             13:"Split"+("Vertical" if direction>1 else "Horizontal")+("In" if direction%2 else "Out"),
             17:"DiamondOut",18:"PlusOut",19:"Wedge",20:"Push"+orient,21:"Comb"+variant,22:"Newsflash",
             23:"FadeSmoothly",26:"Wheel"+str(direction)+("Spoke" if direction==1 else "Spokes"),27:"CircleOut"}
    transition="page-"+effects.get(kind,"")
    if transition not in CATALOG["transitions"]:
        ctx.warn(f"切换 {kind}/{direction} 使用淡入替代。")
        transition="page-Fade"
    ctx.page.update(transition=transition,transitionDuration={0:1.5,1:1,2:.5}.get(speed,.5))


def _steps(ctx,node,props,owner):
    cls,preset,variant=props.get(11),props.get(9),props.get(10,0)
    duration_type=props.get(20)
    requested=None
    if cls in (1,2) and preset:
        requested=motion_preset(preset,cls==2)
    elif cls==3 and preset in EMPH:
        requested="accent-"+EMPH[preset]
    elif cls==6:requested="media-MediaPlay"
    path=None
    if cls==4:
        for variant_record in node.descend(0xf142):
            if len(variant_record.data)>3 and variant_record.data[0]==3:
                value=unicode_text(variant_record.data[1:]).strip()
                if valid_path(value):
                    path=value;requested="custom-path";break
    if not requested or requested not in CATALOG["effects"] and requested!="custom-path":
        requested={2:"out-Fade",3:"accent-GrowShrink",4:"path-PathRight"}.get(cls,"in-Fade")
        ctx.warn(f"动画 {cls}/{preset} 使用 {requested} 替代。")
    delay,duration,offset=_timing(node)
    if not duration:duration=.001 if preset==1 else .5
    seen=set()
    for item in node.descend(0x2afb):
        if len(item.data)<20:continue
        key,_,sid,lo,hi=unpack("IIIii",item.data)
        if sid not in ctx.ids:continue
        for target in ctx.ids[sid]:
            if target in seen:continue
            step=dict(target=target,effect=requested,trigger="with" if seen else {1:"click",2:"with",3:"after"}[duration_type],
                      delay=0 if seen else delay,duration=duration)
            if preset==1 and cls in (1,2) and offset:
                step["pptShowAt"]=min(offset,duration)
            seen.add(target)
            if cls in (1,2) and direction_for(variant):
                step["direction"]=direction_for(variant)
            if owner and owner in ctx.ids:step["pptTrigger"]=ctx.ids[owner][0]
            if path:step["path"]=path
            if key==2:
                section=_paragraph(ctx.page["elements"][target],lo,hi)
                if section:step["pptParagraph"]=section
            yield step


def restore_binary(ctx):
    _transition(ctx)
    steps=ctx.page["steps"]
    for data in ctx.slide.descend(0x138b):
        # Only the slide timeline has an ExtTimeNode at the top level.
        for root in data.children():
            if root.code!=0xf144:continue
            for node,props,owner in _traverse(root):
                steps.extend(_steps(ctx,node,props,owner))
                if len(steps)>10000:raise ValueError("单页动画过多")
    if steps:return
    for order,sid,data in sorted(ctx.legacy,key=lambda item:item[0]):
        anim=data[21];flags=dword(data,4)
        name={0:"Appear",1:"Fly",2:"Blinds",3:"Box",4:"Checkerboard",5:"Dissolve",6:"Fade",
              7:"Peek",8:"RandomBars",9:"Strips",10:"Wipe",11:"Zoom",12:"Split",13:"FlashOnce"}.get(anim,"Appear")
        effect="in-"+name
        for n,target in enumerate(ctx.ids.get(sid,())):
            step=dict(target=target,effect=effect if effect in CATALOG["effects"] else "appear",
                      trigger="with" if n else "after" if flags&4 else "click",
                      delay=min(120,max(0,signed(dword(data,12)))/1000),duration=.5)
            if len(data)>23 and data[23] in (1,2):step["unit"]="word" if data[23]==1 else "char"
            steps.append(step)
