# 第三方组件与素材

可页组件资源使用 Three.js 0.160.0（含 OrbitControls 和 GLTFLoader）、Apache ECharts 6.0.0、D3.js 7.9.0、Matter.js 0.20.0。资源解压使用 fflate 0.8.2。参见资源目录内的 `THIRD_PARTY_NOTICES.txt`。脚本按离线单文件要求打包、压缩、适配全局对象或提取所需解压函数，相应许可文本随各自的脚本保留。资源版本与摘要见 resource_manifest.json。

可页 项目自有代码使用 [GNU Affero General Public License v3.0 only](LICENSE)。以下组件和数据各自适用上游条款。

| 组件 | 版本及来源 | 发行方式 |
| --- | --- | --- |
| Natural Earth | [1:110m 陆地轮廓，公有领域](https://www.naturalearthdata.com/about/terms-of-use/) | 用于地球示例和预览。 |

WPS 演示、Chrome、Edge 和 Agent 客户端由使用者安装。其使用及许可适用各自供应方的条款。

中文备用字库采用 Noto Sans SC 和 Noto Serif SC。字体文件和对应的 SIL Open Font License 随软件置于 `ui/fonts`。导出文件内嵌字库时一并携带许可。[字体来源](https://github.com/google/fonts/tree/main/ofl)

插件包含 mathtypejx 的 MTEF 读取模块，许可见 keye_mtef/LICENSE。Python、olefile 和 lxml 使用教育 MCP 的运行环境，参见该环境的发行元数据。[MTEF 读取器](https://github.com/a917470154/mathtypejx/tree/7d90e7274c85cf56ac28d4d15e593044693d7e70) · [olefile](https://pypi.org/project/olefile/) · [lxml](https://pypi.org/project/lxml/)

## 文稿内嵌字体

可页使用 [mtx-decompressor 1.9.0](https://github.com/ChristopherVR/mtx-decompressor/tree/bb0e738720f36828aedb14c26667bdde0740355c) 解读原稿所带的 EOT 字体。该组件按 Mozilla Public License 2.0 提供。原始发行模块未经修改，来源、版本及校验值保存在 [provenance.json](ui/vendor/mtx-decompressor/provenance.json)。可查阅[许可全文](ui/vendor/mtx-decompressor/LICENSE)和上方链接中的对应版本源码。

组件与文稿中的字体分别适用各自许可。可页不在安装包中分发用户的字体。原件中可读取且具备可编辑嵌入标志的字形保留在对应文稿内，浏览器仅按文稿临时加载，不在系统安装。
