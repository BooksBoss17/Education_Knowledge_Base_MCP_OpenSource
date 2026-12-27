"""Passive, in-memory compatibility for native Word equations.

Writer's equation parser can consume certain symbols as unfinished operators
or as StarMath keywords. Never edit the input archive or rewrite an image.
The zero-width word joiner below is a temporary parse boundary, not a new operand.
"""
from __future__ import annotations
import copy
import re

M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
BOUNDARY = "\u2060"  # WORD JOINER. Not ZERO WIDTH JOINER (U+200D).


def _text(run):
    if run.tag != M+"r" or run.find(M+"rPr/"+M+"nor") is not None:
        return None
    nodes = run.findall(M+"t")
    if len(nodes) != 1 or not nodes[0].text:
        return None
    if any(not isinstance(x.tag, str) or x.tag.rsplit("}", 1)[-1] not in ("t", "rPr") for x in run):
        return None
    return nodes[0]


def _value(run):
    node = _text(run)
    return node.text if node is not None else ""


def _mark_empty(node):
    text = node.makeelement(M+"t")
    text.text = BOUNDARY
    run = node.makeelement(M+"r")
    run.append(text)
    node.append(run)


def prepare_equation(equation):
    """Preserve math operands and their properties, limit changes to known forms."""
    if equation.tag != M+"oMath" or not len(equation):
        return False
    parts = list(equation)
    # Do not split fields, embedded objects or runs with explicit normal prose.
    if any(isinstance(e.tag,str) and
           e.tag.rsplit("}",1)[-1] in ("fldChar","instrText","object","drawing","pict")
           for e in equation.iter()):
        return False
    changed = False
    for node in parts:
        s = _value(node)
        if not s:
            continue
        # Only mathematical adjacency following a sign, e.g. v0 + gt or q=It.
        # Plain words, general substrings, case and other command names are left alone.
        match = re.fullmatch(r"([A-Za-z0-9]{0,8}[+=−-])(It|gt)",s)
        if not match:
            continue
        _text(node).text = match[1]
        prev = node
        for char in match[2]:
            new = copy.deepcopy(node)
            _text(new).text = char
            prev.addnext(new)
            prev = new
        changed = True

    for left,right in zip(parts,parts[1:]):
        if _value(left) in ("<",">") and _value(right) == _value(left):
            _text(left).text += BOUNDARY
            changed = True

    # A partial equation can have the other operand as regular text, a drawing
    # or a separate Word equation. Leave it there instead of inventing one.
    if _value(parts[0]) in ("=","<",">","+"):
        node = _text(parts[0])
        node.text = BOUNDARY + node.text
        changed = True
    if _value(parts[-1]).lstrip(BOUNDARY) in ("=","+","-","−",">","<"):
        _text(parts[-1]).text += BOUNDARY
        changed = True

    for part in parts:
        if part.tag == M+"sPre" and [x.tag for x in part] == [M+"e",M+"sub",M+"sup"]:
            # Some editors serialize the base before the left scripts. Respect
            # each named operand rather than swapping the base and the index.
            base,sub,sup = list(part)
            if len(base) and len(sub) and len(sup)==0 and not sup.text:
                part.append(base)
                _mark_empty(sup)
                changed = True
        elif part.tag == M+"eqArr" and len(part) == 2 and all(
                x.tag == M+"e" and not len(x) and not x.text for x in part):
            for row in part:
                _mark_empty(row)
            changed = True
    return changed
