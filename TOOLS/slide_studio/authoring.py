"""Shared HTMLPPT creative brief and delivery contract for API and MCP authors."""

from deck import check, element, slide
from equations import OMML_RULE, office_math

ADAPTIVE_GUIDE = (
    "根据本次要求判断最小修改范围。优先定位 context.slide 和 context.selection 指定的图层。"
    "局部请求只改相关图层或当前页，明确涉及其他页面或整份文稿时才跨页修改。"
    "范围不明确时先询问用户。"
)

SCOPE_GUIDES = {
    "deck": (
        "先根据受众、用途、时长与资料规划整稿：分几部分、各占几页、每页让观众理解或完成什么。"
        "用户要求先审方案时先给分镜并等待；通常自行规划并继续创作。按真实画布宽高设计每页 HTML 的主体、"
        "层次和观看顺序。内容可以是静态证据、图表、连续演示、交互程序或三维场景。选择能解释内容的形式，"
        "普通标题和说明尽量保留为可编辑对象。不要按动画数量分配页面。"
    ),
    "scene": (
        "为选中对象、框选范围或本页设计 AI 自定义场景。优先使用用户指定的对象和坐标；"
        "需要新模型时，在给定范围内创建独立 HTML 组件。保留其余内容和动画。"
    ),
    "page": (
        "根据本次请求编辑当前页。简单修字、样式调整直接修改对应字段；仅在用户请求演示、"
        "交互或重做本页时设计相应的 HTML 场景。保持其他页面和无关对象。"
    ),
}

MODELING = (
    "先决定观众需要观察、比较或操作什么，再选择 SVG、Canvas、WebGL 或原生元素。"
    "涉及过程、空间或因果关系时可编程建模：定义对象、初始状态、变化规则、可调参数和可见结果。"
    "图表从真实数据生成；静态记录可以保持静止。互动应使观众的操作改变有意义的结果。"
    "先设计场景与可观察的停顿，再绑定放映步骤；一次下一步可推进整段过程。让演示者控制揭晓时机。"
    "给动作起可读的名字，适当暴露编辑参数。资源随文稿内嵌以支持离线。"
)
ANIMATION_GUIDANCE = (
    "Self-contained HTML/SVG/Canvas/WebGL and inline JavaScript are supported in a component, "
    "including full-canvas scenes. Put code in html, scalar controls in parameters (window.studioParams), "
    "actions as an array of unique strings, e.g. ['推进']; each timeline action must match a declared string. "
    "Listen for window's 'studio-action' event (event.detail = action name); "
    "a slide step targets the component with effect='component', trigger='click', action, duration=0, delay=0. "
    "Back rebuilds the scene and replays earlier actions; design for replay, including user-generated measurements. "
    "Use presets for simple reveals when appropriate. Preserve native editable text and meaningful static evidence."
)
VERIFY = (
    "交付时结合实际可用工具验证初态、关键步、回退、重播和离线导出；有交互时实际操作并检查结果。"
    "静态快照只证明画面。无法执行的验证如实标注。"
)


def scope_of(context):
    scope = context.get("scope", "page")
    check(isinstance(scope, str) and scope in SCOPE_GUIDES, "未知创作范围")
    return scope


def instructions(scope, *, adaptive=False):
    parts = [ADAPTIVE_GUIDE if adaptive else SCOPE_GUIDES[scope]]
    if scope != "page":
        parts.append(MODELING)
    parts.extend([ANIMATION_GUIDANCE, OMML_RULE])
    if scope != "page":
        parts.append(VERIFY)
    return "\n".join(parts)


def canvas(deck):
    return {"width": deck["width"], "height": deck["height"]}


def brief(deck, scope="deck", *, adaptive=False):
    return {"scope": scope, "canvas": canvas(deck), "instructions": instructions(scope, adaptive=adaptive),
            "slideExample": slide("页面标题"),
            "formulaExample": element("formula", name="分式", text="a/b", omml=office_math("a/b")),
            "componentExample": element("component", name="场景", x=0, y=0, w=deck["width"],
                h=deck["height"], parameters={}, actions=["推进"],
                html="<output id='state'>准备</output><script>addEventListener('studio-action', "
                     "e=>{if(e.detail==='推进')document.querySelector('#state').textContent='已推进'})</script>"),
            "stepExample": {"target":"sceneId","effect":"component","trigger":"click","action":"推进","duration":0,"delay":0}}


class ScopeError(ValueError):
    """The reply attempted to write beyond the user's selected scope."""


def check_reply_scope(context, edits, *, allow_page_replacement=False):
    scope = scope_of(context)
    check(isinstance(edits, list), "无效编辑列表")
    for edit in edits:
        path = edit.get("path") if isinstance(edit, dict) else None
        check(isinstance(path, list) and path, "无效编辑路径")
        if scope != "deck" and (path[:2] != ["slides", context["slide"]] or (len(path) < 3 and not allow_page_replacement)):
            raise ScopeError("编辑超出当前页")

