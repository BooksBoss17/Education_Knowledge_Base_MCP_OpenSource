"""Bundled first-use guide and a lightweight sample for editor tests."""
import hashlib
import json

from deck import add_element, blank, element, slide
from portable import PackageReader, ROOT


GUIDE = ROOT / "templates" / "可页上手指南.htmlppt"
GUIDE_SHA256 = "0ef5c9dc50f10ef15e73eb2b6dc6f320e5813c33fb6fa1abadc257214e4d5756"


def guide_package():
    """Read the shipped document as data, without opening it as a working file."""
    raw = GUIDE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != GUIDE_SHA256:
        raise ValueError("可页上手指南校验失败")
    from htmlppt import MAGIC, read_htmlppt
    if raw.startswith(MAGIC):
        from io import BytesIO
        return read_htmlppt(BytesIO(raw))
    reader = PackageReader()
    reader.feed(raw.decode("utf-8-sig"))
    reader.close()
    if not reader.has_package:
        raise ValueError("缺少内置教程文稿")
    return json.loads("".join(reader.text))


def example():
    deck = blank("从提纲到演示")
    cover = deck["slides"]["p1"]
    cover["title"] = "从提纲到演示"

    def put(page, key, kind, **values):
        add_element(page, element(kind, **values), key)

    put(cover, "rule", "rect", name="标题线", x=58, y=92, w=54, h=4, fill="#2463CE")
    put(cover, "topic", "text", name="标签", text="可页使用示例", x=58, y=109, w=340, h=32,
        size=18, color="#365A88", bold=True)
    put(cover, "title", "text", name="标题", text="从提纲到演示", x=53, y=163, w=465, h=95,
        size=55, bold=True, color="#172D49")
    put(cover, "lead", "text", name="导语", text="与 Agent 一起整理思路、编辑页面，\n把演示分享给观众。",
        x=58, y=288, w=460, h=94, size=24, color="#445D79")

    for i, (name, caption) in enumerate([("提纲", "明确要传达的信息"), ("编辑", "调整内容与呈现顺序"), ("放映", "按观众的视角检查")]):
        y = 82 + i * 126
        put(cover, f"card{i}", "rect", name=name+"底板", x=540, y=y, w=351, h=98, fill="#EAF2FF")
        put(cover, f"heading{i}", "text", name=name, text=name, x=564, y=y+10, w=290, h=37,
            size=27, bold=True, color="#194C9C")
        put(cover, f"detail{i}", "text", name=name+"说明", text=caption, x=564, y=y+52, w=300, h=34,
            size=19, color="#354F70")
        if i < 2:
            put(cover, ("incoming","outgoing")[i], "line", name="流程连接线", x=564,y=y+98,
                w=2,h=28,fill="#88A9D5")

    for i, (title, body, note) in enumerate([
        ("给 Agent 一条具体的修改意见", "选中要修改的对象，在协作对话里说明目标。", "例如：把这一页的三条结论依次呈现，每次点击显示一条。"),
        ("交付可编辑或可放映的文件", "用 HTMLPPT 保留可编辑的页面、素材和动画。", "分享时可以导出为 HTML，观众用浏览器就能离线放映。"),
    ], 2):
        page = slide(title)
        put(page,"heading","text",name="标题",text=title,x=58,y=84,w=840,h=88,size=44,bold=True,color="#172D49")
        put(page,"body","text",name="正文",text=body,x=60,y=214,w=828,h=94,size=28,color="#364D68")
        put(page,"note","text",name="说明",text=note,x=60,y=345,w=828,h=85,size=22,color="#536980")
        deck["slides"][f"p{i}"] = page
        deck["order"].append(f"p{i}")
    return deck
