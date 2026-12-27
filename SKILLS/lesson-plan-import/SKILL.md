---
name: lesson-plan-import
description: 将已有教师教案、教学设计中的完整授课方案整理为可溯源的 Markdown，预览、审阅并按原件独立归档。适用于明确要求导入或预览教案的任务，尤其是 DOCX 中并列教师活动、学生活动的表格。
---

# 完整教案导入

先确认输入原件、目标工作区和本轮授权阶段。按主调度约定登记或复用 task_run_id，查原件 SHA-256、已完成包和发布收据。只要求讨论、查看或开发测试时使用开发暂存或隔离库。生成新教案、拆题、制作课件分别走对应任务。

1. **定位内容。** 以实际课题和教学过程识别教案。保留原件顺序，目标、课标、重难点、方法、教具、活动、板书、反思、练习等按出现情况保留。原文空项保留其归属。教师活动中的实验、例题和提问完整留在该环节。课时、用时、出处、教材对应只据原文明示。文件名与正文编号冲突时并列保留，在审阅记录写明依据。
2. **预览。** 使用已安装 BeMarkdown 的 Python（3.11+、lxml、Pillow）；在本 Skill 目录运行下方命令。原生 DOCX 路线用 BeMarkdown 解析 OMML 并提取 Word 图片的可见外观。每个教学环节带稳定的 Markdown 锚点。支持课题表、教学环节/教学步骤/教学流程列头及自定义活动列。材料缺少这些结构、含复杂域、嵌套表、扫描 PDF 或旧 DOC 时，登记具体阻碍，保留原件，复用已有 BeMarkdown 转录作辅助核对。该脚本首版仅发布其可完整定位的原生 DOCX。
3. **回源审阅。** 打开真正的原件或经验证的原件渲染，对照预览和 manifest 的 required_review。定位格式 t1-r13-c2-p3 表示表一、第十三行、第二个物理单元格、第三段。逐行核对正文、横纵合并、栏目归属、教师与学生配对、公式上下标、实验数据、图注和板书裁切。页眉页脚在清单中单列；原件保留其版式和标识图，页边含教学内容时先处理覆盖缺口。图片复核每批最多四张，保留结论。无法判清的项记入 unresolved。
4. **修订。** 对可回源确认的文字或公式，按[文件格式](references/FORMAT.md)写 edits.json，重新预览并审阅新指纹。原图发生位置保持可追溯。结构、图片或未支持内容仍不正确时停在预览。只对实际完成的核查填写逐项 notes。
5. **发布及回读。** 用户明确授权入库后提交与当前预览绑定的 review.json。按同一摘要比较原件备份、正文、图件和回执；原件哈希不同的同课题教案独立存放。使用 index 查课题和环节入口。汇报成功、未决、跳过、实际部署范围，按主调度约定收尾。

~~~text
python scripts/import_lesson.py preview --workspace WORKSPACE --source INPUT.docx
python scripts/import_lesson.py preview --workspace WORKSPACE --source INPUT.docx --edits edits.json
python scripts/import_lesson.py publish --workspace WORKSPACE --source INPUT.docx --review review.json
python scripts/import_lesson.py index --workspace WORKSPACE
~~~

预览使用过 edits.json 时，发布也传入完全相同的 --edits。发布操作会重新生成并比对整个预览。

在 Windows 上，从 MCP 安装根目录运行下列命令。工作区与原件传绝对路径。公开版先按仓库安装说明运行 scripts/setup.py，以生成解释器选择收据。

~~~powershell
$runtime = (Get-Content .local/runtime-selection.json -Raw -Encoding utf8 | ConvertFrom-Json).python
$python = Join-Path $PWD $runtime
& $python -B -X utf8 SKILLS/lesson-plan-import/scripts/import_lesson.py preview --workspace $workspace --source $source
~~~

客户端需要安装技能目录时，复制完整的 SKILLS/lesson-plan-import 和调度入口。通过安装收据选择解释器，并按实际 Skill 目录调整脚本路径。

## 索引交接

发布回执的 `index_handoff` 对应 lesson_plans。单份发布会登记并异步刷新；批量发布可在发布脚本进程设置 EKB_DEFER_INDEX=1，由主调度在小批结束时按涉及类别调用一次 `knowledge_index(action=sync, target=both)`。出现 needs_sync 时保留发布回执，用同一维护入口对账。用 status 分别核对资料、词法与语义就绪状态。

## 原件阅读与预览交接

原生 DOCX 的表格提取照常进行，教师阅读复用固定版式。保留表号、物理单元格和段落位置，特别核对跨页表格和板书。不得用 Word 推测页数替代原教案逐行核对。

分别记录资料发布、索引就绪、预览状态和内容审核。检查 preview_handoff 以及 behtml_status。若显示 pending、failed 或 needs_reconcile，保留成功部分，核对原件版本后只补对应预览，不重发 OCR 或重建索引。未审批的临时稿不能出现在正式目录。
