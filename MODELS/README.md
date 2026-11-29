# Bring your own models
No model weights are bundled. See ../docs/MODELS.md and each upstream license.

## 校验下载本机使用的模型

运行 python scripts/setup_models.py --list 查看模型名称、上游和固定版本。运行 python scripts/setup_models.py PP-DocLayoutV3 下载一个模型，或使用 all。安装器校验文件大小和 SHA-256，并跳过已通过核验的文件。也可用 --destination 指定单独的模型目录。根据所选推理服务加载对应模型，再在 API 配置里设置地址。权重由上游提供，模型运行环境由对应推理服务安装。
