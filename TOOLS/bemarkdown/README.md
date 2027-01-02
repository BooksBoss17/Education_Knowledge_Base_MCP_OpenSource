# BeMarkdown public API-first tool

项目作者（GitHub 账号）：[BooksBoss17](https://github.com/BooksBoss17)

Core version 0.4.6+localapi.8.review.5. Use ../../README.md for public installation and endpoint configuration. This distribution does not contain the private offline dependency payload or any model weights. `install.py` forwards to the public installer. `convert.py` is the shared-manager entry; `python -m bemarkdown` is the direct core CLI.

## Python 接口

单图、PDF 与 Word 均通过 `bemarkdown.convert_document(source, output_root, api_config=...)` 提交。单图在原始像素上走视觉 API。旧的 `image_input.convert_raster_image` 需要已退役的 PDF 运行时及复核计划，在本发行版中会在开始处理之前抛出 `NotImplementedError`，不会修改已有复核文件。

底层 `pipeline.convert_docx` 默认关闭公式 OCR。直接指定 `formula_ocr="auto"` 时必须传入 `formula_ocr_adapter`，否则在创建输出前抛出 `ValueError`。日常使用的 `convert_document` 会为自动识别提供适配器。需要保留原生 Word 内容且不请求模型时，可显式使用 `formula_ocr="off"`。
