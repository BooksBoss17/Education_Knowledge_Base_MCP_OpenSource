---
name: ppt-import
description: 把用户指定的 PPT 或 PPTX 单份或批量导入教育知识库。用可页直转 HTMLPPT 和离线 HTML，只检查成品的文字位置与 OMML 公式，逐份通过即入库，保留原件备份和检索交接。
---

# PPT 导入

沿用[导入调度](../education-import-orchestrator/SKILL.md)的工作区确认、任务登记、视觉验证和收尾。批量导入按用户选定目录逐份处理，跳过 Office 锁文件。只要求测试时用隔离工作区，只要求预览时在发布前停止。

## 直接转换

在[脚本所在目录](scripts/archive_ppt.py)运行以下命令。ROOT 取自 `knowledge_workspace(inspect)`，FILE 为原件路径。含空格的路径要作为单个参数传入。

```powershell
python -B -X utf8 archive_ppt.py --workspace "ROOT" convert --source "FILE"
```

脚本按原件 SHA-256 登记来源。优先使用知识库随附的可页插件原生转换，直接生成可编辑 HTMLPPT 和同内容的离线 HTML，无需安装 WPS 或可页桌面版。需要指定桌面版时传 `--keye "可页安装目录"` 或设置 `EKB_KEYE_HOME`。旧宿主没有插件转换入口时沿用桌面版登记。保留返回的 `job`、`check_id` 和两份成品路径。中断后重跑同一命令会复用已有输出，缺失的 HTML 会从同批 HTMLPPT 补齐。

## 仅检查两份成品

- 打开返回的 HTMLPPT 和 HTML，逐页看文字有无错位、跳行、遮挡、重叠或被裁掉。HTMLPPT 可用可页打开，未安装桌面版时可在隔离目录中以浏览器打开同一文件的 .html 副本。HTML 用浏览器离线打开。分步出现的文字只查看判断其位置所需的画面。每批最多 4 张，及时记录已查看的页号。
- 脚本分别检查两份文件的 OMML 命名空间、结构、分子分母和公式标记。结合成品中可见的公式检查有无遗漏的公式对象、裸露代码或排版异常。无公式的页面可以直接通过公式项。
- 跳过原 PPT 对照和 WPS 转 PDF。原页参考图、原稿页数、备注、动画顺序、音视频和外链均无需另行审查。转换说明中的动画替代或媒体提示本身不阻止发布。

发现文字错位或公式问题时，记录成品页号及对象，在可页中修正，导出同一修订的两种格式。用 `bind --job JOB --deck ID --revision N` 取得修订目录，放入修正版双文件后运行 `audit --job JOB --deck ID --revision N`。重查受影响页，依据新的 `check_id` 发布。命令前缀同上。需要保留旧批次时，转换、核验和发布沿用相同的 `--attempt NAME`。未解决的文件留在暂存区，继续其他文件。

## 通过后立即入库

对已授权入库的每一份，Agent 完成两份成品的检查后马上运行下列命令，代入该份返回的值。无需另请用户审批或填写逐页放映记录。

```powershell
python -B -X utf8 archive_ppt.py --workspace "ROOT" publish --job JOB --checked CHECK_ID
```

可页中修订的文稿在发布时同时传入 `--deck ID --revision N`。发布时复核来源指纹、双文件一致性和 OMML。发布结果包含 `KNOWLEDGE_BASE/PPT` 下的两份文件及清单、`Original_Backup/PPT` 下的原件备份和来源登记。重试核对同一回执。

单份核对回执中的 `index_handoff`。批量发布可在本批脚本进程设置 `EKB_DEFER_INDEX=1`，每份通过随即入库，批末对 `slides` 调用一次 `knowledge_index(action=sync, target=both)`。遇到 `needs_sync` 同样只补索引。使用 status 核实词法、语义索引的实际状态。

## 原件阅读与预览交接

复用已通过的两份可页成品。登记 HTML 的阅读入口、修订、页 ID 与来源摘要，保留 HTMLPPT 工作稿，切勿再套一轮 Word 或 PDF 转换。工作稿和放映稿任一缺失，回到原交付核对。

分别记录资料发布、索引就绪、预览状态和内容审核。检查 preview_handoff 以及 behtml_status。若显示 pending、failed 或 needs_reconcile，保留成功部分，核对原件版本后只补对应预览，不重发 OCR 或重建索引。未审批的临时稿不能出现在正式目录。
