# 下载 BeMarkdown 推荐模型

Windows 连接包从 0.21.2 起在首次连接时自动下载和校验三款模型。重复连接和使用另一个宿主时会复用同一组文件。已通过校验时无需再执行以下命令。网络中断请重新执行原连接命令，详见[首次连接](../docs/FIRST_CONNECTION.md)。

## 手动准备模型

扫描试卷和教材时，建议先采用 PP-DocLayoutV3、Xiaomi-OCR-0 和 OvisOCR3。三款合计约 3.39 GiB。请在程序根目录使用 Python 3.11。第一条只列清单，第二条下载并校验。

```powershell
python scripts/setup_models.py bemarkdown --list
python scripts/setup_models.py bemarkdown
```

下载后请继续[配置推理服务并验证例页](../docs/MODELS.md)。请核对各模型的上游许可。模型可选，安装包不含权重。`all` 还会下载向量和语音模型。

## 校验下载本机使用的模型

运行 python scripts/setup_models.py --list 查看模型名称、上游和固定版本。运行 python scripts/setup_models.py PP-DocLayoutV3 下载一个模型，或使用 all。安装器校验文件大小和 SHA-256，并跳过已通过核验的文件。也可用 --destination 指定单独的模型目录。根据所选推理服务加载对应模型，再在 API 配置里设置地址。权重由上游提供，模型运行环境由对应推理服务安装。
