# 教案成品和审阅输入

知识库成品位置为 `KNOWLEDGE_BASE/LESSON_PLANS/<正文课题>--<来源哈希前16位>/`。每份成品含 `教案.md`、`assets/` 和 `manifest.json`。原件位于 `Original_Backup/LESSON_PLANS/<完整SHA256>/<原文件名>`。同一内容的不同文件名如产生来源信息冲突，先查已发布清单，不另行复制或覆盖。

Markdown 保存一份整课，过程环节用 `#stage-01` 等片段地址引用。图片为逐次出现的可见图，源部件名、关系 ID、原图哈希、裁切坐标和输出哈希可从 images 回溯。formulas 保存自动转换的 LaTeX 和原公式 XML 摘要；修订过的段落另存原转录、修订文和原因。来源位置用 Word 结构，页边信息记录于 page_margins。

**preview** 返回临时成品路径与 preview_sha256。manifest 中的 required_review 给出该文件的完整审阅范围，notes 必须逐项对应。下例只示意键值形式，实际复制本份清单的全部键并填写观察结果。

~~~json
{
  "preview_sha256": "<本次预览的完整哈希>",
  "notes": {
    "t1-r13": "<该环节两栏、公式或图片的实际原文核查结果>"
  },
  "unresolved": []
}
~~~

**edits.json** 绑定来源和原转录，old 须与 manifest 里该段的原 Markdown 完全一致。new 是核对原件后的整段 Markdown，保留原有图号和引用顺序。修订后重新核对公式和同一行师生活动，另存本次预览凭证。

~~~json
{
  "source_sha256": "<原件SHA256>",
  "paragraphs": {
    "t1-r13-c2-p3": {"old":"<原转录>","new":"<回源核定的新转录>","reason":"<原件位置与依据>"}
  }
}
~~~

已发布文件若有不同内容或审阅凭证，脚本会报告冲突，留待明确的修订任务处理。重复提交相同原件、修订和审阅凭证可直接验证已有成品。
