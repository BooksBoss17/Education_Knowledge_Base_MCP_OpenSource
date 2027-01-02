# 教育知识库 MCP 0.21.4

Windows x64 用户可下载 EducationKnowledgeBase-Connect-Windows-x64.zip 并解压，运行“开始连接.cmd”。使用 WorkBuddy 或 DeepSeek Harness 时也可以把仓库链接交给助手安装。首次连接默认下载三款推荐模型，已有完整安装沿用原配置。

- 修复 Word 透明图回读变黑的问题。Word 嵌图回执按媒体名定位，无可靠页码时返回 null。PDF 仅按页定位。
- 文档转换状态会核对作业类型与成功回执。语音、索引和预览任务须使用各自的查询入口。
- 中断下载的来源清单损坏时，其他任务仍可查看。恢复原始清单后查询可重新核验，不必重新下载。
- 统一从公开发行源码构建核心和连接包。构建时核对包内所有 Python 模块，覆盖会话进程和重试恢复所需的延迟导入。
- 旧单图接口在写入前提示使用 convert_document。底层 Word 自动识别需要显式适配器，现行转换入口会提供。
- BeMarkdown 核心为 0.4.6+localapi.8.review.6。核心已包含在连接包中，普通用户无需另装 wheel。
- 已有教学空间请保留原件、隐藏目录和数据库。更新后请重新连接客户端。

[构建说明](https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource/blob/mcp-v0.21.4/docs/BUILD.md) · [首次连接](https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource/blob/mcp-v0.21.4/docs/FIRST_CONNECTION.md)
