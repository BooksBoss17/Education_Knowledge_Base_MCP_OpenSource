"""Validated, portable slide document and optimistic edit commands."""

from __future__ import annotations

import copy
import math
import re
import uuid
from motion import CATALOG
from equations import normalize
import richtext
import component_resources as libraries
from pptx_motion import valid_motion

FORMAT = "classpage/1"
MAX_HTML_CHARS = 16_000_000
PLAYBACK_MODES = ("auto", "step", "interactive", "hybrid")
DEFAULT_PAPER = "#FFFFFF"
TYPES = {
    "ink",
    "text",
    "rect",
    "ellipse",
    "arrow",
    "line",
    "image",
    "formula",
    "table",
    "chart",
    "audio",
    "video",
    "component",
}
EFFECTS = {"appear", "fade", "rise", "zoom", "pulse", "exit", "flyout", "component", "custom-path", *CATALOG["effects"]}
TRANSITIONS = {"none", "fade", "push", "zoom", *CATALOG["transitions"]}
ASSET = re.compile(r"[a-f0-9]{64}")
MISSING = object()


class Conflict(ValueError):
    pass


def uid():
    return uuid.uuid4().hex


def check(ok, message):
    if not ok:
        raise ValueError(message)


def number(value, low, high):
    return type(value) in (int, float) and math.isfinite(value) and low <= value <= high


def string(value, limit=200000):
    return isinstance(value, str) and len(value) <= limit


def valid_path(path):
    if not string(path, 32768):
        return False
    tokens = re.findall(r"[MmLlCcQqZzEe]|[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", path)
    if not tokens or tokens[0].upper() != "M" or "".join(tokens) != re.sub(r"[\s,]+", "", path):
        return False
    count, arity = 0, 0
    for i, token in enumerate(tokens):
        if token.isalpha():
            if arity and (count == 0 or count % arity):
                return False
            cmd = token.upper()
            if cmd == "E" and i != len(tokens) - 1:
                return False
            arity = {"M": 2, "L": 2, "Q": 4, "C": 6, "Z": 0, "E": 0}[cmd]
            count = 0
        else:
            if not arity or not number(float(token), -10000, 10000):
                return False
            count += 1
    return not arity or (count > 0 and count % arity == 0)


def color(value):
    return (
        isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None
    )


def ordered(container, field):
    items, order = container[field], container["order"]
    check(
        isinstance(items, dict)
        and isinstance(order, list)
        and len(order) == len(items)
        and set(order) == set(items),
        "顺序和对象集合不一致",
    )
    for key in items:
        check(
            isinstance(key, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key)
            and key not in {"__proto__", "constructor", "prototype"},
            "无效对象 ID",
        )
    return items


def asset_ids(deck):
    ids = set(libraries.references(deck))
    for face in deck.get("pptFonts",[]):
        ids.add(face["asset"])
    for slide in deck["slides"].values():
        ids.update(slide[k] for k in ("reference", "backdrop", "webPage") if slide.get(k))
        ids.update(
            obj[k]
            for obj in slide["elements"].values()
            for k in ("asset", "poster", "pptOriginalMedia")
            if obj.get(k)
        )
    return ids


def validate(deck):
    check(
        deck["format"] in (FORMAT, libraries.FORMAT)
        and string(deck["title"], 160)
        and deck["title"].strip(),
        "无效幻灯片格式或名称",
    )
    check(all(number(deck[k], 20, 10000) for k in ("width", "height")), "画布尺寸无效")
    check(
        color(deck["theme"]["accent"]) and color(deck["theme"]["paper"]), "主题颜色无效"
    )
    fonts=deck.get("pptFonts",[])
    check(isinstance(fonts,list) and len(fonts)<=24 and all(
        isinstance(f,dict) and string(f.get("family"),128) and f["family"].strip()
        and type(f.get("bold")) is bool and type(f.get("italic")) is bool
        and isinstance(f.get("asset"),str) and ASSET.fullmatch(f["asset"]) for f in fonts),
        "内嵌字体记录无效")
    slides = ordered(deck, "slides")
    check(0 < len(slides) <= 2000, "幻灯片需要 1–2000 页")
    boards = deck.get("boards", [])
    check(isinstance(boards, list) and len(boards) <= 2000, "黑板列表无效")
    board_pages = []
    for board in boards:
        check(isinstance(board, dict) and set(board) in ({"order", "elements"},
                {"width", "height", "order", "elements"}), "黑板格式无效")
        if "width" in board:
            check(all(number(board[k],1,100000) for k in ("width","height")), "黑板尺寸无效")
        strokes = ordered(board, "elements")
        check(all(isinstance(o, dict) and o.get("type") == "ink" and
                  not any(k in o for k in ("asset", "html", "pptText", "original", "poster", "pptOriginalMedia"))
                  for o in strokes.values()), "黑板只能包含笔迹")
        # Reuse the slide ink checks, without putting boards into the presentation order.
        board_pages.append(dict(board, title="", notes="", background="#ffffff", transition="none", steps=[]))
    uses_libraries = False
    for slide in [*slides.values(), *board_pages]:
        if "webPage" in slide:
            check(isinstance(slide["webPage"],str) and ASSET.fullmatch(slide["webPage"]), "网页资源标识无效")
        check(string(slide["title"], 500) and string(slide["notes"]), "无效标题或备注")
        check(
            color(slide["background"])
            and slide["transition"] in TRANSITIONS,
            "无效页面样式",
        )
        check(number(slide.get("transitionDuration", 0.3), 0, 20), "无效切换时长")
        items = ordered(slide, "elements")
        check(len(items) <= 5000, "页面对象过多")
        for object_id, obj in items.items():
            check(isinstance(obj, dict), f"对象 {object_id} 必须是包含 type 等字段的对象")
            check(isinstance(obj.get("type"), str) and obj["type"] in TYPES,
                  f"对象 {object_id} 的 type 无效。允许值为 " + ", ".join(sorted(TYPES)))
            check(string(obj.get("name"), 500), f"对象 {object_id} 的 name 必须是最多 500 个字符的字符串")
            check(string(obj.get("text")), f"对象 {object_id} 的 text 必须是字符串，图形可用空字符串")
            if "dependencies" in obj:
                refs = obj["dependencies"]
                check(obj.get("type") == "component" and bool(refs)
                      and libraries.resolve(refs) == refs, "组件离线资源引用不完整或未锁定")
                uses_libraries = True
            if obj.get("type") == "ink":
                ink = obj.get("ink")
                check(isinstance(ink, dict), "笔迹数据无效")
                view = ink.get("view")
                check(isinstance(view, list) and len(view) == 4 and
                      all(number(n, -1e7, 1e7) for n in view) and min(view[2:]) >= 0.01, "笔迹坐标范围无效")
                masks = ink.get("masks")
                check(isinstance(masks, list), "笔迹擦除数据无效")
                for line in [ink, *masks]:
                    check(isinstance(line, dict), "笔迹线条无效")
                    points = line.get("points")
                    check(isinstance(points, list) and points and all(
                        isinstance(p, dict) and all(number(p.get(k), -1e7, 1e7) for k in ("x","y"))
                        for p in points), "笔迹采样无效")
                for mask in masks:
                    matrix = mask.get("matrix")
                    check(number(mask.get("width"), 0.01, 1e5) and isinstance(matrix, list) and len(matrix) == 6
                          and all(number(n, -1e14, 1e14) for n in matrix), "笔迹擦除变换无效")
            if obj.get("type") == "component":
                if "playbackMode" in obj:
                    check(obj["playbackMode"] in PLAYBACK_MODES,
                          "组件 playbackMode 应为 auto、step、interactive 或 hybrid")
                check(type(obj.get("rememberState", False)) is bool,
                      "组件 rememberState 必须为布尔值")
                if "localPlayback" in obj:
                    check(obj["localPlayback"] in ("pause", "replay", "basic", "full"),
                          "局部播放控件应为 pause、replay、basic 或 full")
                source = obj.get("html")
                check(isinstance(source, str), "互动组件需要 HTML 源码")
                check(len(source) <= MAX_HTML_CHARS,
                      f"互动组件 HTML 共 {len(source):,} 个字符，超过单个组件 {MAX_HTML_CHARS:,} 个字符的上限。请拆分组件或减少内嵌媒体。")
                params, actions = obj.get("parameters", {}), obj.get("actions", [])
                check(isinstance(params, dict) and len(params) <= 128 and all(
                    string(k, 80) and (type(v) is bool or number(v, -1e12, 1e12) or string(v, 8192))
                    for k, v in params.items()), "无效组件参数")
                check(isinstance(actions, list) and len(actions) <= 128 and
                      all(string(a, 80) and a for a in actions) and len(actions) == len(set(actions)), "无效组件动作")
                if "entryAction" in obj:
                    check(obj["entryAction"] in actions, "进入时动作必须在组件 actions 中声明")
            for field in ("x", "y", "rotation", "w", "h", "size"):
                low = -100000 if field in ("x", "y", "rotation") else 0.01
                if not number(obj.get(field), low, 100000):
                    raise ValueError(
                        f"对象尺寸无效：页「{slide['title'][:60]}」对象 {object_id} 的 {field} "
                        f"必须是 {low} 到 100000 之间的数字。组件和形状的 size 也须为正数。")
            check(obj["fill"] == "transparent" or color(obj["fill"]), "无效填充")
            check(
                color(obj["color"])
                and obj["align"] in {"left", "center", "right"}
                and type(obj["bold"]) is bool,
                "无效文字样式",
            )
            check(string(obj.get("font", ""), 150), "无效字体")
            if "richText" in obj:
                check(obj["type"] in ("text","formula"),"只有文本框和公式支持 richText")
                richtext.validate(obj["richText"])
        steps = slide["steps"]
        check(isinstance(steps, list) and len(steps) <= 10000, "动画序列无效")
        for step in steps:
            if "pptMotion" in step:
                check(valid_motion(step["pptMotion"]), "无效 PPT 动画参数")
            if "bookmark" in step:
                check(number(step["bookmark"], 0, 86400), "无效媒体起始秒数")
            if step.get("effect") == "component":
                obj = items.get(step.get("target"), {})
                check(obj.get("type") == "component" and step.get("action") in obj.get("actions", []), "组件动作不可用")
            if step.get("effect") == "custom-path" or "path" in step:
                path = step.get("path")
                check(valid_path(path), "请输入有效的归一化运动路径")
            check(
                step["target"] in items
                and step["effect"] in EFFECTS
                and step["trigger"] in {"click", "with", "after"}
                and number(step["duration"], 0, 20)
                and number(step["delay"], 0, 120),
                "无效动画或动画目标",
            )
    check(uses_libraries == (deck["format"] == libraries.FORMAT), "离线资源与幻灯片格式版本不符")
    check(
        all(isinstance(a, str) and ASSET.fullmatch(a) for a in asset_ids(deck)),
        "资源 ID 无效",
    )


def element(kind="text", **values):
    return dict(
        {
            "type": kind,
            "name": "文本框",
            "text": "",
            "x": 80,
            "y": 90,
            "w": 280,
            "h": 80,
            "rotation": 0,
            "size": 28,
            "color": "#172D49",
            "fill": "transparent",
            "align": "left",
            "bold": False,
            "font": "Times New Roman, Microsoft YaHei" if kind in ("text", "table", "formula") else "system-ui",
        },
        **values,
    )


def slide(title):
    return {
        "title": title,
        "notes": "",
        "background": DEFAULT_PAPER,
        "reference": "",
        "backdrop": "",
        "transition": "fade",
        "order": [],
        "elements": {},
        "steps": [],
    }


def blank(title):
    return {
        "format": FORMAT,
        "title": title,
        "width": 960,
        "height": 540,
        "theme": {"accent": "#2463CE", "paper": DEFAULT_PAPER},
        "slides": {"p1": slide("第一页")},
        "order": ["p1"],
    }


def add_element(page, obj, key=None):
    key = key or uid()
    page["elements"][key] = obj
    page["order"].append(key)
    return key


def apply_edits(current, base, edits, *, authored=False):
    check(isinstance(edits, list) and 0 < len(edits) <= 2000, "需要 1–2000 个编辑操作")
    draft, prior = copy.deepcopy(current), copy.deepcopy(base)
    for op in edits:
        path = op["path"]
        check(
            isinstance(path, list)
            and 0 < len(path) <= 6
            and all(isinstance(k, str) and k for k in path)
            and (path[0] in {"title", "width", "height", "theme", "order", "slides"} or path == ["boards"]),
            "无效编辑路径",
        )
        a, b = draft, prior
        part = (len(path)==6 and path[0]=="slides" and path[2]=="elements" and path[4]=="richText")
        for key in path[:4] if part else path[:-1]:
            if (
                not isinstance(a, dict)
                or key not in a
                or not isinstance(b, dict)
                or key not in b
            ):
                raise Conflict("上级对象已更改：" + "/".join(path))
            a, b = a[key], b[key]
        key = path[-1]
        check(isinstance(a, dict) and isinstance(b, dict), "请整体替换有序列表")
        if part:
            check(not op.get("remove"),"请修改富文本结构来删除片段")
            richtext.edit_part(a,b,key,op.get("value"),Conflict)
            continue
        if len(path)==5 and key in ("text","omml","richText") and a.get("richText")!=b.get("richText"):
            raise Conflict("文本框内容或样式已更新，请刷新后重试")
        if len(path)==5 and key=="richText" and any(a.get(k)!=b.get(k) for k in ("text","omml","type")):
            raise Conflict("文本框原文已更新，请刷新后重试")
        if a.get(key, MISSING) != b.get(key, MISSING):
            raise Conflict("属性已由其他操作者修改：" + "/".join(path))
        if op.get("remove") is True:
            check(key in a, "要移除的属性不存在")
            del a[key], b[key]
        else:
            a[key] = copy.deepcopy(op["value"])
            b[key] = copy.deepcopy(op["value"])
    libraries.bind(draft, FORMAT)
    validate(draft)
    return normalize(draft,current,authored=authored)
