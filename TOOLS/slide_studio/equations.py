"""Canonical Office Math payload for editable presentation equations."""
import re
from functools import lru_cache
from html.parser import HTMLParser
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
    if name in {"annotation","annotation-xml"}:
        return []
    if name=="mfenced":
        separators="".join(node.get("separators",",").split())
        body=[]
        for i,child in enumerate(node):
            if i and separators:
                body.append(run(separators[min(i-1,len(separators)-1)]))
            body.extend(from_mathml(child))
        return [run(node.get("open","(")),*body,run(node.get("close",")"))]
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


OMML_RULE = (
    "所有面向观众展示的数学公式必须以 OMML 为源。页面用 type='formula' 和 omml（Office Math XML），"
    f"在 m:oMath 根元素声明 xmlns:m=\"{NS}\"；"
    "分式用 m:f，内含 m:num 与 m:den，显示上下分子分母。不要用普通文本、斜杠文本、LaTeX 字面量、"
    "图片或手绘线代替公式。互动组件内静态公式用 <script type=\"application/omml+xml\"> 放置 OMML，"
    "动态公式可用 window.studioFormula(omml) 创建显示节点。计算逻辑照常使用 JavaScript。"
)

# These are explicit math notations and simple standalone equations. Ordinary
# prose, URLs, unit labels and program arithmetic remain legitimate content.
LATEX_MARK = re.compile(r"\\(?:[dt]?frac|sqrt)\s*[\[{]|\\\(|\\\[|\$\$[^$]+\$\$|\$[^$\n]*[=^_/][^$\n]*\$")
EQUALITY = re.compile(r"\s*[^\W\d_](?:[_₀-₉]\w*)?\s*=\s*[\w\s+\-−*/×÷^√().{}²³⁴⁵⁶⁷⁸⁹]+\s*")
INLINE_FRACTION = re.compile(r"(?<![\w?&/])[A-Za-zα-ωΑ-Ω]\s*=\s*[√(]*[A-Za-zα-ωΑ-Ω\d().^+\-* ]{1,64}/\s*[A-Za-zα-ωΑ-Ω\d(]")
FRACTION_TEXT = re.compile(r"(?<!\w)(?:[^\W\d_]|\d+|\))\s*/\s*(?:[^\W\d_](?!\w)|\d+|\()")
SIMPLE_FRACTION = re.compile(r"\s*(?:[a-zα-ω]|\d+)\s*/\s*(?:[a-zα-ω]|\d+)\s*")
UNIT_OR_MONTH = re.compile(r"(?:m/s|g/l|g/L|l/s|L/s|g/s|m/h|J/s|N/m|[12]\d{3}/(?:0?[1-9]|1[0-2]))")


class FormulaFormatError(ValueError):
    """An identifiable display formula does not use the author's OMML contract."""


def check_display_text(text):
    if UNIT_OR_MONTH.fullmatch(text.strip()):
        return
    if (LATEX_MARK.search(text) or EQUALITY.fullmatch(text) or INLINE_FRACTION.search(text) or SIMPLE_FRACTION.fullmatch(text)
            or re.search(r"<(?:math\b|m:oMath\b)", text, re.I)):
        raise FormulaFormatError("请用原生 formula 对象或组件 OMML 公式展示数学表达式；分式使用 m:f、m:num、m:den")


def check_omml(markup):
    if not isinstance(markup, str) or not is_omml(markup):
        raise FormulaFormatError("omml 必须是包含 Office Math 命名空间的 m:oMath 或 m:oMathPara")
    root = ET.fromstring(markup)
    ns = {"m": NS}
    for f in root.iter(f"{{{NS}}}f"):
        for key in ("num", "den"):
            items = f.findall("m:" + key, ns)
            if len(items) != 1 or not any((t.text or "").strip() for t in items[0].iter(f"{{{NS}}}t")):
                raise FormulaFormatError("OMML 分式必须在 m:num 和 m:den 中分别填写分子和分母")
        style = f.find("m:fPr/m:type", ns)
        if style is not None and style.get(f"{{{NS}}}val", "bar") != "bar":
            raise FormulaFormatError("请用带横线的上下分式（m:f 的默认 bar 样式）")
    for node in root.iter(f"{{{NS}}}t"):
        text = node.text or ""
        if UNIT_OR_MONTH.fullmatch(text.strip()):
            continue
        if LATEX_MARK.search(text) or FRACTION_TEXT.search(text) or text.strip() == "/":
            raise FormulaFormatError("OMML 中的分式须用 m:f、m:num 和 m:den，不能把斜杠分式直接放在 m:t 中")
    if any(node.tag.rsplit("}", 1)[-1] == "mfrac" for node in root.iter()):
        raise FormulaFormatError("请把 MathML 的 mfrac 转为 OMML 的 m:f")
    return root


class ComponentMath(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignore = []
        self.omml_script = False

    def handle_starttag(self, name, attrs):
        if name in ("pre", "code", "script", "style", "textarea"):
            self.omml_script = name == "script" and not self.ignore and dict(attrs).get("type") == "application/omml+xml"
            self.ignore.append(name)
        elif not self.ignore and name in ("math", "m:omath", "m:omathpara"):
            raise FormulaFormatError("互动场景请用 application/omml+xml 公式块或 studioFormula(omml)")

    def handle_endtag(self, name):
        if self.ignore and self.ignore[-1] == name:
            self.ignore.pop()
            self.omml_script = False

    def handle_data(self, data):
        if self.omml_script:
            check_omml(data.strip())
        elif not self.ignore:
            check_display_text(data)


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
        if name == "rad":
            degree=field("deg")
            return r"\sqrt" + ("["+degree+"]" if degree else "") + "{" + field("e") + "}"
        if name=="d":
            def delimiter(k,default):
                value=item.find(f"{{{NS}}}dPr/{{{NS}}}"+k)
                return value.get(f"{{{NS}}}val",default) if value is not None else default
            return delimiter("begChr","(")+delimiter("sepChr","|").join(map(linear,children))+delimiter("endChr",")")
        if name=="nary":
            symbol=item.find(f"{{{NS}}}naryPr/{{{NS}}}chr")
            sign=symbol.get(f"{{{NS}}}val","∫") if symbol is not None else "∫"
            return sign+"_{"+field("sub")+"}^{"+field("sup")+"}"+field("e")
        if name in ("m","mr","eqArr"):
            return ("，" if name=="mr" else "；").join(map(linear,children))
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


def normalize(deck, previous=None, *, authored=False):
    from richtext import sync,follow_paragraphs
    from ppt_richtext import recover
    for page_id, slide in deck["slides"].items():
        old_page = (previous or {}).get("slides", {}).get(page_id, {})
        old = old_page.get("elements", {})
        keep_timeline=old_page.get("steps")==slide.get("steps")
        for key,obj in slide["elements"].items():
            prior = old.get(key, {})
            if prior.get("pptTableLocked") and any(obj.get(k)!=prior.get(k) for k in
                    ("omml","text","richText","font","size","color","align","bold","fill")):
                raise ValueError("此公式表格含复杂结构，请在源文件中修改后再导入")
            if not previous and not authored:
                recover(obj)
            if "richText" in obj:
                sync(obj,prior,authored)
                if keep_timeline and prior.get("richText"):
                    follow_paragraphs(slide["steps"],key,prior["richText"],obj["richText"])
                continue
            if "richText" in prior and obj.get("type") in ("text","formula"):
                raise ValueError("请保留 richText，按片段修改文字和公式")
            if not authored:
                normalize_object(obj, prior)
                continue
            kind = obj.get("type")
            changed = kind != prior.get("type") or obj.get("text") != prior.get("text")
            changed_math = changed or obj.get("omml") != prior.get("omml")
            if kind == "formula" and changed_math and "omml" in obj and obj["omml"] != prior.get("omml"):
                math = check_omml(obj["omml"])
                if not obj.get("text") or obj.get("text") == prior.get("text"):
                    obj["text"] = input_for_omml(math)
            normalize_object(obj, prior)
            if kind == "formula" and changed_math:
                math = check_omml(obj["omml"])
                source = obj["text"].strip()
                if (not source.startswith("<") and not UNIT_OR_MONTH.fullmatch(source)
                        and (r"\frac" in source or FRACTION_TEXT.search(source))
                        and math.find(".//m:f", {"m":NS}) is None):
                    raise FormulaFormatError("公式输入含有分式，请在 OMML 中提供对应的 m:f 结构")
            elif changed and kind in {"text", "rect", "ellipse", "line", "arrow", "table", "chart"}:
                for label in re.split(r"[\n\t]", obj["text"]):
                    try:
                        check_display_text(label)
                    except FormulaFormatError as error:
                        raise FormulaFormatError(
                            f"页 {page_id} 的对象 {key} 含公式。请单独使用公式框，保留说明文字。{error}"
                        ) from error
            elif kind == "component" and (kind != prior.get("type") or obj["html"] != prior.get("html")):
                parser = ComponentMath()
                parser.feed(obj["html"])
                parser.close()
    return deck
