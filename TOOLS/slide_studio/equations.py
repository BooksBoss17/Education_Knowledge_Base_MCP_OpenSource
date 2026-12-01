"""Canonical Office Math payload for editable presentation equations."""
import re
from functools import lru_cache
from xml.etree import ElementTree as ET

NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
ET.register_namespace("m", NS)


def tag(name, *children):
    element = ET.Element(f"{{{NS}}}{name}")
    element.extend(children)
    return element


def run(value):
    text = tag("t")
    text.text = value
    return tag("r", text)


def fraction(top, bottom):
    return tag("f", tag("num", *top), tag("den", *bottom))


def radical(body, degree=()):
    hidden = tag("degHide")
    hidden.set(f"{{{NS}}}val", "1" if not degree else "0")
    return tag("rad", tag("radPr", hidden), tag("deg", *degree), tag("e", *body))


def from_mathml(node):
    name = node.tag.split("}")[-1]
    parts = [from_mathml(child) for child in node]
    if name == "mfrac" and len(parts) == 2:
        return [fraction(*parts)]
    if name == "msqrt":
        return [radical([n for part in parts for n in part])]
    if name == "mroot" and len(parts) == 2:
        return [radical(*parts)]
    roles = {"msup": ("sSup","e","sup"), "msub": ("sSub","e","sub"),
             "msubsup": ("sSubSup","e","sub","sup"), "mover": ("limUpp","e","lim"),
             "munder": ("limLow","e","lim")}
    if name in roles and len(parts) == len(roles[name])-1:
        kind, *fields = roles[name]
        return [tag(kind, *(tag(field,*body) for field,body in zip(fields,parts)))]
    if name == "munderover" and len(parts) == 3:
        return [tag("limUpp", tag("e", tag("limLow",tag("e",*parts[0]),tag("lim",*parts[1]))), tag("lim",*parts[2]))]
    if name in ("mtable","mtr","mtd"):
        return [tag({"mtable":"m","mtr":"mr","mtd":"e"}[name], *(n for part in parts for n in part))]
    if name == "mspace":
        return [run(" ")]
    return [n for part in parts for n in part] if parts else [run(node.text or "")]


class LinearEquation:
    def __init__(self, text):
        self.tokens = re.findall(r"\\[a-zA-Z]+|\d+(?:\.\d+)?|[^\W\d_]+|\s+|.", text)
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else ""

    def take(self):
        value = self.peek()
        if not value:
            raise ValueError("缺少公式项")
        self.i += 1
        return value

    def accept(self, candidates):
        pos = self.i
        while self.peek().isspace():
            self.i += 1
        if self.peek() in candidates:
            value = self.take()
            while self.peek().isspace():
                self.i += 1
            return value
        self.i = pos
        return None

    def atom(self, depth):
        if depth > 64:
            raise ValueError("公式嵌套过深")
        value = self.take()
        if value in ("(", "{"):
            stop = ")" if value == "(" else "}"
            body = self.sequence(stop, depth+1)
            if self.take() != stop:
                raise ValueError("未闭合的括号")
            return body if value == "{" else [tag("d",tag("e",*body))]
        if value == r"\frac":
            return [fraction(self.atom(depth+1),self.atom(depth+1))]
        if value in (r"\sqrt","√") or (value == "sqrt" and self.peek() == "("):
            return [radical(self.atom(depth+1))]
        return [run(value)]

    def scripted(self, depth):
        body = self.atom(depth)
        while operator := self.accept({"^","_"}):
            key, field = ("sSup","sup") if operator == "^" else ("sSub","sub")
            body = [tag(key, tag("e",*body), tag(field,*self.atom(depth+1)))]
        return body

    def sequence(self, stop="", depth=0):
        result = []
        while self.peek() and self.peek() != stop:
            body = self.scripted(depth)
            while self.accept({"/"}):
                sign = self.accept({"+","-","−"})
                denominator = self.scripted(depth)
                if sign:
                    denominator.insert(0,run(sign))
                body = [fraction(body, denominator)]
            result.extend(body)
        return result


@lru_cache(maxsize=64)
def office_math(text):
    if text.lstrip().startswith("<") and "<!DOCTYPE" not in text.upper():
        try:
            xml = ET.fromstring(text)
            if xml.tag in (f"{{{NS}}}oMath", f"{{{NS}}}oMathPara"):
                return text
            if xml.tag.split("}")[-1] == "math":
                return ET.tostring(tag("oMath", *from_mathml(xml)), encoding="unicode")
        except (ET.ParseError, RecursionError):
            pass
    try:
        nodes = LinearEquation(text).sequence() if len(text) < 8192 else [run(text)]
        return ET.tostring(tag("oMath", *nodes), encoding="unicode")
    except (ValueError, RecursionError):
        return ET.tostring(tag("oMath", run(text)), encoding="unicode")


@lru_cache(maxsize=64)
def is_omml(text):
    if not text or "<!DOCTYPE" in text.upper():
        return False
    try:
        return ET.fromstring(text).tag in (f"{{{NS}}}oMath", f"{{{NS}}}oMathPara")
    except ET.ParseError:
        return False


def input_for_omml(node):
    """Give imported elementary equations editable linear notation; retain the original XML separately."""
    def linear(item):
        name = item.tag.removeprefix(f"{{{NS}}}")
        children = [c for c in item if c.tag.startswith(f"{{{NS}}}") and not c.tag.endswith("Pr")]
        def field(key):
            child = item.find(f"{{{NS}}}{key}")
            return linear(child) if child is not None else ""
        if name == "t":
            return item.text or ""
        if name in {"r","oMath","oMathPara","e","num","den","sup","sub","deg"}:
            return "".join(map(linear, children))
        if name == "f":
            return r"\frac{" + field("num") + "}{" + field("den") + "}"
        if name in {"sSub","sSup","sSubSup"}:
            return field("e") + "".join(op+"{"+field(k)+"}" for op,k in [("_","sub"),("^","sup")] if field(k))
        if name == "rad" and not field("deg"):
            return r"\sqrt{" + field("e") + "}"
        raise ValueError(name)
    try:
        return linear(node)
    except (ValueError, RecursionError):
        return ET.tostring(node, encoding="unicode")


def normalize_object(obj, old=None):
    if obj.get("type") != "formula" or not isinstance(obj.get("text"), str):
        return
    markup = obj.get("omml")
    changed_text = old and old.get("text") != obj["text"] and old.get("omml") == markup
    if changed_text or not isinstance(markup, str) or not is_omml(markup):
        obj["omml"] = office_math(obj["text"])


def normalize(deck, previous=None):
    for page_id, slide in deck["slides"].items():
        old = (previous or {}).get("slides", {}).get(page_id, {}).get("elements", {})
        for key,obj in slide["elements"].items():
            normalize_object(obj, old.get(key))
    return deck
