"""Manage the per-user education MCP registration. Called under Connect.ps1's exclusive lock."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE/"scripts"))
from host_entries import NAME, current, edit
from verify_release import verify
from setup_models import prepare_recommended
import yaml


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def signature(value):
    return digest(json.dumps(value,sort_keys=True,ensure_ascii=False).encode())


def atomic(path, data, original):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        stage=Path(temp.name)
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
    try:
        if (path.read_bytes() if path.exists() else None) != original:
            raise ValueError("设置在安装过程中发生变化，请重新运行。")
        if original is None:
            # On Windows rename will not replace a newly created destination.
            os.rename(stage,path)
        elif os.name=="nt":
            import ctypes
            replace=ctypes.WinDLL("kernel32",use_last_error=True).ReplaceFileW
            replace.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_void_p]
            if not replace(str(path),str(stage),None,0,None,None):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            os.replace(stage,path)
    finally:
        stage.unlink(missing_ok=True)


def persist(path, obj, before):
    data=(json.dumps(obj,ensure_ascii=False,indent=2)+"\n").encode()
    if data!=before:
        atomic(path,data,before)


def package(source, base):
    manifest=source/"RELEASE_MANIFEST.json"
    dest=base/"packages"/digest(manifest.read_bytes())[:20]
    verify(source)
    if dest.exists():
        if (dest/manifest.name).read_bytes()!=manifest.read_bytes():
            raise ValueError("已安装程序的发行清单发生变化，请检查安装目录。")
        verify(dest)
        return dest
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage=Path(tmp)/"package";stage.mkdir()
        for name in read(manifest)["files"]:
            src=(source/name).resolve(strict=True)
            if not src.is_relative_to(source) or Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError("发行清单包含无效路径。")
            f=stage/name;f.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(src,f)
        shutil.copyfile(manifest,stage/manifest.name)
        verify(stage)
        stage.rename(dest)
    return dest


def paths(client,home):
    if client=="WorkBuddy":
        return home/".workbuddy/mcp.json"
    return Path(os.environ.get("DSH_HOME") or home/".dsh")/"profiles/desktop/cordis.patch.yml"


def load_entry(path,client):
    raw=path.read_bytes() if path.exists() else None
    text=(raw or b"").decode("utf-8-sig").replace("\r\n","\n")
    try:
        return raw,text,current(client,text)
    except (yaml.YAMLError,json.JSONDecodeError):
        raise ValueError(f"{client} 配置格式无效，原文件已保留，请在宿主中检查。") from None


def set_entry(path,client,text,original,spec):
    result=edit(client,text,spec)
    if current(client,result)!=spec:
        raise ValueError("登记回读不一致，原文件已保留。")
    if original and b"\r\n" in original:
        result=result.replace("\n","\r\n")
    enc="utf-8-sig" if original and original.startswith(b"\xef\xbb\xbf") else "utf8"
    atomic(path,result.encode(enc),original)


def location(entry):
    """Read locations from conventional official entries, never run arbitrary host command lines."""
    if not isinstance(entry,dict) or not isinstance(entry.get("args"),list):
        return None
    if entry.get("transport",entry.get("type","stdio"))!="stdio" or not Path(str(entry.get("command",""))).is_file():
        return None
    args=entry["args"]
    if not all(isinstance(a,str) for a in args) or Path(str(entry.get("command",""))).name.lower() not in ("python.exe","pythonw.exe"):
        return None
    if args[:1]==["-I"]:args=args[1:]
    if args[:1]==["-B"]:args=args[1:]
    if args[:2]==["-X","utf8"]:args=args[2:]
    if not args:return None
    script=Path(args[0])
    if not script.is_absolute() or not script.is_file():return None
    flags=args[1:]
    if len(flags)%2 or any(flag not in {"--workspace","--mcp-root","--input-root"} for flag in flags[::2]):
        return None
    opts=dict(zip(flags[::2],flags[1::2]))
    if not opts.get("--workspace") or not Path(opts["--workspace"]).is_absolute():return None
    if script.parts[-3:]==("TOOLS","education_mcp","launch.py"):
        root=script.parents[2]
        if opts.get("--mcp-root") and Path(opts["--mcp-root"]).resolve()!=root.resolve():return None
    elif script.parts[-2:]==("scripts","connected_service.py"):
        root=Path(opts.get("--mcp-root",script.parents[1]))
        if not root.is_absolute():return None
    else:
        return None
    return root.resolve(), Path(opts["--workspace"]).resolve()


def desktop_home(home):
    if home.resolve()==Path.home().resolve() and os.name=="nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                return Path(os.path.expandvars(winreg.QueryValueEx(key,"Desktop")[0]))
        except OSError:
            pass
    return home/"Desktop"


def probe(spec, workspace):
    rpc=[("initialize",{"protocolVersion":"2025-11-25","clientInfo":{"name":"education-installer-probe","version":"1"},"capabilities":{}}),
         ("tools/list",{}),("tools/call",{"name":"knowledge_workspace","arguments":{"action":"inspect"}})]
    stream=b"".join((json.dumps({"jsonrpc":"2.0","id":i,"method":m,"params":v})+"\n").encode() for i,(m,v) in enumerate(rpc,1))
    cmd=[spec["command"],*spec["args"]]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as p:
        try:
            out,_=p.communicate(stream,timeout=45)
        except subprocess.TimeoutExpired:
            if os.name=="nt":
                subprocess.run(["taskkill","/PID",str(p.pid),"/T","/F"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            else:p.kill()
            p.communicate()
            raise ValueError("知识库启动超时，宿主登记尚未写入；请检查工作区位置后重试。") from None
    try:
        result={row["id"]:row["result"] for line in out.splitlines() if (row:=json.loads(line)).get("id") in (1,2,3)}
        tools={t["name"] for t in result[2]["tools"]}
        state=json.loads(result[3]["content"][0]["text"])
        matches=(p.returncode==0 and result[1]["serverInfo"]["name"]==NAME and not result[3].get("isError") and
                 "knowledge_workspace" in tools and Path(state["workspace"]).resolve()==workspace)
    except (KeyError,IndexError,TypeError,ValueError):
        matches=False
    if not matches:raise ValueError("知识库自检失败，宿主登记尚未写入。请检查安装和资料目录。")
    return {"mode":state.get("installation_mode","existing_full"),"tool_count":len(tools),"workspace":str(workspace)}


def run(client,action,base,home,workspace=None,existing_root=None,source=SOURCE,desktop=None):
    statefile=base/"onboarding.json";before=statefile.read_bytes() if statefile.exists() else None
    state=json.loads(before) if before else {"hosts":{}}
    path=paths(client,home);raw,text,entry=load_entry(path,client)
    receipt=state["hosts"].get(client,{})
    owned=receipt.get("signature") if receipt.get("path")==str(path) else None
    entry_signature=signature(entry) if entry is not None else None
    matches=bool(owned and entry_signature in (owned,receipt.get("previous_signature",owned)))
    result={"client":client,"config":str(path)}
    if action=="Status":
        found=location(entry)
        return {**result,"status":"not_registered" if entry is None else "registered","managed":matches,
                "workspace":str(found[1]) if found else None,
                "verification":"请在当前聊天调用 knowledge_workspace(action='inspect')。"}
    if action=="Disconnect":
        if receipt and not owned:
            raise ValueError("当前宿主配置位置与原登记位置不同；已保留原连接。")
        if entry is not None:
            if not matches:
                raise ValueError("这项登记由其他方式创建或已被修改，已保留。请在客户端手动处理。")
            set_entry(path,client,text,raw,None)
        if client in state["hosts"]:
            del state["hosts"][client];persist(statefile,state,before)
        return {**result,"status":"disconnected","message":"已解除此客户端登记。知识库资料保留。"}
    if action!="Connect":raise ValueError("未知操作")
    if receipt and not owned:
        raise ValueError("宿主的配置目录已变更，请先核对原登记位置。")
    if client=="DSH" and not (path.parent/"cordis.yml").is_file() and not path.exists():
        raise ValueError("请先打开一次 DeepSeek Harness 桌面版，进入聊天后再运行连接。")
    manual=location(entry)
    if entry is not None and (not manual or entry.get("disabled") or entry.get("enabled") is False):
        raise ValueError("宿主中已有不同或停用的同名服务。请在客户端核对或启用；原登记已保留。")
    if owned and entry is not None and not matches:
        raise ValueError("该登记已由用户修改，原设置保留。请先核对。")
    if manual:
        chosen=manual
    elif state.get("mcp_root"):
        chosen=Path(state["mcp_root"]),Path(state["workspace"])
    else:
        peer="DSH" if client=="WorkBuddy" else "WorkBuddy"
        try:other=location(load_entry(paths(peer,home),peer)[2])
        except (ValueError,OSError):other=None
        ds=desktop if desktop is not None else desktop_home(home)
        root=existing_root or (source if (source/".local/runtime-selection.json").is_file() else ds/"Education_Knowledge_Base_MCP")
        prior=ds/"Education_Knowledge_Base"
        directory=workspace or (prior if (prior/".education-mcp/workspace.json").is_file() else home/"Documents"/"教育知识库")
        if not workspace:
            directories=set()
            for name in ("mcp-client.json","client-connections.json"):
                metadata=root/".local"/name
                if metadata.is_file():
                    known=location(read(metadata).get("mcpServers",{}).get(NAME))
                    if known and known[0]==root.resolve():directories.add(known[1])
            if len(directories)>1:
                raise ValueError("找到多个既有资料目录，请使用 -Workspace 指定希望连接的目录。")
            if directories:directory=directories.pop()
        use_default = not workspace or workspace.resolve() == prior.resolve() or root == source
        chosen=other or ((root.resolve() if existing_root or (use_default and (root/".local/runtime-selection.json").exists()) else None),directory.resolve())
    root,directory=chosen
    if (workspace and workspace.resolve()!=directory) or (existing_root and root and existing_root.resolve()!=root):
        raise ValueError("指定位置与已登记的知识库不同。请核对路径后重试，现有连接已保留。")
    if existing_root and not (existing_root/".local/runtime-selection.json").is_file():
        raise ValueError("指定的已有安装缺少运行环境收据。")
    if state.get("workspace") and Path(state["workspace"]).resolve()!=directory:
        raise ValueError("两个客户端指向不同资料库。请先选择要保留的资料库。")
    program=package(source,base)
    root=root or program
    if root!=program and not (root/".local/runtime-selection.json").is_file():
        if not (root/"scripts/connected_service.py").is_file() or not (root/"RELEASE_MANIFEST.json").is_file():
            raise ValueError("原安装位置不可用。请恢复原目录后重试。")
        if root.parent!=base/"packages":
            raise ValueError("已有基础安装位于另一处，请先核对其来源和位置。")
        verify(root)
        if entry is None or matches:
            root=program
        else:
            program=root
    spec={"command":sys.executable,"args":["-I","-B","-X","utf8",str(program/"scripts/connected_service.py"),
                                          "--mcp-root",str(root),"--workspace",str(directory)]}
    # Existing manual registrations keep their command, options and credentials. Probe the
    # selected package/workspace independently; only the caller can confirm its actual chat.
    check=probe(spec,directory)
    registration={**({"transport":"stdio","enabled":True} if client=="DSH" else {"type":"stdio"}),**spec}
    upgrade=matches and registration!=entry
    if upgrade:
        # Prepare an in-memory replacement; write the host file only once. Keep
        # both signatures until the write succeeds so an interruption is recoverable.
        text=edit(client,text,None)
    if entry is None or upgrade:
        state["hosts"][client]={"path":str(path),"signature":signature(registration)}
        if upgrade:state["hosts"][client]["previous_signature"]=entry_signature
        new_entry=True
    else:
        new_entry=False
    state.update(mcp_root=str(root),workspace=str(directory),program=str(program))
    persist(statefile,state,before)
    if new_entry:
        set_entry(path,client,text,raw,registration)
    if state["hosts"].get(client,{}).get("previous_signature"):
        saved=statefile.read_bytes()
        del state["hosts"][client]["previous_signature"]
        persist(statefile,state,saved)
    return {**result,**check,"status":"awaiting_host","registered_now":new_entry,
            "program":str(program),"mcp_root":str(root),"message":"知识库自检通过。请在当前聊天调用 knowledge_workspace(action='inspect') 核对目录。"}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--client",choices=["WorkBuddy","DSH"],required=True)
    parser.add_argument("--action",choices=["Connect","Status","Disconnect"],default="Connect")
    parser.add_argument("--workspace",type=Path)
    parser.add_argument("--existing-root",type=Path)
    parser.add_argument("--human",action="store_true")
    parser.add_argument("--skip-models",action="store_true")
    args=parser.parse_args()
    try:
        status=run(args.client,args.action,Path(os.environ["LOCALAPPDATA"])/"EducationKnowledgeBase",
                   Path.home(),args.workspace,args.existing_root)
    except (ValueError,OSError,RuntimeError,yaml.YAMLError) as exc:
        message="配置格式无效，已保留原设置。" if isinstance(exc,(yaml.YAMLError,UnicodeError)) else str(exc)
        print(message if args.human else json.dumps({"status":"needs_attention","message":message},ensure_ascii=False),file=sys.stderr)
        return 1
    if args.action == "Connect" and status.get("status") == "awaiting_host":
        if args.skip_models:
            weights = {"status":"skipped", "message":"按要求跳过模型下载。"}
        elif status.get("mode") != "basic":
            weights = {"status":"existing_full", "message":"沿用已有完整环境和模型配置。"}
        else:
            weights = prepare_recommended(Path(os.environ["LOCALAPPDATA"]) / "EducationKnowledgeBase",
                                          human=args.human)
        status["bemarkdown"] = weights
        status["message"] += " " + weights["message"]
    if args.human:
        print(status.get("message","请在客户端中查看登记状态。"))
        if status.get("workspace"):print("资料位置："+status["workspace"])
        if status["status"]=="awaiting_host":
            print("打开 "+args.client+" 的聊天，发：请实际查看我的教育知识库，告诉我资料放在哪里。")
    else:
        print(json.dumps(status,ensure_ascii=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
