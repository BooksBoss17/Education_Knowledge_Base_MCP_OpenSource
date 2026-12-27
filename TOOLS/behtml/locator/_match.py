"""Exact matching. Prefer abstention when textual or geometric evidence is weak."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import re
import unicodedata

_WIDTH = {i: chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)}
_WIDTH.update(str.maketrans({"。": ".", "“": '"', "”": '"', "‘": "'", "’": "'"}))
_NUMBER = re.compile(r"^(?:第([1-9]\d{0,2})题[:、.]?|([1-9]\d{0,2})[、.](?!\d)|\(([1-9]\d{0,2})\))")
_OPTION = re.compile(r"^(?:[A-H][、.:)](?!\d)|\([A-H]\)|\[[A-H]\]|选项|备选项)", re.I)
_SOLUTION = re.compile(r"^(?:[\[(【]?(?:参考答案|答案|解析|解答|详解|解题思路|提示|评析|解[:：])|"
                       r"answers?\b|solutions?\b|explanation\b)", re.I)
_ANSWER_SECTION = re.compile(r"^(?:[\[(【]?)"
                             r"(?:(?:试题|试卷|练习|参考)?答案(?:与|及|和)?(?:解析|详解|解答)?"
                             r"|(?:参考)?(?:解析|详解|解答)|solutions?|answer ?key)"
                             r"(?:[】\]\):.].*|$)", re.I)
_FIGURE = re.compile(
    r"!\s*\[|asset:|data:image|如[左右上下]所示|图|如表|见表|"
    r"表中|下表|见原卷|见原文|公式|题干缺失|缺失|待补|MathType|Equation|"
    r"待核|未识别|识别失败|OCR|"
    r"\b(?:fig(?:ure)?[ .\d]|diagram|image|illustration|table\s+\d)", re.I)
_FORMULA = re.compile(r"[$\\^_\x60=<>|{}∫√±×÷→∑∏∇≈≠≤≥π∞⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]|[0-9A-Za-z][+*/-][0-9A-Za-z]")
_CJK = re.compile("[\u3400-\u9fff]")
_ASCII_GAP = re.compile(r"(?<=[a-zA-Z0-9])\s+(?=[a-zA-Z0-9])")
_INLINE_OPTIONS = re.compile(r"(?:^|\s|[?。！;；])(?:[A-H][.、:)]|\([A-H]\))(?=[^\d]|$)")
_UNCERTAIN = re.compile(r"[\ufffd\ufffc\u25a1\ue000-\uf8ff\u202a-\u202e\u2066-\u2069]")


def normalized(s):
    # Do not compatibility-fold superscripts, math symbols or case.
    s = unicodedata.normalize("NFC", s).translate(_WIDTH)
    s = _ASCII_GAP.sub("\x01", s)
    return "".join(s.split()).replace("\x01", " ")


def _prefix(s):
    label = _NUMBER.match(s)
    if not label:
        return None, s
    return next(x for x in label.groups() if x), s[label.end():].lstrip()


def query(snippet):
    if type(snippet) is not str or not 1 <= len(snippet) <= 4096:
        return None
    s = snippet.strip().translate(_WIDTH)
    if any(unicodedata.category(c) in ("Cf", "Cs", "Co", "Cn") or
           (unicodedata.category(c) == "Cc" and c not in "\n\r\t") for c in s):
        return None
    if (_UNCERTAIN.search(s) or _FIGURE.search(s) or _INLINE_OPTIONS.search(s) or
            re.search(r"\[[^\]]*\]\s*[(\[]|^#{1,6}\s|^[-+*]\s", s, re.M)):
        return None
    s = re.sub(r"(\*\*|__)([^*_\n]{1,1024})\1", r"\2", s)
    s = re.sub(r"(?m)^(\s*\d{1,3})\\\.", r"\1.", s)
    if len(re.findall(r"(?:[A-H][.、:)]|\([A-H]\))(?!\d)", s)) >= 2:
        return None
    if _FORMULA.search(s) or "*" in s:
        return None
    for line in s.splitlines():
        plain = normalized(line)
        if _OPTION.match(plain) or _SOLUTION.match(plain):
            return None
    number, text = _prefix(normalized(s))
    if not 14 <= len(text) <= 1024 or _OPTION.match(text) or _SOLUTION.match(text):
        return None
    han = _CJK.findall(text)
    words = re.findall(r"[A-Za-z]{2,}", text)
    enough_chinese = len(han) >= 14 and len(set(han)) >= 9
    enough_english = (len(words) >= 7 and len({w.lower() for w in words}) >= 6
                      and sum(map(len, words)) >= 32)
    if not (enough_chinese or enough_english):
        return None
    return (number, text)


@dataclass(slots=True)
class Line:
    page: int
    text: str
    left: float
    top: float
    right: float
    bottom: float
    reliable: bool
    margin: bool

    def center(self):
        return (self.top + self.bottom) / 2


def _join(lines):
    parts, starts, size, previous = [], [], 0, ""
    for line in lines:
        if (previous and previous[-1].isascii() and previous[-1].isalnum()
                and line.text[0].isascii() and line.text[0].isalnum()):
            parts.append(" ")
            size += 1
        starts.append(size)
        parts.append(line.text)
        size += len(line.text)
        previous = line.text
    return "".join(parts), starts


def _continuous(lines):
    """Never glue separate columns, disconnected fragments or arbitrary pages."""
    for a, b in zip(lines, lines[1:]):
        if abs(a.left - b.left) > .10:
            return False
        if a.page == b.page:
            height = max(a.bottom - a.top, b.bottom - b.top)
            gap = b.center() - a.center()
            if not (.45 * height <= gap <= min(.065, 2.45 * height)):
                return False
        elif not (a.page + 1 == b.page and a.center() >= .70 and b.center() <= .28):
            return False
    return True


def _distinct(text, full):
    # A rival carrying two independent stretches is enough to abstain.
    third = len(text) // 3
    anchors = [text[:third], text[third:2 * third], text[2 * third:]]
    if len(set(anchors)) < 3:
        return False
    repeated = 0
    for part in anchors:
        pos = full.find(part)
        if pos >= 0 and full.find(part, pos + 1) >= 0:
            repeated += 1
    return repeated < 2


def _rival(text, body, expected):
    """Catch two changes in different thirds without using fuzzy evidence as a hit."""
    if len(text) < 15:
        return False
    radius = max(2, min(12, len(text) // 10))
    offsets = []
    for i in range(5):
        start = i * len(text) // 5
        piece = text[start:(i + 1) * len(text) // 5]
        pos = body.find(piece)
        while pos >= 0:
            projected = pos - start
            if abs(projected - expected) > radius:
                offsets.append((projected, i))
                if len(offsets) > 5000:
                    return True
            pos = body.find(piece, pos + 1)
    offsets.sort()
    for index, (pos, part) in enumerate(offsets):
        aligned = {part}
        for k in range(index + 1, len(offsets)):
            other, slot = offsets[k]
            if other - pos > radius:
                break
            aligned.add(slot)
            if len(aligned) >= 3:
                return True
    return False


def _enough_on_page(text):
    return len(_CJK.findall(text)) >= 8 or len(re.findall(r"[a-zA-Z]", text)) >= 16


def candidate(all_lines, needle):
    number, text = needle
    rows = [line for line in all_lines if not line.margin]
    body, starts = _join(rows)
    pos = body.find(text)
    if pos < 0 or body.find(text, pos + 1) >= 0:
        return None
    if not _distinct(text, body) or not _distinct(text, _join(all_lines)[0]):
        return None
    if _rival(text, body, pos):
        return None
    stop = pos + len(text)
    i, j = bisect_right(starts, pos) - 1, bisect_right(starts, stop - 1) - 1
    hit = rows[i:j + 1]
    if not hit or len(hit) > 32 or not all(row.reliable for row in hit):
        return None
    first, last = hit[0].page, hit[-1].page
    if last - first > 1 or not _continuous(hit):
        return None
    # A sentence quoted in a longer stem, a solution or an option is not its source.
    prefix = body[starts[i]:pos]
    label, rest = _prefix(prefix)
    if rest or (number is not None and number != label):
        return None
    if prefix and _prefix(hit[0].text)[0] != label:
        return None
    suffix = hit[-1].text[stop - starts[j]:]
    if suffix not in ("", ".", "?", "!"):
        return None
    if any(_OPTION.match(line.text) or _SOLUTION.match(line.text) for line in hit):
        return None
    if i and rows[i - 1].page == first and (
            _SOLUTION.match(rows[i - 1].text)
            or (label is None and _OPTION.match(rows[i - 1].text))):
        return None
    for row in all_lines:
        if row is hit[0]:
            break
        if _ANSWER_SECTION.match(row.text):
            return None
    if j + 1 < len(rows):
        after = rows[j + 1]
        end = hit[-1]
        # A nearby unlabelled continuation might supply the rest of the stem.
        if (after.page == end.page and after.center() - end.center() < 2.25 * (end.bottom - end.top)
                and abs(after.left - end.left) < .10 and not _NUMBER.match(after.text)
                and not _OPTION.match(after.text) and not _SOLUTION.match(after.text)):
            return None
    if first != last:
        boundary = next(k for k in range(i + 1, j + 1) if rows[k].page == last)
        if not (_enough_on_page(body[pos:starts[boundary]]) and
                _enough_on_page(body[starts[boundary]:stop])):
            return None
    return first, last
