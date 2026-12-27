"""Local, versioned Chat Completions model profiles and an image-grounded capability test."""
import base64
import ctypes
import json
import os
import secrets
import struct
import time
import random
import zlib
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from deck import Conflict, check, uid
import reasoning

SCHEMA = """
CREATE TABLE IF NOT EXISTS model_profiles(
 id TEXT PRIMARY KEY, revision TEXT NOT NULL, name TEXT NOT NULL, endpoint TEXT NOT NULL,
 model TEXT NOT NULL, secret BLOB NOT NULL, options TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0);
"""

def protect(data, *, decode=False):
    if not data:
        return b""
    check(os.name == "nt", "此系统暂不支持保存 API 密钥")
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buf))
    dest = Blob()
    crypt = ctypes.windll.crypt32
    func = crypt.CryptUnprotectData if decode else crypt.CryptProtectData
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise ValueError("Windows 无法读取或保存此用户的 API 密钥")
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))

def endpoint_url(value):
    check(isinstance(value, str) and len(value) <= 2048, "请填写 API 地址")
    value = value.strip().rstrip("/")
    url = urlsplit(value)
    check(url.hostname and (url.scheme == "https" or
          (url.scheme == "http" and url.hostname in {"localhost","127.0.0.1","::1"}))
          and not url.username and not url.password and not url.fragment and not url.query,
          "请输入 HTTPS 或本机 HTTP 的 API 基础地址")
    return value.removesuffix("/chat/completions")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

class ServiceError(ValueError):
    """Only a fixed, safe description may leave the transport."""

class ContextExceeded(ServiceError):
    """An input window overflow, distinct from a truncated completion."""


def over_window(error,raw=None):
    if error.code not in (400,413,422):return False
    try:
        body=json.loads(error.read(65536) if raw is None else raw)
        info=body.get("error",body)
        code=str(info.get("code","")).lower()
        text=str(info.get("message","")).lower()
        return code in {"context_length_exceeded","context_window_exceeded","prompt_too_long","input_too_long"} or any(
            token in text for token in ("maximum context length","context window exceeded","prompt is too long","输入长度超过模型"))
    except (OSError,AttributeError,TypeError,ValueError):return False


def retry_count(config):
    # An existing boolean profile meant exactly one attempt after a failure.
    return config.get("retries",1 if config.get("retry",True) else 0)

def http_error(code):
    hint={400:"接口不接受本次参数，请检查模型、输出上限和附件。",
          401:"请检查 API 密钥。",402:"请检查服务商余额或额度。",
          403:"请检查密钥权限和模型访问权限。",404:"请核对 API 地址和模型 ID。",
          413:"请求过大，请减少附件或分批发送。",422:"请核对模型支持的参数。",
          429:"请求过于频繁或达到额度限制，请稍后再试。"}.get(code,
          "服务暂时不可用，请稍后重试。" if 500<=code<600 else "请检查接口配置。")
    return ServiceError(f"模型接口返回 HTTP {code}。"+hint)

def _stream_response(response, config, until):
    """Reassemble one Chat Completions choice. Only provider display text leaves this function early."""
    fields = {}
    calls = {}
    usage = None
    finish = None
    size = 0
    secret = config.get("key") or ""
    generated = 0
    next_count = 1
    carry = ""
    check_active = config.get("_check")
    next_check = time.monotonic() + .18

    def publish(fragment, final=False):
        # A server echo can span any number of SSE frames.
        nonlocal carry
        text = carry + fragment
        carry = ""
        if secret:
            if secret in text:
                raise ServiceError("模型接口返回了无效内容。")
            if not final:
                i = text.find(secret[0], max(0, len(text)-len(secret)+1))
                while i != -1:
                    if secret.startswith(text[i:]):
                        text, carry = text[:i], text[i:]
                        break
                    i = text.find(secret[0], i+1)
        if text:
            try:
                config["_display"](text)
            except Exception:
                pass

    def part(target, key, value):
        nonlocal size
        if not isinstance(value,str):
            raise ServiceError("模型流式响应格式无效。")
        size += len(value.encode("utf8"))
        if size > 8*1024*1024:
            raise ServiceError("模型响应过大")
        target.setdefault(key,[]).append(value)

    def frames():
        nonlocal next_check
        data = []
        budget = 0
        while True:
            try:
                line = response.readline(8*1024*1024+1)
            except Exception as exc:
                raise ServiceError("接收模型流式响应时连接中断，草稿未提交。") from exc
            now = time.monotonic()
            if now > until:
                raise ServiceError("模型请求超时，草稿未提交。")
            if check_active and now >= next_check:
                next_check = now + .18
                check_active()
            budget += len(line)
            if budget > 8*1024*1024:
                raise ServiceError("模型响应过大")
            if not line or not line.strip():
                if data:
                    yield b"\n".join(data)
                    data = []
                budget = 0
                if not line:
                    break
            elif line.startswith(b"data:"):
                data.append(line[5:].strip())

    for frame in frames():
        if frame == b"[DONE]":
            break
        try:
            obj = json.loads(frame)
            if obj.get("error"):
                raise ServiceError("模型生成中断，草稿未提交。")
            if obj.get("usage"):
                usage = obj["usage"]
            for item in obj.get("choices") or []:
                if item.get("index",0) != 0:
                    continue
                if item.get("finish_reason"):
                    finish = item["finish_reason"]
                delta = item.get("delta") or {}
                for key in ("content","reasoning_content"):
                    value = delta.get(key)
                    if value is not None:
                        part(fields,key,value)
                        if key == "reasoning_content":
                            publish(value)
                        else:
                            generated += len(value)
                for raw in delta.get("tool_calls") or []:
                    index = raw["index"]
                    if type(index) is not int or not 0 <= index < 8:
                        raise ServiceError("单次请求的工具操作过多。")
                    call = calls.setdefault(index,{"type":"function","function":{}})
                    if raw.get("id"):
                        call["id"] = raw["id"]
                    if raw.get("extra_content"):
                        call["extra_content"] = raw["extra_content"]
                    for key in ("name","arguments"):
                        value = (raw.get("function") or {}).get(key)
                        if value is not None:
                            part(call["function"],key,value)
                            if key == "arguments":
                                generated += len(value)
                if generated >= next_count and config.get("_count"):
                    next_count = generated + 256
                    try:config["_count"](generated, bool(calls))
                    except Exception:pass
        except ServiceError:
            raise
        except (LookupError,ValueError,TypeError,AttributeError) as exc:
            raise ServiceError("模型流式响应不完整，草稿未提交。") from exc
    if not finish:
        raise ServiceError("模型流式响应中断，草稿未提交。")
    publish("",True)
    message = {k:"".join(v) for k,v in fields.items()}
    message["role"] = "assistant"
    if calls:
        message["tool_calls"] = []
        for i,call in sorted(calls.items()):
            call["function"] = {k:"".join(v) for k,v in call["function"].items()}
            message["tool_calls"].append(call)
    result = dict(choices=[dict(message=message,finish_reason=finish)])
    if usage:
        result["usage"] = usage
    return result


def request(config, route, payload=None, timeout=90):
    headers = {"Accept":"application/json"}
    if config["key"]:
        headers["Authorization"] = "Bearer " + config["key"]
    if route=="/models" and reasoning.vendor(config["endpoint"])=="anthropic":
        headers["anthropic-version"]="2026-10-21"
    stream = bool(config.get("_display") and route == "/chat/completions" and payload)
    # Preserve the JSON wire format for providers needing opaque, non-delta replay fields.
    if stream and (config.get("_json_only") or reasoning.vendor(config["endpoint"]) in ("gemini","anthropic")):
        stream = False
    if stream:
        headers["Accept"] = "text/event-stream, application/json"
        payload = dict(payload, stream=True, stream_options={"include_usage":True})
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = Request(config["endpoint"] + route, headers=headers,
                  data=json.dumps(payload).encode() if payload is not None else None)
    attempts = 1 + retry_count(config)
    until=time.monotonic()+timeout
    for attempt in range(attempts):
        if config.get("_check"):
            config["_check"]()
        try:
            left=until-time.monotonic()
            if left<=0:raise ServiceError("模型请求超时，请拆分任务后重试。")
            with build_opener(NoRedirect()).open(req, timeout=left) as response:
                if stream and "text/event-stream" in response.headers.get("Content-Type","").lower():
                    return _stream_response(response,config,until)
                result = response.read(8*1024*1024 + 1)
            check(len(result) <= 8*1024*1024, "模型响应过大")
            try:
                obj = json.loads(result)
                if config.get("_display"):
                    try:
                        text = obj["choices"][0]["message"].get("reasoning_content")
                        if isinstance(text,str) and (not config["key"] or config["key"] not in text):
                            config["_display"](text)
                    except Exception:
                        pass
                return obj
            except (ValueError, UnicodeError):
                raise ValueError("接口没有返回有效的 JSON") from None
        except HTTPError as error:
            wait=(error.headers or {}).get("Retry-After","")
            # Retry the original non-streaming protocol only on explicit pre-generation rejection.
            body=None
            if stream and error.code in (400,422):
                body = error.read(65536)
                if b"stream" in body.lower() and any(word in body.lower() for word in
                        (b"unsupported",b"unknown",b"not support",b"not allowed",b"not permitted",b"unrecognized")):
                    error.close()
                    original = {k:v for k,v in payload.items() if k not in ("stream","stream_options")}
                    return request({**config,"_json_only":True},route,original,until-time.monotonic())
            overflow=over_window(error,body)
            error.close()
            if overflow:raise ContextExceeded("输入超出模型上下文窗口，请缩小本次范围或减少附件。") from None
            if attempt+1==attempts or error.code not in (429,500,502,503,504):
                failure=http_error(error.code)
                failure.status=error.code
                failure.wait=int(wait) if wait.isdigit() and len(wait)<9 else 0
                raise failure from None
            delay=min(10,0.5*2**attempt*random.uniform(0.9,1.1))
            if wait.isdigit():delay=max(delay,float(wait))
            if delay>10 or time.monotonic()+delay>=until:raise http_error(error.code) from None
            time.sleep(delay)
        except (URLError, OSError) as error:
            if isinstance(getattr(error,"reason",error),TimeoutError):
                raise ServiceError("模型请求超时，请拆分任务或调低思考强度。") from None
            raise ServiceError("模型接口连接失败，请检查服务和网络。") from None

def chat(config, messages, timeout):
    payload = {"model":config["model"], "messages":messages}
    output=reasoning.output_limit(config)
    if output:payload["max_tokens"]=output
    reasoning.apply(payload,config)
    if config.get("_view"):
        config = dict(config, _display=config["_view"].thought, _count=config["_view"].count)
    response = request(config, "/chat/completions", payload, timeout)
    reasoning.record_context(config,response)
    try:
        choice=response["choices"][0]
        if choice.get("finish_reason")=="length":
            raise ServiceError("模型输出被截断。请减少本次内容、调整最大输出或改用内置 Agent 分步处理。")
        if choice.get("finish_reason")=="content_filter":
            raise ServiceError("模型服务未返回内容，请检查请求后再试。")
        answer = choice["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("接口未返回 Chat Completions 消息") from None
    check(isinstance(answer,str) and answer.strip(), "模型没有返回文本内容")
    return answer.strip()

def image_part(mime, data):
    encoded = base64.b64encode(data).decode("ascii")
    return {"type":"image_url","image_url":{"url":f"data:{mime};base64,{encoded}"}}

def vision_test(config):
    palette = {"R":(230,20,20),"G":(10,165,55),"B":(25,65,225),
               "Y":(250,215,5),"K":(15,15,15),"P":(160,40,200)}
    # Five ordered swatches, with no answer in the prompt, URL or PNG metadata.
    answer = "".join(secrets.SystemRandom().sample(list(palette), 5))
    width, height = 300, 80
    line = b"".join(bytes(palette[c])*60 for c in answer)
    def chunk(kind, data):
        return struct.pack(">I",len(data)) + kind + data + struct.pack(">I",zlib.crc32(kind+data))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0))
           + chunk(b"IDAT",zlib.compress((b"\0"+line)*height)) + chunk(b"IEND",b""))
    prompt = "Read the five vertical color strips from left to right. Red=R, green=G, blue=B, yellow=Y, black=K, purple=P. Reply with exactly five uppercase letters."
    reply = chat(config,[{"role":"user","content":[{"type":"text","text":prompt},image_part("image/png",png)]}],90)
    check("".join(reply.upper().split()).strip("`.\"'") == answer, "识图测试未通过，模型没有正确读出测试图的色序")

def saved_options(row):
    options=json.loads(row["options"])
    for key in ("readOnly","bemarkdown","vision"):
        options.pop(key,None)
    options.setdefault("retries",retry_count(options))
    return options

def verified(row):
    # A previously text-only profile has never passed a vision check.
    return bool(row and row["verified"] and json.loads(row["options"]).get("vision",True) is True)

def listing(store):
    with store.db() as db:
        rows=db.execute("SELECT id,revision,name,endpoint,model,options,length(secret)>0 AS hasKey,verified FROM model_profiles ORDER BY name COLLATE NOCASE,model,id")
        return [reasoning.normalize(dict(id=r["id"], revision=r["revision"], name=r["name"], endpoint=r["endpoint"], model=r["model"],
                     hasKey=bool(r["hasKey"]), verified=verified(r), **saved_options(r))) for r in rows]

def row_for(db, data):
    row=db.execute("SELECT * FROM model_profiles WHERE id=?", (data.get("id"),)).fetchone()
    if not row or row["revision"] != data.get("revision"):
        raise Conflict("配置已变更，请刷新后重试")
    return row

def secret_for(row, endpoint, key):
    if key is None and row:
        check(not row["secret"] or row["endpoint"]==endpoint, "更换 API 地址后请重新填写密钥，或选择清除密钥")
        return row["secret"]
    key = "" if key is None else key
    check(isinstance(key,str) and len(key)<=8192 and all(32<=ord(c)<127 for c in key), "无效的 API 密钥")
    return protect(key.strip().encode())

def config_for(row):
    return reasoning.normalize(dict(endpoint=row["endpoint"],model=row["model"],key=protect(row["secret"],decode=True).decode(),
                **saved_options(row)))

def verified_config(store, identity):
    with store.db() as db:
        row=row_for(db,identity)
        check(verified(row), "请先在「配置 API」中重新测试连接，确认模型支持识图。")
        return config_for(row)

def is_verified(store, identity):
    with store.db() as db:
        return verified(db.execute("SELECT verified,options FROM model_profiles WHERE id=? AND revision=?",
                                   (identity["id"],identity["revision"])).fetchone())

def model_catalog(config,timeout=20):
    result=request(config,"/models",timeout=timeout)
    check(isinstance(result,dict) and isinstance(result.get("data"),list),
          "接口不支持模型目录，请直接填写模型 ID")
    catalog={}
    claude=reasoning.vendor(config["endpoint"])=="anthropic"
    for row in result["data"]:
        if not isinstance(row,dict) or not isinstance(row.get("id"),str):continue
        if claude:
            # Claude's Models API defines max_tokens as an explicit output limit.
            row={**row,"max_output_tokens":row.get("max_tokens") or row.get("max_output_tokens"),
                 "context_window":row.get("max_input_tokens") or row.get("context_window")}
        catalog[row["id"]]=row
    return catalog

def catalog_settings(data,row,endpoint,model):
    old={}
    if row and row["endpoint"]==endpoint and row["model"]==model:
        old=json.loads(row["options"])
    settings={}
    for field in ("catalogWindow","catalogOutput"):
        value=reasoning.token_count(data.get(field,old.get(field)))
        if value:settings[field]=value
    return settings

def refresh_limits(config):
    # One optional metadata request during verification, never during regular chats.
    try:
        item=model_catalog(dict(config,retries=0),timeout=4).get(config["model"])
    except (ValueError,OSError):
        return
    if item:
        for key,getter in (("catalogOutput",reasoning.catalog_output),("catalogWindow",reasoning.context_window)):
            value=getter(item)
            if value:config[key]=value

def change(store, data):
    op=data.get("action")
    if op=="providers":
        return reasoning.provider_presets()
    if op=="efforts":
        return reasoning.options(data.get("endpoint",""),data.get("model",""),data.get("engine","direct"),metadata=data)
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=row_for(db,data) if data.get("id") else None
        if op in ("save","save_test","discover"):
            endpoint=endpoint_url(data.get("endpoint"))
            secret=secret_for(row,endpoint,data.get("key"))
            if op in ("save","save_test"):
                name, model = data.get("name"), data.get("model")
                check(all(isinstance(v,str) and 0<len(v.strip())<=256 for v in (name,model)), "请填写显示名称和模型 ID")
                effort=data.get("effort",""); output=data.get("output"); retry=data.get("retry",True)
                check(type(retry) is bool
                      and (output is None or type(output) is int and 1<=output<=2000000), "模型调用参数无效")
                profile=row["id"] if row else uid()
                engine=data.get("engine","direct")
                check(engine in ("native","direct"),"无效的 Agent 模式")
                retries=data.get("retries",retry_count(data))
                check(type(retries) is int and 0<=retries<=reasoning.MAX_RETRIES,"重试次数应为 0 到 5。")
                recover=data.get("recover",True)
                check(type(recover) is bool,"无效的截断恢复选项。")
                catalog=catalog_settings(data,row,endpoint,model.strip())
                _,maximum=reasoning.model_limits(dict(catalog,endpoint=endpoint,model=model.strip(),
                                                      customProvider="effortLevels" in data))
                if maximum and output is not None:
                    check(output<=maximum,f"该模型最大输出为 {maximum:,} tokens。")
                settings=dict(effort=effort,output=output,retry=retries>0,retries=retries,recover=recover,effortSchema=1)
                settings.update(catalog)
                if reasoning.profile_vendor(endpoint,"effortLevels" in data)=="custom":
                    old=json.loads(row["options"]) if row and row["endpoint"]==endpoint else {}
                    fallback=old.get("effortLevels",list(reasoning.PRESETS))
                    if "effortLevels" not in data and effort=="none" and effort not in fallback:
                        fallback=[*fallback,"none"]
                    settings["effortLevels"]=reasoning.custom_levels(data.get("effortLevels",fallback))
                reasoning.validate(dict(settings,endpoint=endpoint,model=model.strip(),engine=engine),effort)
                if engine=="native":
                    settings["engine"]="native"
                options=json.dumps(settings)
                candidate=(profile,uid(),name.strip(),endpoint,model.strip(),secret,options)
                if op=="save":
                    db.execute("INSERT OR REPLACE INTO model_profiles VALUES(?,?,?,?,?,?,?,0)",candidate)
                    return {"id":profile}
                config=dict(endpoint=endpoint,model=model.strip(),key=protect(secret,decode=True).decode(),**settings)
        elif op=="delete" and row:
            db.execute("DELETE FROM model_profiles WHERE id=?", (row["id"],))
            return {}
        elif op=="test" and row:
            config=config_for(row)
            # A fresh test invalidates the old certificate immediately, including concurrent tests.
            revision=uid()
            db.execute("UPDATE model_profiles SET revision=?,verified=0 WHERE id=?", (revision,row["id"]))
        else:
            raise ValueError("未知的模型配置操作")
    if op=="discover":
        catalog=model_catalog(dict(endpoint=endpoint,key=protect(secret,decode=True).decode()))
        return {"models":sorted(catalog),
                "windows":{k:v for k,r in catalog.items() if (v:=reasoning.context_window(r))},
                "outputs":{k:v for k,r in catalog.items() if (v:=reasoning.catalog_output(r))}}
    # Do not hold a write lock over a network call. A failing draft must
    # never replace a working configuration or its saved credential.
    if not config.get("output") and (op=="test" or "catalogOutput" not in data):
        refresh_limits(config)
    if config.get("engine")=="native":
        from native_gateway import verify_model,NativeError
        import native_agent
        try:
            native_agent.runtime()
            verify_model(config)
        except NativeError as error:
            raise ValueError(str(error)) from None
    vision_test(config)
    limits={k:config[k] for k in ("catalogWindow","catalogOutput") if k in config}
    with store.db() as db:
        if op=="save_test":
            db.execute("BEGIN IMMEDIATE")
            if data.get("id"):row_for(db,data)
            candidate=(*candidate[:-1],json.dumps({**settings,**limits}))
            db.execute("INSERT OR REPLACE INTO model_profiles VALUES(?,?,?,?,?,?,?,1)",candidate)
            return {"id":profile,"verified":True}
        if not db.execute("UPDATE model_profiles SET verified=1,options=json_patch(json_remove(options,'$.vision','$.bemarkdown','$.readOnly'),?) WHERE id=? AND revision=?", (json.dumps(limits),row["id"],revision)).rowcount:
            raise Conflict("测试期间配置已变更，请重新测试")
    return {"verified":True}
