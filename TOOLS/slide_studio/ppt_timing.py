"""Recover effect records missing from the WPS main sequence in source playback order."""
from collections import defaultdict, deque
from math import isfinite
from deck import valid_path
from motion import CATALOG, NATIVE_EFFECT

TAG = lambda node: node.tag.rsplit("}", 1)[-1]
TRIGGERS = {"clickEffect":"click", "withEffect":"with", "afterEffect":"after"}
FALLBACK = {"entr":"in-Fade","exit":"out-Fade","emph":"accent-GrowShrink",
            "path":"path-PathRight","mediacall":"media-MediaPlay","verb":"appear"}
# File preset IDs diverge from MsoAnimEffect after GrowAndTurn.
FILE_PRESETS = {34:32,35:33,37:34,38:35,39:36,40:37,41:38,42:39,43:40,45:41,
                47:42,48:43,49:44,50:45,51:46,52:47,53:48,54:49,55:50,56:51,58:53}
EMPH = {1:"ChangeFillColor",2:"ChangeFont",3:"ChangeFontColor",4:"ChangeFontSize",5:"ChangeFontStyle",
        6:"GrowShrink",7:"ChangeLineColor",8:"Spin",9:"Transparency",10:"BoldFlash",
        14:"Blast",15:"BoldReveal",16:"BrushOnColor",18:"BrushOnUnderline",19:"ColorBlend",
        20:"ColorWave",21:"ComplementaryColor",22:"ComplementaryColor2",23:"ContrastingColor",
        24:"Darken",25:"Desaturate",26:"FlashBulb",27:"Flicker",28:"GrowWithColor",
        30:"Lighten",31:"StyleEmphasis",32:"Teeter",33:"VerticalGrow",34:"Wave",35:"Flicker"}


def motion_preset(code, is_exit):
    effect=code if code<=31 else FILE_PRESETS.get(code)
    return NATIVE_EFFECT.get((effect,is_exit)) if effect is not None else None


def direction_for(subtype):
    return {1:1,2:2,4:3,8:4,9:6,3:7,6:8,12:9}.get(subtype)



def seconds(value, default, limit):
    try:
        n = float(value) / 1000
        return min(limit, max(0, n)) if isfinite(n) else default
    except (ValueError, TypeError):
        return default


def behavior_span(node, children, step):
    """The span of simultaneous Office behaviors includes their local start times."""
    spans=[]
    for child in children.findall(".//{*}cTn[@dur]"):
        start=child.find("./{*}stCondLst/{*}cond")
        at=seconds(start.get("delay"),0,120) if start is not None else 0
        value=seconds(child.get("dur"),0,86400)
        if child.get("autoRev") in ("1","true"):value*=2
        spans.append(at+value)
        if step["effect"] in ("in-Appear","out-Appear","out-Disappear") and at:
            step["pptShowAt"]=min(at,20)
    duration=seconds(node.get("dur"),max(spans,default=.5),86400)
    if duration>20 and step["effect"].startswith("media-"):
        step["pptMediaDuration"]=round(duration,3)
    step["duration"]=min(20,round(duration,3))


def effects(container):
    """Pick an effect container once, or its raw behavior when there is no preset."""
    primitive={"anim","animClr","animEffect","animMotion","animRot","animScale","cmd","set","audio","video"}
    for node in container:
        children=node.find("{*}childTnLst")
        if children is not None and (node.get("presetClass") or node.get("presetID") or node.get("nodeType") in TRIGGERS):
            yield node,children
        elif TAG(node) in primitive:
            clock=node.find("./{*}cBhvr/{*}cTn")
            if clock is None: clock=node.find("./{*}cMediaNode/{*}cTn")
            if clock is not None: yield clock,node
        elif node.get("nodeType") not in {"mainSeq","interactiveSeq"}:
            yield from effects(node)


def restore(xml, slide, page):
    warnings = set()
    def warn(message):
        warnings.add(f"第 {page} 页{message}")
    transitions = list(xml.iterfind(".//{*}transition"))
    for trans in transitions:
        if trans.get("advTm","").isdecimal():
            slide["pptAdvanceMs"]=min(int(trans.get("advTm")),86400000)
        if trans.get("advClick") in ("0","false"):
            slide["pptAdvanceClick"]=False
        children = [n for n in trans if TAG(n) not in {"sndAc","extLst"}]
        if not children:
            continue
        kind = TAG(children[0])
        if kind == "morph":
            slide["transition"] = {"byWord":"page-MorphByWord","byChar":"page-MorphByChar"}.get(children[0].get("option"),"page-MorphByObject")
        elif slide["transition"] in {"none","fade","page-Appear"}:
            direction = {"l":"Left","r":"Right","u":"Up","d":"Down"}.get(children[0].get("dir"),"Left")
            effect = {"push":"page-Push"+direction,"wipe":"page-Wipe"+direction,"cover":"page-Cover"+direction,
                      "fade":"page-Fade","cut":"page-Cut","dissolve":"page-Dissolve"}.get(kind)
            slide["transition"] = effect if effect in CATALOG["transitions"] else "page-Fade"
            if not effect or effect not in CATALOG["transitions"]:
                warn(f"切换 {kind} 使用淡入替代。")
        duration = next((v for k,v in trans.attrib.items() if k.rsplit("}",1)[-1]=="dur"),None)
        if duration:
            slide["transitionDuration"]=seconds(duration,.3,20)
        break

    available = defaultdict(deque)
    original = list(slide["steps"])
    for index,step in enumerate(original):
        available[step["target"]].append(index)
    used=set()
    owners={}
    members_by_group={}
    for group in xml.findall("./{*}cSld/{*}spTree/{*}grpSp"):
        meta=group.find("./{*}nvGrpSpPr/{*}cNvPr")
        if meta is not None:
            for member in group.findall(".//{*}cNvPr"):
                owners[member.get("id")]=meta.get("id")
    for group in xml.findall(".//{*}grpSp"):
        meta=group.find("./{*}nvGrpSpPr/{*}cNvPr")
        if meta is not None:
            members_by_group[meta.get("id")]=[m.get("id") for m in group.findall(".//{*}cNvPr")
                                               if f"s{page}-{m.get('id')}" in slide["elements"]]
    # Some COM effects have a different numerical identity from their OOXML preset.
    # Equal target counts can be paired by source order without manufacturing duplicates.
    main_counts=defaultdict(int)
    for sequence in xml.findall(".//{*}cTn[@nodeType='mainSeq']"):
        for effect in sequence.findall(".//{*}cTn[@presetClass]"):
            targets={t.get("spid") for t in effect.findall("./{*}childTnLst//{*}spTgt")}
            for sid in targets:
                key=f"s{page}-{sid}"
                if key in slide["elements"]:main_counts[key]+=1
                else:
                    for member in members_by_group.get(sid,[]): main_counts[f"s{page}-{member}"]+=1
    aligned={target for target,queue in available.items() if len(queue)==main_counts[target]}
    recovered=[]
    sequences=[n for n in xml.iter() if n.get("nodeType") in {"mainSeq","interactiveSeq"}]
    timing=xml.find("{*}timing")
    if not sequences and timing is not None: sequences=[timing]
    for seq in sequences:
        seq_type=seq.get("nodeType","mainSeq")
        click_target=None
        if seq_type=="interactiveSeq":
            for condition in seq.findall("./{*}stCondLst/{*}cond"):
                shape=condition.find("./{*}tgtEl/{*}spTgt")
                if shape is not None and condition.get("evt")=="onClick":
                    key=f"s{page}-{shape.get('spid')}"
                    if key in slide["elements"]: click_target=key
        for node,children in effects(seq):
            cls=node.get("presetClass")
            if not cls and TAG(children) in ("audio","video"):
                # A media existence/visibility node is not a user-triggered entrance.
                cond=node.find("./{*}stCondLst/{*}cond")
                if cond is None or cond.get("delay")=="indefinite":
                    continue
                cls="mediacall"
            ids=dict.fromkeys(t.get("spid") for t in children.findall(".//{*}tgtEl/{*}spTgt"))
            joined=set()
            for group_id in list(ids):
                members=members_by_group.get(group_id)
                if members and f"s{page}-{group_id}" not in slide["elements"]:
                    del ids[group_id]
                    ids.update(dict.fromkeys(members))
                    joined.update(members[1:])
            for sid in ids:
                target=f"s{page}-{sid}"
                if target not in slide["elements"]:
                    target=f"s{page}-{owners.get(sid)}"
                    if target not in slide["elements"]:
                        warn(f"动画目标 {sid} 无可显示的对象。")
                        continue
                    warn(f"组合内对象 {sid} 的动画按整个组合播放。")
                preset=node.get("presetID","")
                iterate=node.find("{*}iterate")
                unit={"wd":"word","lt":"char"}.get(iterate.get("type","")) if iterate is not None else None
                paragraph=next((p for t in children.findall(".//{*}spTgt") if t.get("spid")==sid
                                for p in t.findall("./{*}txEl/{*}pRg")),None)
                extra={}
                if paragraph is not None and all(paragraph.get(k,"").isdecimal() for k in ("st","end")):
                    first,last=int(paragraph.get("st")),int(paragraph.get("end"))
                    boxes=slide["elements"][target].get("pptUnits",{}).get("paragraph",[])
                    rich=slide["elements"][target].get("richText",{}).get("paragraphs",[])
                    if 0<=first<=last<max(len(boxes),len(rich)):
                        extra["pptParagraph"]=[first,last]
                expected=None
                if cls in ("entr","exit") and preset.isdecimal() and int(preset)<=64:
                    expected=motion_preset(int(preset),cls=="exit")
                if cls=="emph" and preset.isdecimal() and int(preset) in EMPH:
                    expected="accent-"+EMPH[int(preset)]
                if cls in ("entr","exit") and not original and node.get("presetSubtype","").isdecimal():
                    direction=direction_for(int(node.get("presetSubtype")))
                    if direction:extra["direction"]=direction
                if seq_type=="mainSeq" and available[target]:
                    queue=available[target]
                    index=queue[0] if target in aligned else next((i for i in queue if original[i]["effect"]==expected),None)
                    if index is None and (not expected or len(queue)==1 or original[queue[0]]["effect"] in {"appear","exit"}):
                        index=queue[0]
                    if index is not None:
                        queue.remove(index);used.add(index)
                        step=original[index].copy()
                        step.update(extra)
                        if unit: step["unit"]=unit
                        if step["effect"] in {"appear","exit"}:
                            step["effect"]=expected or FALLBACK.get(cls,step["effect"])
                            if not expected: warn(f"动画 {cls}/{preset} 使用 {step['effect']} 替代。")
                        recovered.append(step)
                        continue
                if seq_type=="interactiveSeq" and cls=="mediacall" and click_target==target and slide["elements"][target]["type"] in {"audio","video"}:
                    warn("媒体触发器由播放器的媒体控件操作。")
                    continue
                if cls=="mediacall":
                    cmd=children.find(".//{*}cmd")
                    command=cmd.get("cmd","").lower() if cmd is not None else ""
                    expected=("media-MediaStop" if command=="stop" else "media-MediaPause" if command in {"pause","togglepause"} else "media-MediaPlay")
                    if command=="togglepause": extra["pptMediaToggle"]=True
                step={"target":target,"effect":expected or FALLBACK.get(cls,"appear"),
                      "trigger":TRIGGERS.get(node.get("nodeType"),"click"),
                      "delay":0,"duration":.5}
                if unit: step["unit"]=unit
                step.update(extra)
                if sid in joined: step["trigger"]="with"
                cond=node.find("./{*}stCondLst/{*}cond")
                if cond is not None and sid not in joined:
                    step["delay"]=seconds(cond.get("delay"),0,120)
                behavior_span(node,children,step)
                path=children if TAG(children)=="animMotion" else children.find(".//{*}animMotion")
                if path is not None and valid_path(path.get("path","")):
                    step.update(effect="custom-path",path=path.get("path"))
                elif not expected:
                    warn(f"动画 {cls or '自定义'}/{preset} 使用 {step['effect']} 替代。")
                if click_target:
                    step["pptTrigger"]=click_target
                elif seq_type=="interactiveSeq":
                    warn("对象触发动画已加入手动放映步骤。")
                recovered.append(step)
    if recovered:
        recovered.extend(s for i,s in enumerate(original) if i not in used)
        slide["steps"]=recovered
    for step in slide["steps"]:
        obj=slide["elements"][step["target"]]
        if step.get("unit") and obj.get("asset") and not obj.get("pptUnits",{}).get(step["unit"]):
            warn(f"对象 {obj['name']} 缺少逐字边界，按整对象播放，保留原稿分行。")
    return warnings

