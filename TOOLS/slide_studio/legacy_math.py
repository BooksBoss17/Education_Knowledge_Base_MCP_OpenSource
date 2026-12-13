"""Read Equation Editor objects without activating any application or macro."""
import sys
from xml.etree import ElementTree as ET

from equations import office_math
from ppt_native_math import equation_stream,from_payload,verified,MAX_PAYLOAD


def convert(data):
    payload=data if data[:1] in (b"\x03",b"\x05") else equation_stream(data)
    if not payload:raise ValueError("No equation stream")
    try:
        return from_payload(payload)
    except (ValueError, IndexError, KeyError):
        # For v5-only constructs not represented in the native converter, the
        # legacy MathML bridge remains available. Never reuse the ambiguous v3 tag mapping.
        if payload[0]!=5 or data is payload:raise
        from keye_mtef import mtef_to_mathml
        mathml=mtef_to_mathml(data)
        if not mathml or not "".join(ET.fromstring(mathml).itertext()).strip():
            raise ValueError("Empty equation") from None
        return verified(office_math(mathml))


if __name__=="__main__":
    data=sys.stdin.buffer.read(MAX_PAYLOAD+1)
    if len(data)>MAX_PAYLOAD:raise ValueError("Equation too large")
    sys.stdout.buffer.write(convert(data).encode("utf8"))
