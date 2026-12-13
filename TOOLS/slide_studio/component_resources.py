"""Offline component libraries. Only this installed catalog can resolve script IDs."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import re
import os
import tempfile

ROOT = Path(__file__).resolve().parent
FILES = json.loads((ROOT / "resource_manifest.json").read_text(encoding="utf8"))
BUNDLED = ROOT / "resources"
FORMAT = "classpage/2"
MIME = "application/octet-stream"
MAX_REFS = 32
SPECS = {
    "three": ("三维模型、灯光和材质", "const scene = new THREE.Scene();"),
    "orbit-controls": ("旋转、缩放及平移三维视角", "const controls = new THREE.OrbitControls(camera, renderer.domElement);"),
    "gltf-loader": ("解析自包含 GLB，使用内存里的 ArrayBuffer", "new THREE.GLTFLoader().parse(bytes, '', gltf => scene.add(gltf.scene), console.error);"),
    "echarts": ("交互图表，支持 Canvas 和 SVG", "const plot = echarts.init(document.querySelector('#plot'));"),
    "d3": ("数据驱动的 SVG 图形与布局", "const x = d3.scaleLinear().domain([0, 100]).range([0, 600]);"),
    "matter-js": ("二维碰撞、约束和运动", "const engine = Matter.Engine.create();"),
}

# Gallery copy is separate from the technical catalog provided to models.
PREVIEWS = {
    "three": ("三维场景", "拖动星球改变倾角，观察光照和星环的遮挡关系。"),
    "orbit-controls": ("旋转观察", "拖动小岛，从不同方向观察风车。双击画面回到原来的角度。"),
    "gltf-loader": ("模型动画", "点击飞机让它转向，观察机身、机翼和螺旋桨怎样一起运动。"),
    "echarts": ("交互图表", "将鼠标移到曲线上，查看每天的订单量。图中使用模拟数据。"),
    "d3": ("关系网络", "拖动任意节点，看看与它相连的节点如何跟随移动。"),
    "matter-js": ("碰撞模拟", "点击画面投放小球，观察下落、碰撞和反弹。"),
}


def _preview_folder(key):
    if key not in PREVIEWS:
        raise ValueError("未知资源预览")
    return ROOT / "ui" / "resource-previews"


def cover(key):
    data = (_preview_folder(key) / (key + ".png")).read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("预览图片无法显示")
    return data


def preview(key):
    folder = _preview_folder(key)
    script = (folder / (key+".js")).read_text("utf8")
    if key == "gltf-loader":
        script = script.replace("__PLANE__", base64.b64encode((folder / "plane.glb").read_bytes()).decode("ascii"))
    runtime = (folder / "runtime.js").read_text("utf8")
    return dict(type="component", name=PREVIEWS[key][0], dependencies=resolve([key]),
                playbackMode="interactive", actions=[], parameters={},
                html="<style>body{margin:0;overflow:hidden;user-select:none;touch-action:none}"
                     "canvas,svg{display:block}canvas{touch-action:none}</style>"
                     "<body><script>"+runtime+"\ntry{"+script+"\n}catch(e){unavailable(e)}</script></body>")


def preview_pack(key):
    body = preview(key)
    assets = {ref["asset"]: "data:" + MIME + ";base64," + base64.b64encode(resource_bytes(ref)).decode("ascii")
              for ref in body["dependencies"]}
    return {"component": body, "assets": assets}


# The plugin worker sets this from the host workspace, never from a document.
_workspace = None


def use_workspace(workspace):
    global _workspace
    _workspace = Path(workspace).resolve(strict=True)


def _valid(data, spec):
    return len(data) == spec["bytes"] and hashlib.sha256(data).hexdigest() == spec["asset"]


def _read(path, spec):
    with path.open("rb") as f:
        data = f.read(spec["bytes"] + 1)
    if not _valid(data, spec):
        raise ValueError("离线资源校验失败：" + spec["name"])
    return data


def _workspace_directory():
    folder = _workspace
    for part in ("Resources", "Keye"):
        folder = folder / part
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or folder.resolve(strict=True) != folder:
            raise ValueError("知识库资源路径不能重定向")
    return folder


def _cache(root, spec, data):
    """Publish verified bytes only. Never overwrite a user's same-name file."""
    target = root / spec["file"]
    with tempfile.NamedTemporaryFile(delete=False, dir=root) as tmp:
        scratch = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            try:
                os.link(scratch, target)
            except FileExistsError:
                pass
        finally:
            tmp.close()
            scratch.unlink(missing_ok=True)


def resource_bytes(ref):
    spec = _lookup(ref["id"])
    if ref["asset"] != spec["asset"]:
        raise ValueError("离线资源与指定版本不符")
    filename = spec["file"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.js\.gz", filename):
        raise ValueError("内置资源文件名无效")
    folder = None
    if _workspace is not None:
        try:
            folder = _workspace_directory()
            path = folder / filename
            if path.is_file() and not path.is_symlink() and path.resolve().parent == folder:
                return _read(path, spec)
        except (OSError, ValueError):
            # Read-only and corrupt caches cannot change the trusted version.
            folder = None
    try:
        data = _read(BUNDLED / filename, spec)
    except OSError as exc:
        raise ValueError("缺少离线资源 " + ref["id"] + "，请修复安装或改用已内嵌该资源的文稿") from exc
    if folder is not None:
        try:
            _cache(folder, spec, data)
        except OSError:
            pass
    return data


def _lookup(name):
    if not isinstance(name, str) or not name or len(name) > 100:
        raise ValueError("请指定有效的离线资源名称")
    key, sep, version = name.partition("@")
    spec = FILES.get(name) or FILES.get(key)
    if not spec or (sep and version != spec["version"]):
        raise ValueError("未知离线资源或版本：" + name + "，请查询 studio_catalog(section='resources')")
    return spec


def resolve(values):
    if not isinstance(values, list) or len(values) > MAX_REFS:
        raise ValueError("dependencies 必须是离线资源名称数组")
    ordered, versions, visiting = [], {}, set()

    def visit(entry):
        if isinstance(entry, str):
            name = entry
        elif isinstance(entry, dict) and set(entry) == {"id", "asset"}:
            name = entry["id"]
        else:
            raise ValueError("组件依赖只接受内置资源名称或已锁定的引用")
        spec = _lookup(name)
        key = name.partition("@")[0]
        identity = key + "@" + spec["version"]
        if isinstance(entry, dict) and (name != identity or entry["asset"] != spec["asset"]):
            raise ValueError("组件依赖版本与校验值不符：" + name)
        if key in versions:
            if versions[key] != identity:
                raise ValueError("同一组件不能混用多个版本：" + key)
            return
        if key in visiting:
            raise ValueError("离线资源存在循环依赖")
        visiting.add(key)
        for requirement in spec["needs"]:
            visit(requirement)
        visiting.remove(key)
        versions[key] = identity
        ordered.append({"id": identity, "asset": spec["asset"]})
    for value in values:
        visit(value)
    if len(ordered) > MAX_REFS:
        raise ValueError("组件引用了过多离线资源")
    return ordered


def references(deck):
    """Unique referenced script bytes, stable order; no disk reads."""
    result = {}
    for slide in deck["slides"].values():
        for obj in slide["elements"].values():
            for ref in obj.get("dependencies", []):
                result.setdefault(ref["asset"], ref)
    return result


def bind(deck, plain_format):
    """Canonicalize only on authoring; readers validate file-provided locks strictly."""
    used = False
    if not isinstance(deck.get("slides"), dict):
        raise ValueError("幻灯片集合无效")
    for slide in deck["slides"].values():
        if not isinstance(slide, dict) or not isinstance(slide.get("elements"), dict):
            raise ValueError("页面对象集合无效")
        for obj in slide["elements"].values():
            if not isinstance(obj, dict):
                raise ValueError("页面对象格式无效")
            if "dependencies" not in obj:
                continue
            if obj.get("type") != "component":
                raise ValueError("只有互动组件可以使用 dependencies")
            refs = resolve(obj["dependencies"])
            if refs:
                obj["dependencies"] = refs
                used = True
            else:
                del obj["dependencies"]
    deck["format"] = FORMAT if used else plain_format


def catalog(name=None):
    names = [name] if name is not None else list(FILES)
    items = []
    for key in names:
        spec = _lookup(key)
        short = key.partition("@")[0]
        purpose, example = SPECS[short]
        entry = dict(id=short+"@"+spec["version"],name=spec["name"],api=spec["api"],
                     purpose=purpose,requires=[r["id"] for r in resolve([key])[:-1]],
                     bytes=spec["bytes"],license=spec["license"])
        if name is not None:
            entry.update(example=example,asset=spec["asset"])
        items.append(entry)
    return items


def instructions():
    brief = "，".join(e["id"] + "→" + e["api"] for e in catalog())
    return ("根据用户想展示的效果自行选用离线资源，不要要求用户配置技术环境。"
            "三维用 three，拖动视角用 orbit-controls，自包含 GLB 用 gltf-loader，"
            "数据图表用 echarts，关系图用 d3，二维运动用 matter-js。"
            "在组件上写顶层 dependencies，例如 [\"orbit-controls\"] 自动带入匹配的 three。"
            "按需声明，直接用全局对象，不写 CDN、路径、import 或库源码。SVG、Canvas 无需依赖。"
            "已有组件的依赖随对象保留，可用精确版本或短名。资源：" + brief)

