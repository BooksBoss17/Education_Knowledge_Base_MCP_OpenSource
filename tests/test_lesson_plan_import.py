"""Private lesson files are not needed for these publication contract tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from xml.sax.saxutils import escape

SCRIPTS = Path(__file__).resolve().parents[1] / "SKILLS/lesson-plan-import/scripts"
sys.path.insert(0, str(SCRIPTS))
from import_lesson import process, index, sha


def docx(path, student="观察并记录。", extra=""):
    def cell(s):
        return "<w:tc><w:p><w:r><w:t>" + escape(s) + "</w:t></w:r></w:p></w:tc>"

    def row(*cells):
        return "<w:tr>" + "".join(cell(s) for s in cells) + "</w:tr>"

    rows = (
        row("课题", "2.2 样课")
        + row("教学过程")
        + row("教学步骤", "学生活动", "用时", "教师活动", "设计意图")
        + row("探究", student, "", "提出问题。", "联系实际。")
        + row("板书设计")
        + row("实验条件")
    )
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:tbl>'
        + rows
        + "</w:tbl>"
        + extra
        + "</w:body></w:document>"
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", body)


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.path = self.workspace / "2.2.1 fixture.docx"
        docx(self.path)

    def preview(self, edits=None):
        result = process(self.path, self.workspace, edits_path=edits)
        self.package = Path(result["preview"])
        self.m = json.loads((self.package / "manifest.json").read_bytes())
        return result["preview_sha256"]

    def review(self, token):
        data = {
            "preview_sha256": token,
            "unresolved": [],
            "notes": {
                key: "Synthetic source compared at " + key
                for key in self.m["required_review"]
            },
        }
        p = self.workspace / "review.json"
        p.write_text(json.dumps(data), "utf8")
        return p

    def test_full_lesson_and_owner_columns(self):
        self.preview()
        self.assertEqual(len(self.m["stages"]), 1)
        text = (self.package / "教案.md").read_text("utf8")
        for content in (
            "**教师活动**\n\n提出问题。",
            "**学生活动**\n\n观察并记录。",
            "**设计意图**\n\n联系实际。",
            "**用时**",
            '<a id="stage-01"></a>',
            "实验条件",
        ):
            self.assertIn(content, text)
        self.assertIn("chapter-discrepancy", self.m["required_review"])

    def test_publish_twice_and_same_title_different_source(self):
        token = self.preview()
        review = self.review(token)
        result = process(self.path, self.workspace, review)
        same = process(self.path, self.workspace, review)
        self.assertEqual(result, same)
        self.assertEqual(sha(Path(result["original_backup"])), sha(self.path))
        docx(self.path, "另一份设计")
        token = self.preview()
        other = process(self.path, self.workspace, self.review(token))
        self.assertNotEqual(result["published"], other["published"])
        self.assertEqual(len(index(self.workspace)), 2)

    def test_changed_draft_and_source_refused(self):
        token = self.preview()
        review = self.review(token)
        (self.package / "教案.md").write_text("modified", "utf8")
        with self.assertRaisesRegex(ValueError, "current preview"):
            process(self.path, self.workspace, review)
        docx(self.path, "new")
        self.preview()
        with self.assertRaisesRegex(ValueError, "different preview"):
            process(self.path, self.workspace, review)

    def test_partial_review_and_unresolved_refused(self):
        token = self.preview()
        review = self.review(token)
        data = json.loads(review.read_bytes())
        data["unresolved"] = ["stage assignment"]
        review.write_text(json.dumps(data), "utf8")
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            process(self.path, self.workspace, review)
        data["unresolved"] = []
        data["notes"].pop("chapter-discrepancy")
        review.write_text(json.dumps(data), "utf8")
        with self.assertRaisesRegex(ValueError, "every source"):
            process(self.path, self.workspace, review)
        self.assertEqual(index(self.workspace), [])

    def test_source_bound_correction_and_new_preview(self):
        first = self.preview()
        changes = self.workspace / "edits.json"
        changes.write_text(
            json.dumps(
                {
                    "source_sha256": sha(self.path),
                    "paragraphs": {
                        "t1-r4-c2-p1": {
                            "old": "观察并记录。",
                            "new": "观察并记录（校订）。",
                            "reason": "测试原文校订",
                        }
                    },
                }
            ),
            "utf8",
        )
        updated = self.preview(changes)
        self.assertNotEqual(first, updated)
        self.assertIn(
            "观察并记录（校订）。", (self.package / "教案.md").read_text("utf8")
        )
        annotation = next(
            v for v in self.m["paragraphs"] if v["anchor"] == "t1-r4-c2-p1"
        )
        self.assertEqual(annotation["original_markdown"], "观察并记录。")
        with self.assertRaisesRegex(ValueError, "different preview"):
            process(self.path, self.workspace, self.review(first), changes)
        self.assertTrue(
            Path(
                process(self.path, self.workspace, self.review(updated), changes)[
                    "published"
                ]
            ).is_dir()
        )

    def test_existing_corruption_never_overwritten(self):
        token = self.preview()
        review = self.review(token)
        result = process(self.path, self.workspace, review)
        (Path(result["published"]) / "教案.md").write_text("user-edited", "utf8")
        with self.assertRaisesRegex(ValueError, "Existing lesson"):
            process(self.path, self.workspace, review)
        self.assertEqual(
            (Path(result["published"]) / "教案.md").read_text("utf8"), "user-edited"
        )

    def test_unsupported_inline_fails_before_publish(self):
        docx(self.path, extra="<w:p><w:r><w:object/></w:r></w:p>")
        with self.assertRaisesRegex(ValueError, "unsupported inline"):
            self.preview()
        self.assertEqual(index(self.workspace), [])


if __name__ == "__main__":
    unittest.main()
