# 第三方组件与素材

可页组件资源使用 Three.js 0.160.0（含 OrbitControls 和 GLTFLoader）、Apache ECharts 6.0.0、D3.js 7.9.0、Matter.js 0.20.0。资源解压使用 fflate 0.8.2。参见资源目录内的 `THIRD_PARTY_NOTICES.txt`。脚本按离线单文件要求打包、压缩、适配全局对象或提取所需解压函数，相应许可文本随各自的脚本保留。资源版本与摘要见 resource_manifest.json。

可页 项目自有代码使用 [GNU Affero General Public License v3.0 only](LICENSE)。以下组件和数据各自适用上游条款。

| 组件 | 版本及来源 | 发行方式 |
| --- | --- | --- |
| Natural Earth | [1:110m 陆地轮廓，公有领域](https://www.naturalearthdata.com/about/terms-of-use/) | 用于地球示例和预览。 |

WPS 演示、Chrome、Edge 和 Agent 客户端由使用者安装。其使用及许可适用各自供应方的条款。

字族来源和授权见下文，以及 [字体清单](ui/fonts/open-fonts.json)。

插件包含 mathtypejx 的 MTEF 读取模块，许可见 keye_mtef/LICENSE。Python、olefile 和 lxml 使用教育 MCP 的运行环境，参见该环境的发行元数据。[MTEF 读取器](https://github.com/a917470154/mathtypejx/tree/7d90e7274c85cf56ac28d4d15e593044693d7e70) · [olefile](https://pypi.org/project/olefile/) · [lxml](https://pypi.org/project/lxml/)

## 文稿内嵌字体

可页使用 [mtx-decompressor 1.9.0](https://github.com/ChristopherVR/mtx-decompressor/tree/bb0e738720f36828aedb14c26667bdde0740355c) 解读原稿所带的 EOT 字体。该组件按 Mozilla Public License 2.0 提供。原始发行模块未经修改，来源、版本及校验值保存在 [provenance.json](ui/vendor/mtx-decompressor/provenance.json)。可查阅[许可全文](ui/vendor/mtx-decompressor/LICENSE)和上方链接中的对应版本源码。

组件与文稿中的字体分别适用各自许可。可页不在安装包中分发用户的字体。新版 PPT 导入映射到随包开放字族；旧 HTMLPPT 中已有的 EOT 仍可按文稿临时加载，不安装到系统。

## 随包字族与网页子集

安装包提供以下原始字体文件。各字体独立采用 SIL Open Font License 1.1。完整版权、保留名称与许可条件随每个字族提供，见 ui/fonts 下的对应 OFL 文本。文件来源、版本提交和摘要见同目录 open-fonts.json。字体的许可与可页程序的 AGPL 许可分别适用。

- [Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc) 与 [Noto Serif SC](https://github.com/google/fonts/tree/main/ofl/notoserifsc)，保留 Adobe、Google 及相关权利人原声明。
- [霞鹜文楷](https://github.com/lxgw/LxgwWenKai)，Copyright 2021–2026 LXGW，Copyright 2020 The Klee Project Authors。仅对浏览器内显示的字形按随附许可的额外授权做子集化，不将子集制成可安装的桌面字体。
- [马善政毛笔楷书](https://github.com/google/fonts/tree/main/ofl/mashanzheng)，Copyright 2018 The MaShanZheng Project Authors。
- [Carlito](https://github.com/google/fonts/tree/main/ofl/carlito)，Copyright 2013 The Carlito Project Authors。原始字形按样式使用。
- [Comic Neue](https://github.com/google/fonts/tree/main/ofl/comicneue)，Copyright 2014 The Comic Neue Project Authors。
- [STIX Two Math](https://github.com/google/fonts/tree/main/ofl/stixtwomath)，Copyright 2001–2021 The STIX Fonts Project Authors。公式字库和数学排版表按原样保留。

[uharfbuzz 0.57.0](https://github.com/harfbuzz/uharfbuzz) 使用 Apache-2.0，通过完整模式依赖安装，[许可](https://github.com/harfbuzz/uharfbuzz/blob/0.57.0/LICENSE) 随 Python 包提供。其所带 [HarfBuzz 15.0.0](https://github.com/harfbuzz/harfbuzz/blob/15.0.0/COPYING) 的许可与版权说明位于 ui/fonts/HarfBuzz-LICENSE.txt。仅对已核对摘要的内置字库裁剪，离线网页无需外部字体服务。
