# BeHTML 本机版式渲染

宿主通过四个函数调用本组件。文档来源和发布权限由宿主先核准。只用可信本地运行时，禁止把用户上传路径用作排版程序目录。

| 用途 | 运行组件 | 本机验证版本 | 许可与随包说明 |
| --- | --- | --- | --- |
| PDF 解析与单页渲染 | PyMuPDF / MuPDF | 1.27.2.3 | 发行元数据标注 GNU AGPL v3 或 Artifex 商业许可，按宿主已有授权和发行范围使用。见 [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)。 |
| DOCX 关系与 XML 清理 | lxml | 6.1.2 | BSD-3-Clause，保留运行时 `lxml-*.dist-info/licenses/{LICENSE.txt,LICENSES.txt}` 所列第三方通知。 |
| DOCX 受限 PNG 兼容检查 | Pillow | 12.3.0 | MIT-CMU，沿用既有运行时的 `pillow-*.dist-info/licenses/LICENSE`。仅在缺失 ZIP CRC 的 PNG 数据结构与内容均满足特殊条件时调用，缺少组件则该分支拒绝。 |
| 旧 DOC 容器检查 | olefile | 0.47 | BSD，保留运行时 `olefile-*.dist-info/LICENSE.txt`。 |
| Word 转固定版式 | LibreOffice x64 | 26.8.3.1 | 独立安装，MPL 2.0 及第三方条款。保留原安装的 license.txt、LICENSE.html、NOTICE 和组件声明。见 [LibreOffice 许可](https://www.libreoffice.org/about-us/licenses/)。 |
| 管理进程及文件 | Python 标准库，Windows Job API | Python 3.11.18 x64 | 沿用宿主运行时，不另带解释器。 |

本目录只有引擎源码与使用说明。二进制、字体、许可证原文随各自既有运行组件管理。公开发行前须单独核对发行方式、源代码提供义务及第三方再分发条件。

## 运行

- 使用宿主选择的 Python 运行，保留整个 rendering 包及下划线开头的模块。子进程使用相同解释器和 `-IB -X utf8`。支持在 Windows 10/11 上用短的本机固定磁盘临时目录，建议 TMP 和 TEMP 路径不超过 100 个字符。
- 设置 `EKB_BEHTML_SOFFICE` 为可信安装目录下的 `program/soffice.exe` 绝对路径。未设置时仅查标准 Program Files 目录。显式设置错误时不回退。WPS 未启用。
- `probe()` 返回发现的组件、版式引擎与系统字体目录指纹，不启动 Office。指纹用于识别配置变化，不证明所有字形都可用。
- `render_word(source, output, *, engine="auto", timeout=180)` 仅接受 .doc 或 .docx，输出目录须已存在，目标必须是新的 .pdf。可明确选择 `libreoffice`。返回 engine、pages、warnings、来源与排版策略摘要和本次 Job 峰值提交字节数。
- `pdf_info(source)` 返回物理页数和提醒。`pdf_page(source, page, *, scale=1.5)` 只渲染从 1 开始的指定物理页，旋转按原页，缩放以每 PDF 点的像素数表示，超过尺寸限制时等比降低。PDF 支持独立于 Office。
- `RenderError.code` 为稳定原因码。遇到无程序、活动内容、加密、页数异常或资源限制时保留原件，由宿主显示待核或失败。单页上限为 5000 像素边长和 1200 万像素，文档最多 10000 页。Word 输入 256 MiB、PDF 输入 1 GiB、Job 总提交上限默认 2 GiB。仅显式的大文档重试可使用 6 GiB，上层管理器先预留 7 GiB 提交与 6 GiB 物理内存额度。临时目录按约 250 毫秒周期检查 2 GiB 限制，不能等同文件系统硬配额。
- 独立 Job 管理进程及超时。文档只用本地副本，禁宏和更新，去除外部关系及活动载荷。旧 DOC 遇到不能安全拆分的嵌入对象、链接或宏时拒绝。原生数学公式与 OLE 嵌入公式不同，后者只保留已有静态预览。渲染进程没有额外的操作系统网络或文件系统沙箱，处理不可信输入时须由部署层提供相应隔离。

## DOCX 图片 ZIP CRC 提醒

普通读取始终先核对 ZIP 校验值。仅限正文实际引用的 word/media/imageN.png，存储方式为 STORED，标志为 2056，中央目录校验值为零，且能独立核对 ZIP 布局、数据描述符、PNG 所有分块、压缩流、像素尺寸与完整解码。若有非零校验值则必须相符。重建仅发生在进程隔离目录的临时副本，完成后标准库再次逐项回读，原图字节不变。警告意味着原件的 ZIP 元数据不完整，无法据此证明图像与作者最初的版本一致。若版式有疑问请回到原稿复核。

## 原生数学公式

BeHTML 排版器 1.0.3 在临时 Word 副本中处理部分原生 OMML 与本机 Writer 之间的兼容差异。只处理受支持的数学运行、单边算符、相邻比较符号、空白公式阵列和特定的左下标结构。排版边界使用临时 Word Joiner，数学运行保留原字符，原件、图片和正文不重写。保留纯文本、显式普通字形和动态域边界。旧 MathType 域可能没有可用静态图，存在异常字形时请按提示回看原件。异常检测只作提醒，不能认证公式含义。
