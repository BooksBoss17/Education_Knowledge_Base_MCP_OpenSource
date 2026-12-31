# BeMarkdown 教师推荐配置

只需要查看文件或制作演示时，按[首次连接](FIRST_CONNECTION.md)操作即可。要把试卷、教材或截图里的内容转成 Markdown，先选择识别方式。已有可用配置可以继续使用。

## 选哪种方式

- **本机识别**适合有兼容 NVIDIA 显卡的 Windows 电脑。请 Agent 先检查驱动、可用显存、内存、磁盘空间和现有的 Python 环境。可在本机处理页面，另行确认聊天助手接收哪些内容。
- **学校或外部识别服务**适合没有合适显卡的电脑。不需要本机模型时，可以在连接前明确要求跳过下载。先确认服务能处理四项任务，再核对图片发送范围和费用。请用环境变量配置密钥，勿把密钥发给聊天助手或写进共享资料。

## 本地推荐组合

| 任务 | 下载标识 | 用途 | 模板参数 |
|---|---|---|---|
| 版面 layout | `PP-DocLayoutV3` | 定位题干、公式、表格并决定阅读顺序 | 检测阈值 0.35 |
| 公式 formula | `Xiaomi-OCR-0` | 识别公式与框内文字 | 最多生成 2,048 个 token |
| 表格 table | `ovisocr3` | 输出保留行列关系的 HTML 表格 | 最多生成 4,096 个 token |
| 正文 text | `ovisocr3` | 处理剩余文字及漏框公式 | 最多生成 2,048 个 token |

共用的 OvisOCR3 只下载一份。当前[固定版本清单](../MODELS/upstream-models.json)共 64 个文件，约 **3.39 GiB**。这个数字只表示文件体积，不能用来判断显存够不够。还要为 Python、推理框架和转换过程留空间。基础包不附带权重。原生 Word 的正文、表格和可解析公式可以直接解析，截图另走识别流程。

## 给协助安装的 Agent

1. 先核对现有 MCP 及资料目录。基础连接提供查看资料和制作演示的工具。扫描识别需要按[完整安装说明](../README.md)准备 Python 3.11、Git 及转换依赖。已有完整环境可复用。不要覆盖原安装或共享资料。
2. Windows 连接包从 0.21.2 起自动下载并核对推荐权重。查看本次连接结果里的 `bemarkdown.directory` 和 `bemarkdown.config`。文件保存在 `%LOCALAPPDATA%\\EducationKnowledgeBase\\models` 下按模型清单区分的目录。两种宿主可以复用同一套。选择本机识别时，优先使用这里已校验的模型。旧版或主动跳过自动下载的用户可按[手动下载说明](../MODELS/README.md)操作。
3. 根据所选部署方式使用下列配置。已有可用服务时保留原配置。
   - **自动下载**　将结果中 `bemarkdown.config` 指向的配置复制到完整安装的 `TOOLS/bemarkdown/config/local-model-server.json`。它已引用三个实际模型目录，四个角色均已配置。先创建缺少的父目录，不覆盖已有配置。
   - **手动下载**　可使用[本机模板](../config/local-model-server.example.json)。复制到上面的配置位置后，其中的相对路径会找到程序根下的 `MODELS`。另选下载目录时，逐项核对四个角色的路径。

4. 下载脚本只获取模型。按下方内置后端说明准备兼容的推理依赖，核对当前转换程序实际选择的配置。使用外部服务时跳过本地下载和模板复制。
5. 在客户端重新加载 MCP，实际调用 `knowledge_workspace(action="inspect")` 核对资料目录。使用能看图的助手，按[工具说明](../TOOLS/education_mcp/README.md)完成 `bemarkdown_vision` 的图片验证，再通过 `bemarkdown_convert` 转换一页同时含文字、公式和表格的无敏感样例。对照原图检查段落顺序、分数线与上下标、表头及行列。分开说明哪些步骤已通过。遇到未配置的服务或无法看图时，说明停在哪一步。

旧版 0.21.0 的等价下载命令是 `python scripts/setup_models.py PP-DocLayoutV3 Xiaomi-OCR-0 ovisocr3`。推荐组合不含向量检索和语音模型，无需使用 `all`。

不同后端可以按[四角色 API 协议](API.md)接入。服务端管理显存、并发和模型卸载。普通聊天服务还需单独配备能返回区域坐标、类别和阅读顺序的版面服务。

## 内置本机后端

内置方案曾在 Windows + NVIDIA 环境验证。上游授权条款见各模型的仓库，模型来源和修订见[下载清单](../MODELS/upstream-models.json)。如使用自建服务，请按[四角色接口](API.md)实现。联网服务通过本机网关转发，远端需用 HTTPS。模型服务负责管理其显存，客户端的资源统计不代表远端显存占用。

- **运行环境**　在 `.local/runtime-selection.json` 指定的 Python 环境中准备兼容的 Torch、torchvision、Transformers、accelerate、einops、timm、sentencepiece 和 OpenCV。完整安装脚本使用 `--api-config` 初始化客户端，示例配置只描述接口。安装完成或显示 `READY_FULL` 不能证明模型已经能识别页面。
- **配置选择**　[转换入口](../TOOLS/bemarkdown/convert.py)优先读取进程环境变量 `BEMARKDOWN_MODEL_API_CONFIG`，再读取 `.local/model-api.json`。两者均未指定外部服务时，才按 `TOOLS/bemarkdown/config/local-model-server.json` 启动内置服务。先确认没有正在执行的作业。切到内置模式前，备份原配置及客户端登记，保留恢复路径，在该 MCP 的启动环境中取消外部配置变量，并将现有的 API 配置安全移出默认路径。重启空闲管理器和客户端后验证。要恢复原服务，按原路径还原配置和启动环境。
- **迁移**　在目标电脑重新运行安装器，沿用已确认的业务资料目录。不要复制另一台电脑的 `.local/runtime-selection.json`，也不要将密钥或 `.local` 放入共享资料。

[本机服务源码](../SOURCE/bemarkdown/local_model_server.py) · [视觉推理后端](../SOURCE/bemarkdown/pdf/visual_serial_runtime.py) · [首次连接和恢复](FIRST_CONNECTION.md)
