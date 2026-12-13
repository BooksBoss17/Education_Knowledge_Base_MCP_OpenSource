"""Local, versioned Chat Completions model profiles and an image-grounded capability test."""
import base64
import ctypes
import json
import os
import secrets
import struct
import time
import zlib
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from deck import Conflict, check, uid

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

def request(config, route, payload=None, timeout=90):
    headers = {"Accept":"application/json"}
    if config["key"]:
        headers["Authorization"] = "Bearer " + config["key"]
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = Request(config["endpoint"] + route, headers=headers,
                  data=json.dumps(payload).encode() if payload is not None else None)
    attempts = 2 if config.get("retry", True) else 1
    for attempt in range(attempts):
        if config.get("_check"):
            config["_check"]()
        try:
            with build_opener(NoRedirect()).open(req, timeout=timeout) as response:
                result = response.read(8*1024*1024 + 1)
            check(len(result) <= 8*1024*1024, "模型响应过大")
            try:
                return json.loads(result)
            except (ValueError, UnicodeError):
                raise ValueError("接口没有返回有效的 JSON") from None
        except HTTPError as error:
            error.close()
            if attempt + 1 == attempts or error.code not in (429,502,503,504):
                raise ValueError(f"模型接口返回 HTTP {error.code}，请核对地址、密钥和模型设置") from None
            time.sleep(0.5)
        except (URLError, OSError):
            raise ValueError("模型接口连接失败或超时，请检查服务和地址") from None

def chat(config, messages, timeout):
    payload = {"model":config["model"], "messages":messages}
    if config.get("effort"):
        payload["reasoning_effort"] = config["effort"]
    if config.get("output"):
        payload["max_tokens"] = config["output"]
    response = request(config, "/chat/completions", payload, timeout)
    try:
        answer = response["choices"][0]["message"]["content"]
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

def listing(store):
    with store.db() as db:
        rows=db.execute("SELECT id,revision,name,endpoint,model,options,length(secret)>0 AS hasKey,verified FROM model_profiles ORDER BY name COLLATE NOCASE,model,id")
        return [dict(id=r["id"], revision=r["revision"], name=r["name"], endpoint=r["endpoint"], model=r["model"],
                     hasKey=bool(r["hasKey"]), verified=bool(r["verified"]), **json.loads(r["options"])) for r in rows]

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
    return dict(endpoint=row["endpoint"],model=row["model"],key=protect(row["secret"],decode=True).decode(),
                **json.loads(row["options"]))

def verified_config(store, identity):
    with store.db() as db:
        row=row_for(db,identity)
        check(row["verified"], "请先在主页设置中通过该模型的识图测试")
        return config_for(row)

def is_verified(store, identity):
    with store.db() as db:
        return bool(db.execute("SELECT 1 FROM model_profiles WHERE id=? AND revision=? AND verified=1",
                               (identity["id"],identity["revision"])).fetchone())

def change(store, data):
    op=data.get("action")
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=row_for(db,data) if data.get("id") else None
        if op in ("save","discover"):
            endpoint=endpoint_url(data.get("endpoint"))
            secret=secret_for(row,endpoint,data.get("key"))
            if op=="save":
                name, model = data.get("name"), data.get("model")
                check(all(isinstance(v,str) and 0<len(v.strip())<=256 for v in (name,model)), "请填写显示名称和模型 ID")
                effort=data.get("effort",""); output=data.get("output"); retry=data.get("retry",True)
                check(effort in ("","none","minimal","low","medium","high","xhigh","max") and type(retry) is bool
                      and (output is None or type(output) is int and 1<=output<=2000000), "模型调用参数无效")
                profile=row["id"] if row else uid()
                options=json.dumps(dict(effort=effort,output=output,retry=retry))
                db.execute("INSERT OR REPLACE INTO model_profiles VALUES(?,?,?,?,?,?,?,0)",
                           (profile,uid(),name.strip(),endpoint,model.strip(),secret,options))
                return {"id":profile}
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
        response=request(dict(endpoint=endpoint,key=protect(secret,decode=True).decode()),"/models",timeout=20)
        check(isinstance(response,dict) and isinstance(response.get("data"),list), "接口不支持模型目录，请直接填写模型 ID")
        return {"models":sorted({r["id"] for r in response["data"] if isinstance(r,dict) and isinstance(r.get("id"),str)})}
    vision_test(config)
    with store.db() as db:
        if not db.execute("UPDATE model_profiles SET verified=1 WHERE id=? AND revision=?", (row["id"],revision)).rowcount:
            raise Conflict("测试期间配置已变更，请重新测试")
    return {"verified":True}
