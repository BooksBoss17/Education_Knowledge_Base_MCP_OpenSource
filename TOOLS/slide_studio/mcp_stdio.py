"""stdio MCP entry for agents using the same transactional document store."""

import base64
import json
import math
import sys
import threading

import session_link
import chat_delivery

from authoring import ANIMATION_GUIDANCE
from equations import OMML_RULE

STR = {"type": "string"}


def props(fields, required):
    return {
        "type": "object",
        "properties": fields,
        "required": required,
        "additionalProperties": False,
    }


TOOLS = {
    "session_pair": (
        "Redeem the one-use code pasted by the user in this chat. Keep the returned credential within this conversation; do not print it. Host and label are display names, not authentication.",
        props({"code": STR, "host": {"type":"string", "enum":list(session_link.HOSTS)}, "label": STR, "thread": STR}, ["code","host"]),
    ),
    "session_receive": (
        "在当前绑定会话取一条留言。status=message 时先用返回的 feedbackId 调用 studio_session_ack，再制作或修改当前稿。未结束的留言可能再次返回。timeout=0 立即取件，默认等 20 秒，最多 45 秒。",
        props({"credential": STR, "timeout": {"type":"integer","minimum":0,"maximum":45}}, ["credential"]),
    ),
    "session_ack": (
        "领取后立即确认，参数 feedback_id 使用上一步返回的 feedbackId。可安全重复确认。随后调用 studio_session_reply 提交内容。",
        props({"credential": STR, "feedback_id": STR}, ["credential","feedback_id"]),
    ),
    "session_reply": (
        "回写已绑定的可页文稿。直接传 credential、feedback_id、reply 和 edits 数组，不包 command，不传目录。每项形如 {path:['slides','p1','title'],value:'新标题'}。仅 scope=deck 可跨页。默认使用留言当时版本；有冲突先检查再重定基线。相同提交可重试。"+OMML_RULE,
        props({"credential":STR,"feedback_id":STR,"reply":STR,"outcome":{"type":"string","enum":["resolved","needs_input"]},
               "base":{"type":"integer","minimum":0},
               "draft_sha256":{"type":"string","description":"本地长内容可选。将 UTF-8 JSON edits 数组写到 receive 返回的 localDraft.path，传入该文件的 SHA-256 代替 edits。"},
               "edits":{"type":"array","items":{"type":"object",
                  "properties":{"path":{"type":"array","items":STR},"value":{"description":"原生 JSON 值，保留对象、数组和数字类型"},"remove":{"type":"boolean"}},
                  "required":["path"]}}}, ["credential","feedback_id","reply"]),
    ),
    "catalog": ("Before planning a presentation, read section=authoring; pass id for an existing deck's actual canvas. Also lists effects, transitions, templates or resources. Use section=resources for offline component libraries; optional name returns API usage. Declare dependencies on a component by name. Supply a template name for its editable HTML and defaults.", props({"section": STR, "name": STR, "id": STR}, [])),
    "library": ("List locally editable presentations.", props({}, [])),
    "inspect": (
        "Inspect page list or a single slide, stable object IDs, ordered steps and revision.",
        props({"id": STR, "slide": STR}, ["id"]),
    ),
    "create": ("用可页创建幻灯片。按返回的真实画布和创作指引设计，自动判断每个组件由谁控制，普通信息保持可编辑。Optional width and height are canvas units.", props({"title": STR, "width":{"type":"number","minimum":20,"maximum":10000}, "height":{"type":"number","minimum":20,"maximum":10000}}, ["title"])),
    "import": (
        "Import a local PPT/PPTX (native conversion by default, optional WPS compatibility), Keye HTMLPPT/HTML deck, or self-contained HTML webpage. A standalone webpage is retained as one responsive slide with a webPage asset, not split into objects. Import does not execute its scripts.",
        props({"path": STR}, ["path"]),
    ),
    "feedback": (
        "Get persisted user comments with page, selection, region and playback step. Poll for new pending items.",
        props({"id": STR}, ["id"]),
    ),
    "edit": (
        "Apply atomic commands. Read inspect beforehand. Supply command={op:'edit',actor,base,request,edits:[{path:['slides',slideId,'elements',objectId,'x'],value:42}]}. Use a fresh request ID per distinct command, reuse for retry. To resolve feedback include feedbackId and reply in the same edit. Animation arrays have target, effect (see studio_catalog or legacy effects), trigger (click/with/after), duration and delay in seconds. To undo/redo use op undo/redo and current base. " + ANIMATION_GUIDANCE + " " + OMML_RULE,
        props({"id": STR, "command": {"type": "object"}}, ["id", "command"]),
    ),
    "export": (
        "Export a self-contained presentation under its title to an existing directory. format defaults to html for browsers; choose htmlppt for the Keye file association. Existing files with different content are protected.",
        props({"id": STR, "directory": STR, "format": {"type":"string","enum":["html","htmlppt"]}}, ["id", "directory"]),
    ),
    "package": (
        "Export a ZIP for the knowledge base with named HTML and per-slide reference images.",
        props({"id": STR, "directory": STR}, ["id", "directory"]),
    ),
    "snapshot": (
        "Render a page in editing view, at a playback step, or return its original reference when present. Returns a PNG.",
        props(
            {
                "id": STR,
                "slide": STR,
                "step": {"type": "integer", "minimum": 0},
                "reference": {"type": "boolean"},
                "revision": {"type":"integer", "minimum":0},
            },
            ["id", "slide"],
        ),
    ),
}


def _wire_arguments(name, args):
    """Restore JSON primitives only in known typed slots of nested MCP edits.

    Some clients quote numbers/booleans inside generic object schemas.
    Never reinterpret text, ids, parameters, HTML, feedback, or unknown keys.
    The document validator and optimistic revision checks still run.
    """
    def scalar(value, kind="number"):
        if not isinstance(value,str) or len(value)>48:
            return value
        try:
            parsed=json.loads(value)
        except ValueError:
            return value
        if kind=="bool":
            return parsed if type(parsed) is bool else value
        if type(parsed) is int or (type(parsed) is float and math.isfinite(parsed)):
            return parsed
        return value

    def convert(path, value):
        if path in (["width"],["height"]):
            return scalar(value)
        if not path or path[0]!="slides":
            return value
        if len(path)==3 and path[2] in ("transitionDuration","pptAdvanceMs"):
            return scalar(value)
        if len(path)==5 and path[2]=="elements":
            if path[4] in ("x","y","w","h","rotation","size"):
                return scalar(value)
            if path[4] in ("bold","rememberState"):
                return scalar(value,"bool")
        if len(path)==3 and path[2]=="steps" and isinstance(value,list):
            return [{k:scalar(v) if k in ("duration","delay") else v for k,v in item.items()}
                    if isinstance(item,dict) else item for item in value]
        if (len(path)<=2 or (len(path)<=4 and path[2]=="elements")) and isinstance(value,dict):
            return {k:convert(path+[k],v) for k,v in value.items()}
        return value

    if name not in ("edit","session_reply"):
        return args
    data=args.get("command") if name=="edit" else args
    if not isinstance(data,dict):
        return args
    data=data.copy()
    if data.get("op") == "task" and "total" in data:
        data["total"] = scalar(data["total"])
    if "base" in data:
        data["base"]=scalar(data["base"])
    if isinstance(data.get("edits"),list):
        data["edits"]=[{**item,"value":convert(item["path"],item["value"])}
                       if isinstance(item,dict) and "value" in item and isinstance(item.get("path"),list)
                       else item for item in data["edits"]]
    return {**args,"command":data} if name=="edit" else data


def invoke_tool(store, name, args, stop=None):
    from studio import agent_call
    from snapshot import snapshot
    args = _wire_arguments(name, args)

    if name == "snapshot":
        data = snapshot(store, **args)
        content = [dict(type="image", mimeType="image/png", data=base64.b64encode(data).decode())]
    else:
        if name == "session_receive":
            value = session_link.receive(store, **args, stop=stop)
        elif name in ("session_pair", "session_ack", "session_reply"):
            handler = {"session_pair": session_link.pair, "session_ack": session_link.ack,
                       "session_reply": session_link.reply}[name]
            value = handler(store, **args)
        else:
            if name not in TOOLS:
                raise ValueError("Unknown tool")
            value = agent_call(store, name, args)
        content = [{"type":"text", "text":json.dumps(value, ensure_ascii=False)}]
    return {"content":content}


def transport_tools():
    # Keep the standard 14-tool schema for all other servers and clients.
    for name,(desc,schema) in TOOLS.items():
        if name=="session_receive" and chat_delivery.MAX_WAIT>chat_delivery.STANDARD:
            desc=desc.replace("最多 45 秒",f"本连接最多 {chat_delivery.MAX_WAIT} 秒")
            props=dict(schema["properties"])
            props["timeout"]=dict(props["timeout"],maximum=chat_delivery.MAX_WAIT)
            schema=dict(schema,properties=props)
        yield {"name":"studio_"+name,"description":desc,"inputSchema":schema}


# Optional readiness notification for an installed, managed desktop client.
on_tools_list = None

def serve(store):
    global on_tools_list

    output_lock = threading.Lock()
    waits_lock = threading.Lock()
    waits = {}

    def respond(message):
        with output_lock:
            print(json.dumps(message, ensure_ascii=True), flush=True)

    def run_tool(ident, name, args, stop=None):
        try:
            result = invoke_tool(store, name, args, stop)
        except Exception as exc:
            result = {"isError":True,"content":[{"type":"text","text":str(exc)}]}
        try:
            respond({"jsonrpc":"2.0","id":ident,"result":result})
        finally:
            if stop is not None:
                with waits_lock:
                    waits.pop(ident, None)

    try:
        for line in sys.stdin:
            ident = None
            try:
                msg = json.loads(line)
                ident = msg.get("id")
                method = msg.get("method")
                if method == "notifications/cancelled":
                    with waits_lock:
                        waiting = waits.get(msg.get("params",{}).get("requestId"))
                        if waiting:
                            waiting[0].set()
                    continue
                if ident is None:
                    continue
                if method == "initialize":
                    requested = msg.get("params",{}).get("protocolVersion")
                    versions = ("2024-11-05","2025-03-26","2025-06-18","2025-11-25")
                    result = {"protocolVersion":requested if requested in versions else versions[-1],
                              "capabilities":{"tools":{}},"serverInfo":{"name":"classpage-studio","title":"可页","version":"1.26.36",
                                                "description":"项目作者（GitHub 账号）：BooksBoss17",
                                                "websiteUrl":"https://github.com/BooksBoss17/Keye"},
                              "instructions":"For a new HTMLPPT, begin with studio_create or studio_catalog(section='authoring'); plan on the returned canvas before choosing effects. For local edits inspect the requested slide. For live multi-step work use studio_edit(id,command) with op='task': action='begin' with unique request gives taskId (for paired work use the received feedbackId as taskId and include credential instead). Send action='progress' with taskId, slide and optional object/total, then action='step' with taskId, base, fresh request and edits per atomic step. Use returned revision as next base. Check action='status', stop on cancellation. End with action='finish' or 'fail' (paired work ends with studio_session_reply without repeating steps). For a paired request include the full user-facing reply in studio_session_reply and show that complete answer in this same chat, not just a receipt. Follow the returned next field; never show credentials."}
                elif method == "ping":
                    result = {}
                elif method == "tools/list":
                    result = {"tools":list(transport_tools())}
                    if on_tools_list:
                        try:
                            on_tools_list()
                        except OSError:
                            pass
                        on_tools_list = None
                elif method == "tools/call":
                    name = msg["params"]["name"].removeprefix("studio_")
                    args = msg["params"].get("arguments",{})
                    if name == "session_receive" and args.get("timeout",20) != 0:
                        with waits_lock:
                            if len(waits)>=16 or ident in waits:
                                raise ValueError("此传输已有等待请求，请稍后再试")
                            cancel = threading.Event()
                            thread = threading.Thread(target=run_tool,args=(ident,name,args,cancel),daemon=True)
                            waits[ident] = (cancel,thread)
                            thread.start()
                    else:
                        run_tool(ident,name,args)
                    continue
                else:
                    raise ValueError("Unknown method")
                respond({"jsonrpc":"2.0","id":ident,"result":result})
            except Exception as exc:
                respond({"jsonrpc":"2.0","id":ident,"error":{"code":-32600,"message":str(exc)}})
    finally:
        with waits_lock:
            pending=list(waits.values())
            for cancel,_ in pending:
                cancel.set()
        for _,thread in pending:
            thread.join(timeout=2)
