---
name: ppt-import
description: 用可页把教学 PPT 或 PPTX 还原为可再编辑的 HTMLPPT，同时导出可离线放映的 HTML，按原件归档到教育知识库。适用于单份课件及目录批量入库。
---

# PPT 课件入库

交付原 PPT/PPTX 的原样备份、一份可用可页重新打开的 `.htmlppt`、一份能直接用浏览器放映的 `.html`，以及来源、修订号和逐页审查清单。以原课件的教学内容、版式和演示顺序为依据；保留可编辑对象、原图、公式外观、音视频和动画的实际可恢复部分。

## 登记与可页导入

沿用 [主调度](../education-import-orchestrator/SKILL.md) 的工作区、运行身份、视觉验证及收尾流程。使用 `knowledge_workspace(inspect)` 返回的业务根。开发测试选隔离知识库。批量任务先列出用户选定目录中真实的 `.ppt`、`.pptx`，跳过 Office 锁文件；记录各份来源路径及处理结果。同名文件按内容指纹区分，某一份打不开时保留断点，继续其余来源。

以下命令中的脚本均为本 Skill 自带的 [archive_ppt.py](scripts/archive_ppt.py)，要求 Python 3.11+。在该脚本所在目录执行，或使用脚本绝对路径；占位符用本次工具实际返回值替换。路径作为单个参数传递。

1. `python -X utf8 archive_ppt.py --workspace ROOT prepare --source FILE`。脚本把原件校验复制到业务暂存区，返回来源 SHA256（下称 JOB）、可页可读的绝对路径及已有绑定。云盘文件需可完整读取；记录实际错误和原位置。取得授权的还原测试只操作副本。
2. 已有绑定先用 `studio_inspect(id)` 找回原稿。有待修对象在该稿上继续。新原件用 `studio_import(path=prepare返回的source)`，立即保存返回的 ID，再用 `studio_inspect` 取实际页序、画布和 revision。导入依赖本机 WPS 演示。中途断连先查原调用、文稿库和任务断点，避免仅按同名文稿认领。
3. `python -X utf8 archive_ppt.py --workspace ROOT bind --job JOB --deck ID --revision N`。它记录来源与文稿的绑定，并返回该修订专用的导出目录。若已核实原稿无法续用，重新导入已核验的同一副本，bind 时以 --previous-deck 指明既有 ID；原绑定与旧修订仍可追溯。原件变更产生新的 JOB。课堂文件原名与保存位置可从最终清单回溯。

## 逐页尽力还原

先检查原件页数、隐藏页、讲者备注、图片、图表、公式、媒体与点击顺序。PPTX 的 `source_record` 给出按演示顺序读取的原页部件、正文备注、隐藏标记、媒体和外链线索。旧 PPT 由 WPS 打开原件读页数并检查上述内容。以 `studio_snapshot(id, slide, reference=true)` 对照 `studio_snapshot(id, slide)` 和必要的 `step`，每批最多 4 张原图；把页号和结论及时落盘。参考快照是静态原页，原放映行为还需按 WPS 原件核对。

- 对照文字与换行、题干与选项、公式上下标、矢量箭头、图例、遮盖、透明层和母版。检查逐步出现的答案是否提前曝光；表面相似的静态末帧不足以证明动画顺序一致。
- 发现可修复差异，查 `studio_inspect(id,slide)` 的对象、顺序与动作；用 `studio_edit` 基于当前修订只修受影响项。能恢复的讲者备注写入页面 `notes`；核对原备注为空的页；将导入时自动拼接的对象文字摘录从讲者备注中清除，保留确有来源的备注与明确标记的补充说明。公式用可页可表达的原生 OMML，缺少结构时保留有依据的原外观并记录可编辑性。保留采用原貌图层的复杂对象及可编辑的其他对象。针对确实无法可靠复原的静态局部，可复用原页参考图的准确区域；整页回退限原本静态或明确接受的降级。保留原件，登记受影响页、对象和原因。
- 对有媒体或交互的页，断网检查实际播放、操作、回退或重播，确认声音、画面、时序能核查到的范围。逐项核查外链、隐藏页、特殊触发器、播放书签、第三方插件、旧 PPT 的媒体封面。保留能够恢复的功能。发现隐藏页在 HTML 中会露出、答案时序错误或缺失关键教学内容时先修复；影响教学使用而未解决的页保持待核，整份保存为草稿。
- 对原放映中确有教学作用而 WPS 映射不完整的过程，按源文件核对对象、轨迹、起止状态和触发先后。使用可页的原生动画，或在原对象区域创建带具名动作的自包含组件，接入原点击组并验证回退和重播。外链视频先在本次获准的素材目录查找并核对身份；找不到时保留链接对象的外观和源文件名，在备注与逐页限制中说明，不能用主题近似的视频替代。
- 在完成审查的修订上再次 `bind` 获取对应目录。调用两次 `studio_export(id,directory,format)`，格式分别为 `htmlppt`、`html`，两次导出之间保持同一修订并读回确认。同一修订因中断留下半个文件、或须用另一版播放器重新导出时，在 bind、audit 和 publish 使用相同的新 --attempt 名，保留上次暂存。先用可页重新打开 HTMLPPT，在独立测试稿核对页序和可编辑对象；用浏览器离线打开 HTML，检查所有页面、重要点击步骤、媒体及交互。通过已验证状态复用已完成部分，记录实际范围。

## 核验与归档

运行 `python -X utf8 archive_ppt.py --workspace ROOT audit --job JOB --deck ID --revision N`。查看 `audit.json` 中逐页对象、动作、媒体计数及可页导入提示。PPTX 另读 `source-comparison.json`，逐页核对原动画的目标与触发顺序、外链、OLE、隐藏页、讲者备注匹配情况及媒体线索；匹配结果只覆盖列出的字段。源页与还原结果有差异时，先核实是否确实损失；媒体控件、抗锯齿和屏幕分辨率也会引起像素差异。

将返回的 `review-template.json` 复制成 `review.json`，保留原样的 `binding`，按页写入实际的 `visual`（原页与还原画面的具体观察）、`playback`（实播步骤或该静态页的翻页情况）、`status` 和 `limits`。已核准的页记 `verified`；清楚说明且符合本次交付范围的非关键差异记 `limited`，逐项写明限制；重大未决记 `pending`。旧 PPT 另填原件实查的 `source_slide_count`。变更后导出到新修订目录，重核受影响页并绑定新导出。仅测试或预览时交付暂存结果并停止。

获准入库且全稿可交付时运行 `python -X utf8 archive_ppt.py --workspace ROOT publish --job JOB --deck ID --revision N --review REVIEW_JSON`。成品在 `KNOWLEDGE_BASE/PPT` 下按来源与版本保存，原件在 `Original_Backup/PPT` 下按 SHA 保存。清单的 `backup_origins` 指向该备份旁的私有来源位置记录。报告两个可打开文件、原件备份、页数、可编辑性及局部限制；重试时核对同一回执。

## 索引交接

发布回执的 `index_handoff` 对应 slides。单份发布会登记并异步刷新；批量发布可在发布脚本进程设置 EKB_DEFER_INDEX=1，由主调度在小批结束时按涉及类别调用一次 `knowledge_index(action=sync, target=both)`。出现 needs_sync 时保留发布回执，用同一维护入口对账。用 status 分别核对资料、词法与语义就绪状态。
