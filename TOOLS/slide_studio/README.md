# 可页 1.6.7

项目作者（GitHub 账号）：[BooksBoss17](https://github.com/BooksBoss17)

可页是通用的 Agent 幻灯片编辑器。知识库插件提供 14 项 `studio_*` 工具。已接入教育 MCP 的会话可直接调用。桌面与插件默认共用当前 Windows 用户的可页资料库，使用自定义库时两端应设置相同的 `CLASSPAGE_STUDIO_HOME`。

- `studio_import` 接受允许目录内的 HTML、HTMLPPT 和已有的演示文稿输入。自包含 HTML 保留为一张网页幻灯片，`studio_inspect` 返回的 `webPage` 标识整页内容。外置脚本、图片等资源请先内嵌到 HTML。可页格式的文件会还原页序、可编辑对象、公式与笔迹。
- `studio_export` 指定幻灯片 ID 与工作区内已存在的输出目录。省略 `format` 时生成浏览器可播放的单文件 `.html`。传入 `"format": "htmlppt"` 可生成供可页默认打开的单文件 `.htmlppt`。目标文件存在且内容不同时请选择其他目录。
- 在桌面编辑器选择“连接模型 → 连接 Agent 软件”，在所选会话调用 `studio_session_pair`。后续用同一凭据调用 `studio_session_receive`、`studio_session_ack` 和 `studio_session_reply`。接收最长等待 45 秒，超时后可再次接收。凭据仅由配对会话保存。已绑定的会话继续使用原凭据。
- WPS 演示文稿导入依赖本机 WPS，快照及原创页打包依赖 Edge 或 Chrome。桌面端的拖放、放映工具栏及另存为可通过 Windows 安装包使用。

[可页源码及 Windows 安装程序](https://github.com/BooksBoss17/Keye)

制作整稿时从 studio_create 返回的 authoring 开始；对已有文稿使用 studio_catalog(section="authoring", id=文稿ID)。读取实际画布后规划内容、构建 HTML 场景并绑定动作。当前页和自定义场景留言保持页面范围，整稿留言可通过原回执原子提交多页修改。

展示公式必须使用 OMML。原生 formula 使用 omml 字段，分式采用 m:f、m:num 和 m:den；完整对象见 studio_catalog(section="authoring") 的 formulaExample。自定义场景支持 application/omml+xml 和 window.studioFormula。

互动网页缓存保存在本机文稿库。已绑定桌面会话的通知由可页安装版和相应宿主提供；本适配器负责读写、收件、回执和导出。

普通框选交接选中的对象，划区识别交接页面和矩形坐标。

导出的幻灯片在放映时可从擦除设置向左滑到底清除当前页笔迹。

放映快捷键：← 上一步，→ 下一步，↑ 上一页，↓ 下一页。上下键从目标页开头播放。

导入 PPTX 时可保留窥入、擦除、飞入和缓慢进入等效果的原稿参数，并保留支持的缩放倍率、不透明度与组合匹配信息。
