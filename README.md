# Education Knowledge Base MCP · BeMarkdown API 版

项目作者（GitHub 账号）：[BooksBoss17](https://github.com/BooksBoss17)

在 WorkBuddy 或 DeepSeek Harness 里查看本机资料，做一份能用浏览器打开的演示。需要整理扫描件时，可以再连接文档识别服务。

## 第一次用？把这句话发给 WorkBuddy 或 DeepSeek Harness

~~~text
帮我把这个教育知识库连接到你这里。如果我已经装过，请继续用原来的知识库。连好后，请实际查看我的知识库，告诉我资料放在哪里。
https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource
~~~

在 Windows x64 上，首次可先查看资料和制作幻灯片。基础连接包自带私有运行环境，用户无需安装 Git、Python 或填写模型密钥。扫描件识别可在需要时启用。

**给正在协助安装的 Agent**：按[首次连接操作说明](docs/FIRST_CONNECTION.md)取得正式包、连接当前宿主，并在本聊天完成验证。用户只发链接时，请先确认是否要安装。

本版 MCP 适配器与源码包为 **0.21.1**，BeMarkdown 核心为 **0.4.6+localapi.8.review.4**。

## 想把扫描试卷转成可编辑文字？

把下面这段话和链接一起发给能操作这台 Windows 电脑的 WorkBuddy 或 DeepSeek Harness。

~~~text
请在这台电脑上安装或复用教育知识库 MCP，保留已有资料，实际连接后告诉我资料放在哪里。我还想识别扫描试卷，请先检查电脑是否适合 BeMarkdown 推荐的三款本地模型，告诉我下载量和可选方案。等我选好再下载或接入服务，最后用不含个人信息的一页样例验证文字、公式和表格识别。
https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource
~~~

| BeMarkdown 推荐模型 | 负责的内容 | 模型文件约占 |
|---|---|---:|
| PP-DocLayoutV3 | 找出版面区域，判断阅读顺序 | 127 MiB |
| Xiaomi-OCR-0 | 识别公式和公式框内的文字 | 1.65 GiB |
| OvisOCR3 | 识别正文和表格，两项共用一份模型 | 1.61 GiB |

**只查资料或做演示，可以跳过这三款模型。** 扫描识别需要完整环境。三款模型文件合计约 **3.39 GiB**，运行环境和临时文件要另留空间。内置本地方案在 Windows + NVIDIA 上验证过。电脑不适合本地运行时，可以接学校已有的兼容服务。使用外部服务前，先确认页面或裁图发往哪里以及是否收费。

[推荐配置与验收步骤](docs/MODELS.md) · [查看四项配置模板](config/local-model-server.example.json) · [只下载这三款模型](MODELS/README.md)

[教学检索](TOOLS/education_mcp/KNOWLEDGE_SEARCH.md)支持按原卷题号和主考标签筛选。找类似情景时可用 `prefer_main_tag` 优先排序，先以 `detail="preview"` 浏览候选，再回读整道题或整份材料。已有索引可继续使用。

完整模式新增分类检索、来源打开和索引维护。按教材、原卷或课件等范围查找资料，可在导入结束后刷新受影响类别。PPT 归档优先使用随附的可页原生转换器生成 HTMLPPT 与离线 HTML，无需安装 WPS 或可页桌面版，检查两份成品的文字位置及 OMML 后逐份入库。详见[教学资料检索与索引](TOOLS/education_mcp/KNOWLEDGE_SEARCH.md)和[PPT 入库说明](SKILLS/ppt-import/SKILL.md)。

## 知识库目录与文件统计

询问“我的库里有多少资料”时调用 `knowledge_workspace(action="summary")`。它按磁盘现状列出直接子目录（包括空目录）、各子树的文件和目录总数、当前层直属文件数，以及所选范围各扩展名的文件数。结果里的每个目录行包含该目录自身，总计中的目录数不含所选起点。设置 `prefix` 可逐级查看，例如 `{"action":"summary","prefix":"KNOWLEDGE_BASE/TEXTBOOKS"}`。文件数是磁盘上的文件条目数，盘点也会统计图片和索引文件；题目数、教材册数需要查询对应业务记录。

需要文件名时用 `inventory`，沿用相对路径排序。两个动作都支持 `offset`、`limit` 和 `next_offset`，分别给子目录或文件分页。每次请求重新盘点，增删文件后重新从第一页查询。根目录的 `tmp` 整棵跳过；业务目录内自建的同名文件夹照常计数。根 `.education-mcp` 的内部文件和目录数量单列在 `internal_metadata`，不列内部文件名。在子目录查询时此字段为空。根级文件计入总数，且单列在 `direct_files`。

`complete=false` 表示有链接跳过、目录不可读或扫描中出现错误；此时给用户说明覆盖范围。子目录行也标记是否完整，无法读取的目录会标为部分统计。返回错误及跳过链接的总数和各自最多 100 条样例。盘点只读取文件系统元数据。连接时使用的 `inspect` 仍只核对已配置的框架目录。

## 可页幻灯片工具与语音提供方

可页核心 1.26.36 与知识库插件 1.9.0 在完整模式下提供 14 项工具。基础连接包保留六项文稿工具。完整模式可批量转换 PPT、PPTX，预览离线资源，分步编辑并导出离线 HTML 或二进制 HTMLPPT，兼容早期文本 HTMLPPT，保留黑板和批注。可选的 WPS 兼容模式和浏览器截图需要相应的本机程序。[可页工具说明](TOOLS/slide_studio/README.md)

可在同一文本框内修改文字与行内公式。交互演示由操作者接管后，翻页保留当前结果。制作物理演示时可选用[可页物理演示技能](SKILLS/keye-physics-demonstrations/SKILL.md)。

语音转写支持本地 Qwen 或用户配置的 HTTP 识别和对齐服务。可选择原生时间戳、独立对齐或仅转写。[语音配置和可选安装](TOOLS/speech_transcribe/README.md)

## 课标与教研资料导入

从 [主会话调度](SKILLS/education-import-orchestrator/SKILL.md)开始，按 [课标与教研资料导入 Skill](SKILLS/curriculum-research-import/SKILL.md)执行。支持 PDF 课标、考试评价与教学研究资料。助手可直接读取随包 SKILL.md。需要注册客户端技能时，将两个技能目录连同随附脚本放入该客户端识别的目录，并继续使用同一 MCP 业务工作区。

发布时每份资料独立存放于知识库的课程标准与教研分类，输出索引、正文模块与清单，插图存放在资料自己的 DIAGRAMS 目录。审查确认后的跨页续句合并，出版信息保留来源页。主会话用 runtime_jobs 与 runtime_monitor 记录从转换到发布的资源采样。

## 整批任务与资源监控

主会话用 `runtime_jobs` 登记任务，在调用业务工具时传递同一个 `task_run_id`。完成、暂停和取消可统一收尾，管理器记录退出结果。使用 `runtime_monitor` 查看工具响应时间、模型请求及本机资源。教材导入使用随包提供的 Skill。[MCP 调用说明](TOOLS/education_mcp/README.md) · [教材导入 Skill](SKILLS/textbook-import/SKILL.md)

## 转换流程

```text
PDF / 图片 / Word中的截图
  → layout：版面框和阅读顺序
  → formula：公式与框内文字
  → table：完整表格（保留单元格内公式）
  → text：其余可见文字及漏框公式
  → 位置组装、同源去重、残片过滤
  → document.md + 图片 + 来源与校验清单

原生Word正文、表格、可解析公式 → 直接解析；无需先转PDF
```

成功识别的公式、表格区域在后续文字输入中遮盖，失败内容保留来源待核。四个角色可指向不同服务，也可以共用一个模型。普通聊天API不能直接充当版面检测器：layout 必须返回图像像素坐标、类别及阅读顺序。

## 快速开始（Windows MCP）

以下步骤面向需要 PDF、截图、Word 转换的完整安装。基础连接见上面的“第一次用”。模型由使用者选择，可以部署自己的本地服务，也可以通过本地网关调用联网 API。

安装 Python 3.11、Git。复制并编辑 `config/model-api.example.json`，指向你自己的四角色服务。核心连接回环地址；远端服务通过下一节的网关接入。

```powershell
$env:BEMARKDOWN_GATEWAY_TOKEN = 'replace-with-a-long-random-local-token'
python scripts/setup.py --api-config config/model-api.example.json --workspace C:/KnowledgeWorkspace
```

安装器只安装转换依赖和本仓库的核心wheel，不下载Torch、模型或LibreOffice。将生成的 `.local/mcp-client.json` 合并到MCP客户端配置中；如需转换工作区外文件，在启动参数中添加 `--input-root` 和允许目录。不要提交 `.local` 或密钥。

受管 MCP 目前支持 Windows；API模式的客户端不要求本地GPU。推理服务自身负责资源预算，客户端只对自己的RAM和作业生命周期进行管理。内置本地模型模式另有GPU环境要求，见 [模型与部署](docs/MODELS.md)。Linux/macOS可尝试核心CLI，未宣称完整MCP管理器跨平台支持。

```powershell
# 独立核心CLI；不经过MCP队列，调用者自行管理并发
.local/runtimes/<wheel-hash>/Scripts/python.exe -m bemarkdown convert input.pdf --api-config config/model-api.example.json --output-root outputs --json
```

## 调用联网API

编辑 `config/gateway.example.json`：layout使用兼容的版面服务；formula/table/text可使用支持图片的 Chat Completions 兼容服务，填写完整URL和实际模型名。示例域名是占位符，不能直接调用。

```powershell
$env:MODEL_API_KEY = '填写你的密钥'
# 使用安装生成的Python路径启动网关（保持运行）
.local/runtimes/<wheel-hash>/Scripts/python.exe scripts/api_gateway.py --config config/gateway.example.json
```

远端调用会发送相应页面/裁图，并按服务商计费。密钥从环境变量读取；网关不自动重试，不将服务商错误正文写入日志。必须设置至少16字符的 `BEMARKDOWN_GATEWAY_TOKEN` 保护网关，并在客户端各角色配置 `token_env`；使用MCP时将此环境变量配置在MCP客户端启动环境中。

**这是协议适配，不保证每一家服务商原样兼容。** 不支持的图片格式、模型参数、结构化表格输出等须由使用者适配。公开测试使用本机模拟上游，未使用你的密钥或实际付费服务。远端model_fingerprint表示声明配置的指纹，不表示已核验远端权重。

## 本地模型

推荐通过自建服务实现 [四角色协议](docs/API.md)，这样可随时替换模型，无需修改转换核心。已有V3/Xiaomi/Ovis后端作为可选参考；不安装它们也能使用自建或远端API。见 [部署说明](docs/MODELS.md)。

## 输出与边界

- 输出包含Markdown、图片、来源坐标、模型响应身份和文件哈希，支持包校验。
- 低信息残片过滤有意接受少量孤立标点损失，以减少错误扩写；不是通用纠错器。
- OCR错字、复杂布局、公式与配分归属仍可能需要核对。工程测试通过不等于全文或检索问答准确率认证。
- 源码与已发布wheel逐文件对应；不包含模型权重、教材样本、个人路径、宿主环境或密钥。

许可证：AGPL-3.0-only；第三方与模型各自许可见 [说明](THIRD_PARTY_NOTICES.md)。


### Optional stage sessions

The gateway discovers `/v1/capabilities` for BeMarkdown upstreams. Roles advertising `bemarkdown-model-session-v2` can reuse an owned model worker across transport batches through open/infer/status/close. Other roles, including ordinary Chat Completions, retain v1 behavior. Configure `session_mode` as `auto` (default), `off`, or `required` in the client role configuration; `batch_items`, `batch_bytes`, and optional `batch_pixels` bound transport requests. These do not enable GPU parallel inference or certify remote resource release. Changing models still requires checking the provider's limits, request duration and resource policy.

Completion and unload are separate: a v2 infer result reports request_complete=true and model_unloaded=false; close must confirm CLOSED and model_unloaded=true. A lost inference response may be recovered from a matching request receipt, never blindly repeated. The gateway forwards at most one active session and retains 64 closed-session routes; upstreams own their idle cleanup. This release does not automatically resume interrupted document conversions. The MCP status includes stage/batch progress when supplied by the converter.

阶段会话的字段、完成收据、超时及资源边界见[协议说明](docs/MODEL_SESSIONS.md)。

## 0.4.6 更新

Word矩形图片按裁剪、翻转、旋转和普通非重叠图片组合的可见外观转录。公式邻近行切分、配分组装和同源框去重已改进。重复裁图缓存按文档和API身份隔离，实验连续文字行合并默认关闭。

当前采用monitor资源策略，记录客户端内存和受管进程用量，应用层RAM/VRAM档位与自动上限停用。联网API服务端的资源由服务提供方管理，本地外部模型服务由使用者部署。通过config中的四角色接口配置选用自己的模型。

复杂遮罩、重叠图片组合仍保图待核。两个已调查的公式填空标签与截断边框样例本轮未增加修复，内容准确率须按实际资料复核。


## MCP 调度与连接

单图补转由持久作业管理器执行，重连后查询同一作业。`runtime_jobs` 面向当前工作区。升级后重连客户端，教材导入使用随包 Skill。使用源码 ZIP 安装时，请解压到新目录再配置。凭据轮换步骤见[运行管理器说明](TOOLS/runtime_manager/src/ekb_model_runtime/run_manager/README.md)。

## 物理题目导入

[题目导入 Skill](SKILLS/exercise-import/SKILL.md) 配合 exercise_import 使用。支持题卷与答案卷配对、按章节拆题、Agent 赋标、缺答案或详解时补写并记录来源。发布后生成每份原件的 Markdown 和 SQLite 题库。

## 教学视频导入

使用[教学视频导入 Skill](SKILLS/instructional-video-import/SKILL.md)处理本地或 B 站视频，保留带时间戳的转写与带图课堂笔记。视频工具按需安装，请参阅[视频依赖配置](TOOLS/bilidown/README.md)。

## 知识清单导入

[知识清单导入 Skill](SKILLS/knowledge-checklist-import/SKILL.md)使用 checklist_import 暂存、逐段核对并发布独立清单和讲义知识摘录。混合讲义共用转录，分别对账题库和知识清单。


## 完整教案导入

原生表格式 DOCX 通过[教案导入 Skill](SKILLS/lesson-plan-import/SKILL.md)保留完整教案、教学环节、师生活动、原生公式及板书，支持预览、逐行回源、按原件归档和索引回读。

## 自适应并发调度

导入 Skill 按设备容量派发最多三个宿主审阅子代理。使用 runtime_jobs 的 capacity 查看设备预算和队列状态，inspect 查看任务租约。带 task_run_id 的原图读取进入 CPU 队列。API 版的外部模型服务由提供方管理，客户端调度自身的工作进程与内存。

## 可选模型与 B 站账号

Windows 视频工具支持本机扫码登录，见 [视频工具说明](TOOLS/bilidown/README.md)。可从上游按固定版本下载模型，见 [模型清单](MODELS/README.md)。

## 原件目录、题库和本机阅读

0.21.1 延续 0.21.0 的 42 个完整模式工具。基础连接包仍支持空间查看和演示。需要原件阅读、题卡或学科标签时，请按[完整模式安装步骤](docs/FIRST_CONNECTION.md)安装完整运行环境。已有工作区请保留原件、隐藏目录与数据库，升级前先退出客户端并备份。不要把新版覆盖在旧程序目录上。

新增工具为 `knowledge_catalog`、`knowledge_questions`、`knowledge_taxonomy`、`behtml_convert`、`behtml_status`、`behtml_open` 和 `behtml_export`。Word 排版需要另装 LibreOffice。完整的导入、检索和预览是不同步骤，保留导入回执可避免重复工作。

可以直接说“打开我的知识库”“打开这个版本的讲义”“帮我找题面并预览原卷”。knowledge_catalog 的 reader 动作返回本机短时阅读入口，保持 MCP 宿主运行。在阅读器里选择分类、搜索文件、查看题卡、打开原件预览。只读目录不会发起模型转换。程序关闭或入口过期时请重新获取。

Word 使用独立排版进程生成固定版式，PDF 按原页显示，课件沿用可页 HTML，教学视频按本地时间定位。资料入库后随发布自动登记预览，预览失败不需要重新转录。知识清单、题库与原卷可共享同一份阅读副本。高级操作和限制见 BeHTML 使用说明。

[BeHTML 使用说明](TOOLS/behtml/README.md)
