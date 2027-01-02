# 从公开源码构建和发布

构建输入是本仓库 `SOURCE/bemarkdown`、公开工具、许可与安装适配。构建机使用 Windows x64 和 CPython 3.11。首次连接不需要老师运行以下命令。

## 复建已审核版本

在干净的 Git 检出目录执行。输出目录放在工作树外，且应为空。

~~~powershell
$assets = Join-Path $env:TEMP ("ekb-" + [guid]::NewGuid().ToString('N'))
python -B scripts/verify_release.py --strict-git
python -B scripts/package_onboarding.py --strict-git --output $assets
python -B scripts/check_release.py --assets $assets --install-test
~~~

构建连接包时可以指定 `--package-cache`，使用事先取得的两个官方安装依赖，仍须通过内置摘要校验。安装验收默认在临时目录中联网安装 Python 依赖并运行 pip check，也可以传 `--dependency-runtime` 复用已备好的测试依赖。测试只用合成文档、本地回环和隔离工作区。它不下载模型、不连接真实教学空间，不能替代实机识别质量评测。

只要核心包时运行 `python -B scripts/build_core.py --output <输出目录>`。此命令只读取 SOURCE 和依赖声明，不读取现成 wheel、开发目录或旧版补丁。完整构建也使用同一个生成器。提交的 wheel 供直接安装和核对已审版本。构建时即使移开该文件，仍能从源码得到相同核心。如果文件存在且与源码重建不一致，构建会停止。下载的源码 ZIP 没有 Git 元数据，可省略 --strict-git。

## 新版本

1. 只在公开仓修改交付内容。新 Python 模块放在 SOURCE/bemarkdown 及其子包中。确保模块路径、第三方依赖、许可证和再分发许可正确。禁止放入私有资料、账号、权重或本机环境。
2. 变更核心时更新 `SOURCE/bemarkdown/__init__.py` 的版本。同步设置宿主 `TOOLS/education_mcp/server.py` 的版本及发行说明。逐件检查并暂存拟公开的文件，包含新增模块和测试。
3. 运行 `python -B scripts/refresh_release.py --release mcp-vX.Y.Z`。该命令仅供维护者更新受审工作树。检查生成的 wheel、RECORD、嵌套清单和根清单，再暂存这些变动并复查 Git 差异。若加入新文件但忘记纳入 Git，严格校验会拦截。
4. 执行上述复建与验收，确认从空的输出目录重复生成的核心摘要一致。构建会检查函数内部的导入、相对引用与字面量动态导入。外部包按声明核对，torch、transformers 属于可选本地推理后端。新增动态加载方式需显式扩充校验和隔离用例。
5. 主分支提交自动构建和测试，不自动发布。发布人员核对版本及提交后，手动运行 API-first MCP，选择 main、启用 publish_release，并填写经审核的完整 expected_commit。任务验收成功后，将这个作业测试过的四个原件传给发行作业，签注版本标签，核对草稿回读内容后再发布。
6. 发布后匿名下载，核对标签、提交、安装包、核心和校验文件。下载中断时先核对已有标签和草稿的附件，只补缺失项，不覆盖旧版本。
