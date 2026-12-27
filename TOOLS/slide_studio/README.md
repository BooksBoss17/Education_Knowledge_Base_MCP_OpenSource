# 可页核心 1.26.36 与知识库插件 1.9.0

项目作者（GitHub 账号）[BooksBoss17](https://github.com/BooksBoss17)

公开清单的 `version` 延续桌面核心版本，`adapter_version` 是插件独立版本。播放组件使用 1.26.37。宿主版本保持 0.20.0。完整模式在 Windows 安装时从仓库内的 `StudioVideo.cs` 本地编译旧视频转换助手。若缺少编译器或媒体组件，受影响的视频会按导入提示保留原片或封面。

基础连接包可查阅资源、创建、查看、编辑、导出文稿和查看文稿库。原生导入、打包、快照及协作需要完整模式。完整模式通过教育知识库 MCP 提供 14 项 `studio_*` 工具。重新连接后查看 `studio_catalog(section="authoring")`。使用桌面可页时，二者默认共用当前 Windows 用户的可页文稿库。自定义库请让两端使用相同的 `CLASSPAGE_STUDIO_HOME`。不要求启动桌面可页，也无需另外登记一份独立 MCP。

基于可页 1.26.36，包含新版放映组件和播放器。支持早期文本 HTMLPPT、原生二进制工作文件和离线 HTML。通过 `studio_export(format="htmlppt")` 保存可编辑工作文件，使用 `format="html"` 生成可在浏览器中独立放映的文件。两种产物保留同一份文稿和素材。请使用导出功能完成转换，不要仅改后缀。

新版工作文件需可页 1.26.36 或更新版本。仅打开旧稿不会改写文件。普通网页按整页导入，和可页自导出的可编辑 HTML 分开处理。文稿缺件、内容损坏和同名冲突会报错，无法用缓存补齐。新导入的演示文稿使用内置开源字体，旧文稿自带字体继续保留。仅对有明确授权的字库做网页子集化。

完整安装按版本安装 uharfbuzz 0.57.0。仅基础连接时，缺少此依赖会为用到的中文字体嵌入完整的开源字库，导出的 HTML 可能较大。

## 导入和转换

| 目的 | 调用示例 |
| --- | --- |
| 加入文稿库并取得可编辑 ID | `studio_import(path="文稿/示例.pptx")` |
| 复用同一工作稿 | `studio_import(path="文稿/示例.pptx", reuse=true)` |
| 批量加入文稿库 | `studio_import(paths=["甲.ppt","乙.pptx"])` |
| 只生成二进制 HTMLPPT | `studio_import(paths=["甲.ppt","乙.pptx"], operation="convert", directory="输出")` |
| 显式使用 WPS 演示 | `studio_import(path="旧稿.ppt", engine="wps")` |
| 用可页修改已有 HTMLPPT | `studio_import(path="输出/甲.htmlppt")` |

- 单份提供 `path`。批量提供 `paths`，每次 1 至 200 份 PPT 或 PPTX，返回的 `results` 与输入顺序相同。逐项读取 `state` 和成功时的 `id` 或 `file`。输入必须位于工作区或已授权输入根目录内。输出只能选工作区内已经存在的目录。仅转换遇到同名文件会自动另取名称。批量任务支持 MCP 请求取消，已完成的文件保留。
- 默认使用可页原生引擎。`mode="auto"` 按可用内存、处理器、供电与磁盘情况调度，批量加入文稿库最多同时两份，仅转换最多四份。`serial` 逐页处理，`parallel` 在一份文稿内并行处理相邻两页。指定 `engine="wps"` 需要 Windows 上可用的 WPS 演示。
- 默认不读取外链视频。确认原稿和同目录文件可信时可在原生转换中加 `local_video=true`。不访问视频网址。旧编码转码依赖 Windows 的媒体组件。无法完整恢复的内容请查看文稿的导入说明。
- 也支持单份 HTML 或 HTMLPPT。独立网页作为整页内容保留，导入不执行脚本。独立网页所需的脚本与素材请提前内嵌。
- 正式入库按[知识库 PPT 导入流程](../../SKILLS/ppt-import/SKILL.md)核对两份成品的文字排版和 OMML，确认后发布并备份原件。仅转换和加入本地文稿库均不会直接发布知识库资料。

## 资源与离线播放

`studio_catalog(section="resources")` 列出 Three.js、轨道控制器、glTF 加载器、ECharts、D3 和 Matter.js。附加 `name` 取得使用示例。指定单个资源时，`preview="cover"` 会附上预览图，`preview="component"` 返回可编辑的互动组件。获取组件时可附加文稿的 `id`，让示例尺寸匹配实际画布。将返回的 `component` 用作新对象的值，并把对象编号加入该页 `order`。普通查询只返回目录。在组件中声明 `dependencies`，工具会补齐依赖。首次使用可在工作区的 `Resources/Keye/` 缓存经过摘要核对的文件。只读工作区可使用插件自带资源。导出的文稿只包含实际引用的资源，离开本机也可以离线放映。

编辑前用 `studio_inspect` 核对页、对象、步骤和修订号。用 `studio_snapshot` 查看指定页或播放步骤。`studio_export` 可导出 HTML 或 HTMLPPT，`studio_package` 可导出带 HTML 和逐页图片的 ZIP。已有不同内容的同名导出文件会受到保护。原生文稿没有 WPS 原图时请使用默认快照。支持已有黑板与笔迹、平滑切换、交互动画和方向键步进。

## 协作

使用桌面端的配对码调用 `studio_session_pair`，凭据仅保留在配对会话中。`studio_session_receive` 返回留言后先 `studio_session_ack`。按返回的页面、对象、区域和授权范围修改。只有整稿授权允许跨页。

多步修改继续使用 `studio_edit`，`command.op` 设为 `task`。配对任务用留言的 `feedbackId` 作 `taskId`，附带凭据。独立任务用 `action="begin"` 和唯一 `request` 开始。步骤前报告 `progress`，每步用 `step` 提交当前 `base`、新的 `request` 和 `edits`。重试同一步沿用原请求编号。用 `status` 查询进度，被打断后停止旧任务。独立任务以 `finish` 或 `fail` 结束。已配对任务使用 `studio_session_reply` 收尾，不重复提交已写入的步骤。

项目代码与第三方资源分别遵循 [LICENSE](LICENSE)、[NOTICE](NOTICE) 和[第三方组件说明](THIRD_PARTY_NOTICES.md)。
