"""Execute a single educational MCP request in a private interpreter."""
import base64
import json
from pathlib import Path
import sys

adapter = Path(__file__).resolve().parent
package = adapter.parent
sys.path[:0] = [str(package), str(adapter)]

import component_resources as resources
from deck import blank, check, element
from kb_files import Access, export_document, import_documents
from mcp_stdio import TOOLS, invoke_tool
from store import Store
from studio import DEFAULT_HOME


def execute(request):
    name = request["name"].removeprefix("studio_")
    check(name in TOOLS, "未知可页工具")
    args = request["args"]
    check(isinstance(args, dict), "参数必须为对象")
    access = Access(request["workspace"], request["roots"])
    resources.use_workspace(access.workspace)
    if name == "catalog" and "preview" in args:
        check(args.get("section") == "resources" and isinstance(args.get("name"), str),
              "预览须指定 section=resources 和单个资源名称")
        entry = resources.catalog(args["name"])[0]
        short = entry["id"].partition("@")[0]
        label, hint = resources.PREVIEWS[short]
        value = {"resource": entry, "title": label, "hint": hint}
        choice = args["preview"]
        check(choice in ("cover", "component"), "请选择资源封面或组件示例")
        if choice == "component":
            doc = Store(DEFAULT_HOME / "studio.sqlite").state(args["id"])["deck"] if args.get("id") else blank("")
            width, height = doc["width"], doc["height"]
            w = min(width * .84, height * .84 * 16 / 9)
            h = w * 9 / 16
            value["component"] = element("component", x=(width-w)/2, y=(height-h)/2, w=w, h=h,
                                         **resources.preview(short))
        content = [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]
        if choice == "cover":
            content.append({"type": "image", "mimeType": "image/png",
                            "data": base64.b64encode(resources.cover(short)).decode("ascii")})
        return {"content": content}
    only = name == "import" and args.get("operation") == "convert"
    store = None if only else Store(DEFAULT_HOME / "studio.sqlite")
    if name == "import":
        flag = Path(request["cancel"]) if request.get("cancel") else None
        result = import_documents(store, access, args, flag)
    elif name in ("export", "package"):
        result = export_document(store, access, args, archive=name == "package")
    else:
        return invoke_tool(store, name, args)
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}


if __name__ == "__main__":
    try:
        response = execute(json.load(sys.stdin))
    except Exception as exc:
        response = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
    print(json.dumps(response, ensure_ascii=True))
