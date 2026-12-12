"""Read an embedded Equation Native stream without activating its OLE server."""
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from equations import office_math


def convert(data):
    from keye_mtef import mtef_to_mathml
    mathml=mtef_to_mathml(data)
    if not mathml or not "".join(ET.fromstring(mathml).itertext()).strip():
        raise ValueError("Empty equation")
    return office_math(mathml)


if __name__=="__main__":
    markup=convert(sys.stdin.buffer.read(8*1024*1024+1))
    sys.stdout.buffer.write(markup.encode("utf8"))

