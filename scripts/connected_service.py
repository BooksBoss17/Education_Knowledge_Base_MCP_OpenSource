"""Stable stdio entry for an installation made by Connect.ps1."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "TOOLS"))
sys.path.insert(0, str(ROOT / "TOOLS/education_mcp"))
from slide_studio.plugin import mcp_tool as studio
from stdio_transport import serve_stdio
from workspace_manager import WorkspaceManager

BASIC_NAMES = {"studio_library", "studio_create", "studio_inspect", "studio_catalog", "studio_edit", "studio_export"}
WORKSPACE = {"name": "knowledge_workspace", "description": "Use inspect for setup, summary for live counts by child folder and extension, inventory for a sorted file page. Use prefix to drill down. Both scans exclude root tmp and separate internal metadata.",
             "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
                 "action": {"enum": ["inspect","summary","inventory"]}, "prefix": {"type":"string"},
                 "offset":{"type":"integer","minimum":0}, "limit":{"type":"integer","minimum":1,"maximum":200}}}}
TOOLS = [WORKSPACE, *(tool for tool in studio.SCHEMAS if tool["name"] in BASIC_NAMES)]
INSTRUCTIONS = ("基础安装已就绪。先在本聊天实际调用 knowledge_workspace(action='inspect')，再向用户报告返回的目录。"
                "可查看资料或通过 studio_create、studio_edit、studio_export 制作 HTML/HTMLPPT。"
                "扫描件识别与资料转换需要单独配置进阶服务，见 docs/FIRST_CONNECTION.md。")


class BasicService:
    def __init__(self, workspace):
        self.workspace_manager = WorkspaceManager(workspace)
        self.workspace_manager.bootstrap()
        self.workspace = self.workspace_manager.root.resolve(strict=True)
        self.allowed = [self.workspace]

    def call(self, name, args):
        if name in BASIC_NAMES:
            return studio.call(self, name, args)
        if name != "knowledge_workspace":
            raise ValueError("基础安装提供资料查看与演示制作；文档识别需要配置进阶服务。")
        if args.get("action", "inspect") not in ("inspect", "summary", "inventory"):
            raise ValueError("基础模式支持 inspect、summary 和 inventory")
        value = self.workspace_manager.call(**args)
        value["installation_mode"] = "basic"
        return {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}]}


def full_runtime(root):
    path = root/".local/runtime-selection.json"
    if not path.is_file():
        return None
    receipt = json.loads(path.read_bytes())
    if receipt.get("status") != "READY_FULL":
        raise ValueError("现有运行环境尚未就绪，请先修复该安装。")
    manifest = json.loads((root/"TOOLS/bemarkdown/TOOL_MANIFEST.json").read_bytes())
    python = (root/receipt["python"]).resolve(strict=True)
    if not python.is_file() or receipt.get("wheel_sha256") != manifest["wheel"]["sha256"]:
        raise ValueError("已有完整环境与当前程序不匹配，请检查原安装。")
    return python


def full_env(root):
    # setup.py already saved explicit token_env values for launching a full client.
    # Forward only the configured token variables to that child, never to host config or logs.
    env = os.environ.copy()
    config, client = root/".local/model-api.json", root/".local/mcp-client.json"
    if config.is_file() and client.is_file():
        roles = json.loads(config.read_bytes()).get("roles", {})
        values = json.loads(client.read_bytes()).get("mcpServers", {}).get("education-knowledge-base", {}).get("env", {})
        for role in roles.values():
            key = role.get("token_env")
            if key and key not in env and isinstance(values.get(key), str):
                env[key] = values[key]
    return env


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--mcp-root", type=Path, default=ROOT)
    parser.add_argument("--input-root", action="append", type=Path, default=[])
    args = parser.parse_args()
    root = args.mcp_root.resolve(strict=True)
    python = full_runtime(root)
    if python is not None:
        cmd = [str(python), "-I","-B","-X","utf8",str(root/"TOOLS/education_mcp/launch.py"),
               "--mcp-root",str(root),"--workspace",str(args.workspace)]
        for allowed in args.input_root:
            cmd.extend(["--input-root",str(allowed)])
        return subprocess.call(cmd,env=full_env(root))
    if root != ROOT:
        raise ValueError("所选旧安装缺少完整运行环境，请使用其原安装程序修复。")
    about = {"name":"education-knowledge-base","version": "basic-1",
             "websiteUrl":"https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource",
             "description":"教育知识库基础模式 · 项目作者（GitHub 账号）：BooksBoss17"}
    serve_stdio(BasicService(args.workspace), TOOLS, about, lambda: INSTRUCTIONS, studio.Receivers(), sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
