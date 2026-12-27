"""Extend the 14 shared Keye contracts only where the workspace adapter differs."""
from copy import deepcopy


def tool_list(shared):
    tools = deepcopy(shared)
    by_name = {entry["name"]: entry for entry in tools}
    catalog = by_name["studio_catalog"]
    note = (" 查询单个资源时，可加 preview=cover 取预览图，或 preview=component 取可编辑组件示例。"
            "须传 section=resources 和 name。组件示例可传 id 以匹配文稿画布；直接把 component 作为对象值插入。")
    if not catalog["description"].endswith(note):
        catalog["description"] += note
    catalog["inputSchema"]["properties"]["preview"] = {"type": "string", "enum": ["cover", "component"]}
    entry = by_name["studio_import"]
    entry["description"] = (
        "单份用 path，批量用 paths，二选一。PPT 和 PPTX 默认用可页原生转换，无需 WPS。"
        "单份还接受二进制或旧文本 HTMLPPT、HTML 或独立网页，导入不执行网页脚本。"
        "默认加入可页文稿库，单份返回 id。operation=convert 仅写 HTMLPPT，须给已有的工作区内 directory。"
        "批量仅接受 PPT 和 PPTX，以输入顺序返回 results，逐项检查 state、id 或 file。"
        "仅在用户确认原稿及同目录视频可信时设置 local_video=true。"
        "知识库正式入库仍使用 ppt-import 的成品检查、原件备份和发布步骤。"
    )
    text = {"type": "string", "minLength": 1}
    entry["inputSchema"] = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "path": {**text, "description": "单份原件。相对路径从知识库工作区解析。"},
            "paths": {"type": "array", "items": text, "minItems": 1, "maxItems": 200,
                      "description": "一批 PPT 或 PPTX，不与 path 同传。"},
            "operation": {"type": "string", "enum": ["import", "convert"], "default": "import"},
            "directory": {**text, "description": "仅 operation=convert 使用。不能写到工作区以外。"},
            "engine": {"type": "string", "enum": ["native", "wps"], "default": "native",
                       "description": "wps 须已安装本机 WPS 演示。"},
            "mode": {"type": "string", "enum": ["auto", "serial", "parallel"], "default": "auto",
                     "description": "自动按负载调度多份，串行逐页，并行按相邻双页。"},
            "local_video": {"type": "boolean", "default": False,
                            "description": "原生模式可显式补入同目录视频。默认关闭。"},
            "reuse": {"type": "boolean", "default": False,
                      "description": "加入库时复用同名同内容的 PPT 工作稿及已有编辑。默认创建独立副本。"},
        },
    }
    export = by_name["studio_export"]
    note = " HTML 可在浏览器独立放映。新版 .htmlppt 为二进制工作文件，请用可页 1.26.36 或更新版本。"
    if not export["description"].endswith(note):
        export["description"] += note
    # The knowledge host supplies its own initialization message. Put the
    # live editing protocol on the corresponding tools so it remains visible.
    edit = by_name["studio_edit"]
    edit["description"] = shared_description(edit["description"]) + (
        " 多步修改用 command.op=task。未配对时以 action=begin 和唯一 request 开始。"
        "配对后使用收到的 feedbackId 作为 taskId，并提供 credential。"
        "先 progress（slide，可带 object、total），再 step（base、唯一 request、edits），"
        "用返回的 revision 继续。status 查状态，被打断立即停止。未配对时 finish 或 fail，"
        "配对时以 studio_session_reply 收尾，勿重复提交步骤。"
    )
    return tools


def shared_description(description):
    return description.split(" 多步修改用 command.op=task。", 1)[0]
