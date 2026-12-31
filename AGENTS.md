# 从聊天连接这台电脑的教育知识库

收到“帮我装载这个 MCP”及本仓库链接时，按[首次连接说明](docs/FIRST_CONNECTION.md)执行。单纯咨询或只发链接时，先弄清意图。连接当前 WorkBuddy 或 DeepSeek Harness，复用既有资料和手工登记。不得代替用户信任连接器。

1. 说明首次安装额外下载约 3.39 GiB。使用最新稳定 Windows x64 连接包内的 `Connect.ps1`，让默认流程同时准备三款 BeMarkdown 权重，无需再问是否要下载。只有用户明确要求跳过下载时才加 `-SkipModels`。已有完整环境会沿用原配置。
2. 给首次下载留足时间，避免并发启动。检查返回的 `bemarkdown.status` 和 `verified_files`。如果是 `pending`，解释剩余原因，保留已登记的连接。再次执行相同连接可续传。不要另跑全量模型下载。
3. 在当前聊天实际调用 `knowledge_workspace(action="inspect")` 确认目录，再告知老师连接状态和模型准备情况。程序报告 `awaiting_host` 时尚待宿主验证。
4. 仅在有完整推理环境并成功核对无敏感信息的样页后，才说明扫描识别可用。详见[推荐配置](docs/MODELS.md)。不擅自接入付费服务、提交资料或索要密钥。
