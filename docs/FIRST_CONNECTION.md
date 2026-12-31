# Windows 首次连接教育知识库

用户把链接发到哪个聊天，就先连接哪个客户端。只发了链接时问“要把这个知识库连接到当前聊天软件吗？”明确说“帮我装”即可开始。能确定是 WorkBuddy 或 DeepSeek Harness 时直接选用；无法区分时只问一次。在用户当前 Windows 电脑操作，普通网页聊天或云端沙箱无法代替本机登记。

默认首次连接同时下载 BeMarkdown 推荐的三款模型，合计约 3.39 GiB。先说明下载量，直接执行默认流程。

## 1　获取程序

打开[官方稳定发行](https://github.com/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource/releases/latest)。选 `EducationKnowledgeBase-Connect-Windows-x64.zip`。Agent 可按下面的 PowerShell 步骤读取官方 release、核对附件 SHA-256 并解压到独立临时目录。若当前正式发行尚无此附件，说明该版本未提供小白安装包，请说明情况；开发验收时直接使用提供的候选包及校验文件。

~~~powershell
$repo = 'https://api.github.com/repos/BooksBoss17/Education_Knowledge_Base_MCP_OpenSource'
$release = Invoke-RestMethod "$repo/releases/latest"
$asset = @($release.assets | Where-Object name -eq 'EducationKnowledgeBase-Connect-Windows-x64.zip')
if ($release.draft -or $release.prerelease -or $asset.Count -ne 1 -or $asset[0].digest -notmatch '^sha256:[a-fA-F0-9]{64}$') { throw 'No verified Windows connection package in this release.' }
$setupDir = Join-Path $env:TEMP ('EducationKB-' + [guid]::NewGuid())
New-Item -ItemType Directory -Path $setupDir | Out-Null
$zip = Join-Path $setupDir 'package.zip'
Invoke-WebRequest -UseBasicParsing -Uri $asset[0].browser_download_url -OutFile $zip
if ('sha256:' + (Get-FileHash -LiteralPath $zip).Hash.ToLowerInvariant() -ne $asset[0].digest) { throw 'Download checksum mismatch.' }
Expand-Archive -LiteralPath $zip -DestinationPath (Join-Path $setupDir 'app')
Set-Location -LiteralPath (Join-Path $setupDir 'app')
~~~

用户也可以自己解压，双击 **开始连接.cmd**，选 1（WorkBuddy）或 2（DSH）。需要首次启动的宿主先打开一次并进入聊天。受单位策略限制运行脚本时，向用户说明系统提示，按其设备管理规则处理。

## 2　只连接当前宿主

在解压目录中执行其中一条。适用于 Windows PowerShell 5.1 或 PowerShell 7，普通用户权限。不要替用户改为全局执行策略。

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Connect.ps1 -Client WorkBuddy
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Connect.ps1 -Client DSH
~~~

程序保存在当前用户的 LocalAppData 下；解压目录可在成功后移走。首次默认在用户 Documents 目录下使用“教育知识库”。它会优先复用既有连接记录、另一个宿主中的标准教育知识库登记，以及桌面的标准知识库安装和业务目录。自定义旧安装可用 `-ExistingRoot "原MCP程序目录" -Workspace "原业务资料目录"` 指定。新连接默认只允许访问选定的资料目录。已有其他连接器、同名但用途不同的登记、用户修改过的登记，都应保留；遇到冲突向用户说明具体选择。

## 3　由当前聊天确认

安装器返回 `awaiting_host` 表示独立进程已通过握手、工具发现和工作区自检。回到**当前宿主的新工具列表**，再实际调用 `knowledge_workspace`，参数 `{"action":"inspect"}`，将返回的 `workspace` 与安装器返回的目录核对。只有这一步成功，才告诉用户“已经连好了，你的资料在……”。工具可能带宿主前缀。

已有的空文件夹可能显示部分推荐子目录尚未创建。这与宿主连接状态分别判断。查看资料时，把框架自身的元数据与用户的文件区分开；没有用户资料时可以直接说“这里还没有你的资料”。无需自动修复文件夹。

- **WorkBuddy**：若弹出本地连接器信任提示，请用户确认教育知识库；在插件或连接器面板启用它。若当前聊天仍未加载，打开新聊天。
- **DSH**：在 MCP 服务器管理中查看服务。在所选会话启用工具调用；若服务列表还没有更新，提醒用户保存工作并重新打开 DSH。安装器不会代点信任、关闭聊天或消耗模型积分。
- 在新聊天续接可发：“请实际调用 education-knowledge-base 的 knowledge_workspace，使用 inspect，告诉我资料在哪儿。” 如工具仍未出现，只报告等待宿主确认，无需重新安装整套程序。

## 4　给用户一个可看见的成果

连接后可问：“要看看已有的资料，还是用你选的主题做一份三页演示？”前者先调用 `knowledge_workspace(action="summary")` 给出业务文件总数、一级目录及各自的文件数；用户需要文件名时再用 `inventory`。后者先问主题，然后用 `studio_create`、`studio_edit` 和 `studio_export`，把 HTML 导出到已确认的知识库目录，并给出可打开的文件路径。基础模式支持浏览器离线放映，也可导出 HTMLPPT。

## 确认推荐模型的准备情况

执行上面的连接命令时会默认下载推荐的三款模型，使用安装包自带的 Python。先完成宿主登记，再校验和下载文件。首次下载约 3.39 GiB，可能需要数分钟。无需单独安装 Python 3.11 才能下载。仅当用户明确选择不下载时加 `-SkipModels`。

| 返回的 `bemarkdown.status` | 含义与处理 |
|---|---|
| `verified` | 三款模型的 64 个文件全部通过校验。配置路径在 `bemarkdown.config`，本次实际下载个数见 `downloaded_files`。 |
| `pending` | 已建立的连接保留。根据 `reason` 检查网络、空间或校验问题。恢复后再执行同一条连接命令。不要清空用户资料、删除原配置或重新解压整套程序。 |
| `existing_full` | 沿用原完整安装及模型服务，未改动其配置，未重新下载。 |
| `skipped` | 按用户要求跳过下载。 |

连接器在当前用户的本地应用数据目录内建立独立模型目录，两个宿主共享同一版本的权重。重连会复核长度和 SHA-256。支持字节范围的上游可接续中断的文件，不支持时只重新取当前文件。查询状态和断开连接均不会下载模型。

模型就绪后请按[推荐配置](MODELS.md)继续准备完整推理环境。尚未完成转换测试时，向老师分别报告工作区连接、模型下载和识别能力。

## 之后的使用与恢复

- 在第二个宿主重新发同一句安装请求。两端共享同一份业务资料，各自在宿主内完成最后验证。
- 再次执行 Connect 可补做中断的连接。使用 `-Action Status` 查看登记；使用 `-Action Disconnect` 只解除本安装器为所选宿主管理的、内容仍匹配的条目。资料和另一个宿主的配置保留。手动登记的服务应在客户端中移除。
- 若需要识别扫描件，先询问是否配置模型。基础模式不提供扫描件转换工具。按 README 的进阶安装步骤，在安装器输出的 `program` 目录运行原有 Python 3.11 `scripts/setup.py --api-config <实际配置> --workspace <同一资料目录>`，再重新加载宿主。要使用的网络模型、费用和凭证由用户决定；不把示例地址当作可用服务，不在聊天里索取密钥。完整模式的现有安装继续使用原运行环境。
- 本机程序损坏时，核对官方包、占用进程和错误提示后再重试。不要删除知识库、清空整个宿主配置或把 API 密钥写入共享资料。

## 更新已有安装

从最新稳定版解压新的连接包，在原宿主再执行一次连接。安装器管理的基础连接会切换到校验后的新版，资料目录继续沿用；另一个宿主在它自己的连接流程中更新。若连接指向完整安装，服务版本由该安装目录决定。完整公开版请从同一标签解压新程序，在新目录按 README 的完整安装步骤使用原 API 配置及业务资料目录；验证后在宿主切换到新安装生成的登记。旧目录可保留供回退。

## 维护者制作发行附件

用 `python scripts/package_onboarding.py --output <输出目录>` 制作 ZIP 和 SHA-256；已缓存两个官方包时可传 `--package-cache <目录>`。Windows CI 使用隔离用户目录进行首次接入测试。正式发布时把生成的 ZIP 及校验文件作为同一 GitHub Release 的附件，匿名复核后再对用户宣传。附件内 CPython 和 PyYAML 各自的许可证均随上游分发包保留。
