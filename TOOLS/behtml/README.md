# BeHTML · 本地阅读工具

适用于教育知识库 MCP 0.21.0。供本机登录用户和受信任的 MCP 客户端使用，连接会话关闭后本机会话链接失效。

## 教师怎么用

直接双击本目录 Open-Library.cmd 即可打开相邻的默认知识库。自定义教学空间可将已有的根目录拖到该脚本上。仅供教师在本机使用，关闭启动窗口或阅读凭证过期后请重新打开。此入口不需要模型密钥。

- “打开我的知识库。” 由助手请求 `knowledge_catalog(action="reader")`，打开返回的本机地址。可以按原文件名搜索并切换到题库。教学空间、资料和缩略图不上传。提交给联网助手的聊天、返回的工具信息或材料另受客户端设置约束。
- “只给我看这份 Word，暂不入库。” 指定授权目录下的文件。助手完成视觉能力核验后，用 `behtml_convert` 的 source 建立临时预览，接着用 draft_id 查状态或打开。临时入口限 30 分钟。下一次创建临时阅读时会分批清理已过期、内容未变且无共享引用的临时副本。退出或过期时访问终止，磁盘文件可能稍后清理。不要把原始文件复制到原件库来绕过发布。
- “查看题号……的题面。” 题号需保留前导零。需要解析或回查出处时明确使用教师视图。同一道题有多个出处时可在题卡上分别选择。只在有证据时提示候选物理页。Word 换版或页码不明时回到文稿重新核查。
- “把这份讲义作为离线网页导出。” 明确要求导出并确认权限后才执行。网页或 PDF 在当前教学空间 Output/BeHTML 目录。网页文件是新的独立副本，已经带出的内容不能通过撤回阅读链接收回。

## 交给助手与校正页码

- 教师点“复制引用”，把 EKB1 引用发给同一教学空间的助手。文稿可指到纸张所在页，视频可指到整秒。课件和浏览器原生 PDF 仅引用整份资料。引用不含凭证、文档正文、路径或访问地址。助手使用 knowledge_catalog 的 resolve，或 behtml_open 配合 reference、view=teacher。还可在 knowledge_open 请求 include_reading=true 和教师视图，获取命中内容对应的已登记版本。
- 从原卷进入题卡，优先呈现本卷出处。老师从题干出处回原卷，核对后可点“校正题页”。跨页用知识库工具 knowledge_questions 的 locate 返回的 binding 和 revision，再明确确认用 set_page 传 first、last，撤销用 reset_page。校正不改题库、原件或 Markdown。来源或版式已变化时不套用旧校正。浏览器原生兼容阅读和临时文稿不保存校正。
- 含已核实纸外附图的旧文档，教师可在原版预览和离线网页中单独查看。PDF 导出保留纸内版式。

## 可用操作

| 工具 | 用途 |
|---|---|
| knowledge_catalog | list、summary、get、audit、reader、versions 和 history。可按相同资料标识查看用途。rename、move、withdraw、restore、replace、undo_replace 仅变更阅读目录，需要 confirmed 和最新 revision，不能删除旧资料 |
| behtml_convert | prepare 按 version_id 或指定临时 source 登记。retry 接续失败版本。sync 在明确确认后按 category 和分页批量补建。若发布后未提交到队列，先查 behtml_status 的 pending_events，再明确确认后用 resume 和 event 接续一份发布登记。原件已改变时需重新核对。默认复用，不用 force 重做正常副本 |
| behtml_status | capabilities 查看本机引擎及版本。get 查询指定版本或临时编号，summary 和 pending 检查队列。单独查看 worker_state 了解相关作业是否已正常退出。先查回执再重试 |
| behtml_open | 传 version_id、question_id、draft_id 三者之一，或传 library=true。支持 page、slide_id 和 seconds。题卡默认 stem，授权教师可传 teacher。阅读网址不要转发 |
| behtml_export | 仅 confirmed=true 时导出题卡网页或文稿 HTML/PDF。HTML 文档限 32 页及约 56 MiB 页图，长文稿用 PDF |
| knowledge_questions | list 按标签、题型、原卷版本或题干分页筛选。get 看题卡，locate 由教师提供题 ID 和原卷版本核对候选页 |
| knowledge_taxonomy | guide、draft、show、list、activate、reset。可选 profile 方案名。教师确认前只存草案，启用时传 expected 及 confirmed，初始内置版本为 builtin |

## 标签与导入

按学校、学科和学段拟定不同方案名。让助手依据获准的教学资料、教师提供的 Markdown 或明确指定的公开网页形成草稿，使用三级标题和叶标签列表。可传附加题型。先核对再启用。新建题组的 exercise_import prepare 与 labels 使用相同 profile。后续凭 import_id 续接，用原有绑定，禁止因换词表重新发布旧题。旧题和学生使用记录保留。原教育家的教师级词表继续按其桥接入口访问。

正式导入自动登记可用的原件阅读成品，单独的预览回执不改变索引。教材依据批准版本，试卷与答案分别绑定，讲义多个用途共用一份预览。若有失败，先看检查项和预览状态，不重发已成功的转录。纯转录没有默认发布行为。

## 运行边界

- Word 版式使用独立 LibreOffice 进程。配置可信的 EKB_BEHTML_SOFFICE，或通过安装根下 .local/behtml.json 指定排版程序及其摘要。没有排版程序时可正常查阅已支持的其他来源。未连接当前用户的 WPS 或 Word 进程。
- 常规 Word 作业使用 2 GiB 系统提交上限。若大文档因内存不足未生成，可在核对资源后选择“大文档重试”，或用 retry 并同时指定 large_document=true、confirmed=true。此时上限升为 6 GiB，仍由管理器排队，不自动放大所有导入作业。
- 部分旧 PDF 有阅读权限标记或依赖浏览器修复。旧库补建仅登记原文件，按浏览器权限打开，不解密、不生成定位或离线副本。
- 旧版 DOC 身份、活动内容和复杂嵌入对象无法核验时会拒绝转换。既有资料可使用经过来源验证的历史打印副本。字体、公式、裁切、页面位置与原 Office 软件可能存在差异，正式发放前请核对。PDF 为原版页图阅读，支持缩放和翻页。课件沿用可页工作稿与放映稿，视频受浏览器媒体支持限制。
- 输出在 PREVIEW/behtml-v1，工作区的 .education-mcp/library-v1 保存目录调整、任务、来源和标签关系。临时文件使用 tmp/behtml-v1。不要手动改名、搬移内部文件或把缓存当作可分享原件。退出后备份整个空间。迁移空间后先核对版本关联和身份。
- 目录列出可核实的发布资料。未发布草稿、额外备份和学生资料不应作为阅读目录。题面阅读仅提供获准题干和选项，不会自动筛除原题面本身误含的内容。给学生的文件使用题面导出并复查，不要共享教师入口、原卷链接或受信任的 MCP 操作权限。阅读目录的撤回不撤销原件或旧共享权限。
- 限可信教学资料使用。阅读网址是短期本地访问凭证，关闭 MCP 后重新获取。外链不自动下载。排版程序的进程限制不能替代操作系统安全隔离，高风险来源不要在常用账户打开。
- 公式由随附的 KaTeX 离线渲染。见 [KaTeX 许可](static/katex/LICENSE.txt)、[排版依赖](rendering/DEPENDENCIES.md)。
