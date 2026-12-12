"""Translate a small, explicit subset of PPTX timing behaviours into slide units."""
from collections import defaultdict
from hashlib import sha256
import json
import math
import re

PRESETS = {
    ("entr", "2"): "in-Fly", ("exit", "2"): "out-Fly",
    ("entr", "7"): "in-Crawl", ("exit", "7"): "out-Crawl",
    ("entr", "12"): "in-Peek", ("exit", "12"): "out-Peek",
    ("entr", "22"): "in-Wipe", ("exit", "22"): "out-Wipe",
    ("emph", "6"): "accent-GrowShrink", ("emph", "9"): "accent-Transparency",
    ("emph", "8"): "accent-Spin",
}


def bounded(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def valid_motion(data):
    if not isinstance(data, dict) or data.get("effect") not in PRESETS.values():
        return False
    effect = data["effect"]
    allowed = ({"rotation"} if effect=="accent-Spin" else {"scale"} if effect == "accent-GrowShrink" else
               {"opacity"} if effect == "accent-Transparency" else
               {"wipe"} if effect.endswith("-Wipe") else {"x", "y", "wipe"})
    fields = data.keys() - {"effect", "direction"}
    if not fields or not fields <= allowed:
        return False
    if not bounded(data.get("direction", 0), 0, 64):
        return False
    for axis in ("x", "y"):
        if axis in data:
            value = data[axis]
            if not (isinstance(value, list) and len(value) == 2
                    and value[0] in ("object", "start", "end") and bounded(value[1], -100, 100)):
                return False
    if "scale" in data:
        scale = data["scale"]
        if not (isinstance(scale, list) and len(scale) == 2 and all(bounded(v, 0, 100) for v in scale)):
            return False
    return (data.get("wipe", "up") in ("up", "down", "left", "right")
            and bounded(data.get("rotation",0),-36000,36000)
            and bounded(data.get("opacity", 1), 0, 1))


def coordinate(value, axis):
    # Keep a reference point and a multiple of object size. Never evaluate source expressions.
    pos = "#ppt_" + axis
    size = "#ppt_" + ("w" if axis == "x" else "h")
    if value == pos:
        return ["object", 0]
    if value == "0-" + size + "/2":
        return ["start", -0.5]
    if value == "1+" + size + "/2":
        return ["end", 0.5]
    match = re.fullmatch(re.escape(pos) + "([+-])" + re.escape(size) + r"\*(\d{1,3}(?:\.\d{1,8})?)", value)
    if match:
        return ["object", float(match[1] + match[2])]
    return None


def parameters(node, effect):
    children = node.find("{*}childTnLst")
    if children is None or any(t.get(k) not in (None, "0", "false") for t in node.iter()
                               for k in ("autoRev", "accel", "decel", "repeatCount")):
        return {}
    data = {}
    for op in children:
        kind = op.tag.rsplit("}", 1)[-1]
        attr = op.findtext("./{*}cBhvr/{*}attrNameLst/{*}attrName", "")
        if kind == "anim" and attr in ("ppt_x", "ppt_y"):
            points = op.findall("./{*}tavLst/{*}tav")
            if len(points) != 2 or [pt.get("tm") for pt in points] != ["0", "100000"]:
                return {}
            values = [pt.find("./{*}val/{*}strVal") for pt in points]
            if any(v is None for v in values):
                return {}
            start, end = [v.get("val", "") for v in values]
            if effect.startswith("out-"):
                start, end = end, start
            rule = coordinate(start, attr[-1])
            if end != "#" + attr or rule is None:
                return {}
            data[attr[-1]] = rule
        elif kind == "animEffect":
            filter_name = op.get("filter", "")
            mask = re.fullmatch(r"wipe\((up|down|right|left)\)", filter_name)
            if mask:
                data["wipe"] = mask[1]
            # Some authors encode a peek as a single slide filter without coordinate tracks.
            slide = re.fullmatch(r"slide\(from(Top|Bottom|Left|Right)\)", filter_name)
            if slide and effect.endswith("-Peek") and not ({"x", "y"} & data.keys()):
                side = slide[1]
                axis = "x" if side in ("Left", "Right") else "y"
                data[axis] = ["object", -1 if side in ("Left", "Top") else 1]
        elif kind=="animRot" and effect=="accent-Spin" and "by" in op.attrib:
            data["rotation"]=float(op.get("by"))/60000
        elif kind == "animScale" and effect == "accent-GrowShrink":
            by = op.find("{*}by")
            if by is not None:
                data["scale"] = [float(by.get(axis, "")) / 100000 for axis in ("x", "y")]
        elif kind == "set" and effect == "accent-Transparency" and attr == "style.opacity":
            target = op.find("./{*}to/*")
            if target is not None:
                data["opacity"] = float(target.get("val", ""))
    return data


def attach_motion(xml, slide, page_number):
    # WPS exports groups as single visual layers. Identify copies by their member IDs and names.
    for group in xml.findall("./{*}cSld/{*}spTree/{*}grpSp"):
        members = [(n.get("id"), n.get("name")) for n in group.findall(".//{*}cNvPr")]
        if len(members) > 1:
            obj = slide["elements"].get(f"s{page_number}-{members[0][0]}")
            if obj is not None and not obj.get("morphKey"):
                obj["morphKey"] = "ppt-group-" + sha256(json.dumps(members).encode()).hexdigest()
    sources = defaultdict(list)
    for seq in xml.findall(".//{*}cTn[@nodeType='mainSeq']"):
        for node in seq.findall(".//{*}cTn[@presetID]"):
            effect = PRESETS.get((node.get("presetClass"), node.get("presetID")))
            targets = {t.get("spid") for t in node.findall("./{*}childTnLst/*/{*}cBhvr/{*}tgtEl/{*}spTgt")}
            if effect and len(targets) == 1:
                sources[(f"s{page_number}-{targets.pop()}", effect)].append(node)
    imported = defaultdict(list)
    for step in slide["steps"]:
        imported[(step["target"], step["effect"])].append(step)
    for key, nodes in sources.items():
        steps = imported[key]
        if len(nodes) != len(steps):
            continue
        for step, node in zip(steps, nodes):
            try:
                data = parameters(node, step["effect"])
            except (ValueError, OverflowError):
                continue
            if data:
                data.update(effect=step["effect"], direction=step.get("direction", 0))
                if valid_motion(data):
                    step["pptMotion"] = data
