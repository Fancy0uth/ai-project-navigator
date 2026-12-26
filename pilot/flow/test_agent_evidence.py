import io
import subprocess
import tempfile
from datetime import date
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject as Name

from .agent_evidence import build_evidence
from .agent_files import MAX_XML, extract_text
from .agent_pdf import MAX_CONTENT, MAX_PAGES
from .core import Project, save_file
from .support_models import MonthlyReport, SupportRecord, SupportRequest


def office(parts):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for key, value in parts.items():
            archive.writestr(key, value)
    return data.getvalue()


def sample_pdf(*pages, encrypted=False):
    """Synthetic text pages and image-only pages. No real project documents."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            Name("/Type"): Name("/Font"),
            Name("/Subtype"): Name("/Type1"),
            Name("/BaseFont"): Name("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(300, 300)
        page[Name("/Resources")] = DictionaryObject({Name("/Font"): DictionaryObject({Name("/F1"): font})})
        content = DecodedStreamObject()
        if text is None:
            # A one-pixel raster image, no text layer.
            content.set_data(b"q 100 0 0 100 10 10 cm BI /W 1 /H 1 /BPC 8 /CS /G ID \x80 EI Q")
        else:
            content.set_data(b"BT /F1 12 Tf 10 10 Td (" + text + b") Tj ET")
        page[Name("/Contents")] = writer._add_object(content.flate_encode())
    if encrypted:
        writer.encrypt("synthetic-test-only")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@override_settings(PILOT_XIAOYA_USERNAME="xiaoya", PILOT_WENHUI_USERNAME="wenhui")
class TestAgentEvidence(TestCase):
    @classmethod
    def setUpTestData(cls):
        for key in ["xiaoya", "wenhui", "mentor", "student", "other"]:
            member = User.objects.create_user(username=key)
            member.groups.add(Group.objects.get_or_create(name="mentor" if key == "other" else key)[0])
            setattr(cls, key, member)
        cls.project = Project.objects.create(
            student=cls.student, mentor=cls.mentor, title="试点样本", stage="pre"
        )

    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))

    def attachment(self, name, data):
        return save_file(self.project, self.student, SimpleUploadedFile(name, data), name)

    def validate(self, kind, user, target):
        evidence = build_evidence(self.project, user, kind, target.pk)
        sources = {entry["id"]: entry["text"] for entry in evidence["sources"]}
        self.assertEqual(len(sources), len(evidence["sources"]))
        for row in evidence["checks"]:
            self.assertTrue(row["quote"])
            self.assertIn(row["quote"], sources[row["source"]])
        return evidence

    def venue(self, attachment=None):
        req = self.project.support_requests.create(
            category="venue",
            subject="教室",
            description="想借一间教室。",
            submitted_at=timezone.now(),
            status=SupportRequest.Status.SUBMITTED,
        )
        req.materials.create(number=1, attachment=self.attachment("obsolete.txt", "旧草稿不能读取".encode()))
        material = req.materials.create(number=2, attachment=attachment)
        req.records.create(actor=self.student, action=SupportRecord.Action.SUBMIT, material=material)
        return req

    def supplement(self, req, n, question, answer):
        previous = req.materials.get(number=n - 1)
        req.records.create(
            actor=self.wenhui, action=SupportRecord.Action.RETURN, material=previous, note=question
        )
        current = req.materials.create(number=n, note=answer)
        req.records.create(
            actor=self.student, action=SupportRecord.Action.SUPPLEMENT, material=current, note=answer
        )

    def test_venue_only_outstanding_and_revised_count(self):
        req = self.venue()
        self.supplement(
            req,
            3,
            "请补充日期、起止时间、人数和投影设备。",
            "4 月 17 日，14:00 至 16:00，共 20 人。投影设备还在确认。",
        )
        data = self.validate("support", self.wenhui, req)
        self.assertNotIn("旧草稿不能读取", str(data))
        draft = next(x["text"] for x in data["drafts"] if x["action"] == "support_return")
        self.assertIn("投影", draft)
        for item in ("人数", "日期", "时间", "已落实"):
            self.assertNotIn(item, draft)
        self.supplement(req, 4, "请确认是否需要投影。", "保持时段不变，人数改为 24 人，投影仪自带。")
        updated = self.validate("support", self.wenhui, req)
        self.assertIn("人数与此前记录不同", updated["summary"])
        self.assertEqual([d["action"] for d in updated["drafts"]], ["support_reply"])
        rows = {row["label"]: row["quote"] for row in updated["checks"]}
        self.assertEqual(rows["人数"], "24 人")
        self.assertEqual(rows["此前人数"], "20 人")

    def test_unsupported_attachment_and_isolation(self):
        req = self.venue(self.attachment("details.pdf", b"not read"))
        another = self.venue(self.attachment("unrelated.txt", "隔离信息".encode()))
        data = self.validate("support", self.wenhui, req)
        self.assertIn("未核对", str(data))
        self.assertNotIn("隔离信息", str(data))
        self.assertNotIn("support_return", str(data))
        for who in (self.student, self.mentor, self.xiaoya):
            with self.assertRaises(PermissionDenied):
                build_evidence(self.project, who, "support", req.pk)
        another.status = SupportRequest.Status.DRAFT
        another.save()
        with self.assertRaises(PermissionDenied):
            build_evidence(self.project, self.wenhui, "support", another.pk)

    def test_approval_not_carried_across_supplements(self):
        req = self.venue()
        req.requires_approval = True
        req.save()
        req.records.create(
            material=req.materials.last(), actor=self.wenhui, action="approve", note="旧版批准"
        )
        self.supplement(req, 3, "请补充人数。", "20 人。")
        evidence = self.validate("support", self.wenhui, req)
        self.assertIn("当前版本待正式审批", str(evidence["checks"]))
        self.assertNotIn("当前版本已正式批准", str(evidence))
        self.assertNotIn("已落实", str(evidence["drafts"]))

    def test_month_versions_calendar_gap_and_role(self):
        def month(y, m, v=1, **kw):
            return self.project.monthly_reports.create(
                month=date(y, m, 1), version=v, progress="实际进展", **kw
            )

        month(2025, 12, next_steps="上一年目标")
        month(2025, 12, 2, next_steps="最新目标")
        old = month(
            2026,
            1,
            next_steps="初稿计划",
            review_note="请说明有效访谈次数",
            status=MonthlyReport.Status.REJECTED,
        )
        new = month(2026, 1, 2, next_steps="计划 A")
        later = month(2026, 3, next_steps="计划 B")
        data = self.validate("month", self.mentor, new)
        self.assertIn("最新目标", str(data))
        self.assertNotIn("上一年目标", str(data))
        self.assertIn("请说明有效访谈次数", str(data))
        self.assertIn("计划 A", data["watch_suggestion"])
        self.assertNotIn("计划 B", str(data))
        # March cannot use January as the previous month.
        self.assertIn("2026-02", self.validate("month", self.mentor, later)["summary"])
        for who, version in ((self.wenhui, new), (self.other, new), (self.mentor, old)):
            with self.assertRaises(PermissionDenied):
                build_evidence(self.project, who, "month", version.pk)

    def test_pitch_slide_order_and_previous_requirements(self):
        self.project.stage = "submitted"
        self.project.save()
        first = self.project.pitch_rounds.create(number=1, rationale="实际付费与单次成本", decision="revise")
        pitch = self.project.pitch_rounds.create(number=2, student_note="本轮补充调查记录。")
        data = office(
            {
                "ppt/presentation.xml": '<root xmlns:r="urn:rel"><sldIdLst><sldId r:id="x"/><sldId r:id="y"/></sldIdLst></root>',
                "ppt/_rels/presentation.xml.rels": '<root><rel Id="x" Target="slides/slide9.xml"/><rel Id="y" Target="slides/slide1.xml"/></root>',
                "ppt/slides/slide9.xml": "<root><p><t>12 人愿试用，尚未收费</t></p></root>",
                "ppt/slides/slide1.xml": "<root><p><t>单次成本 1.80 元</t></p></root>",
            }
        )
        pitch.materials.add(self.attachment("slides.pptx", data))
        result = self.validate("pitch", self.xiaoya, pitch)
        source = next(row for row in result["sources"] if "尚未收费" in row["text"])
        self.assertIn("第 1 页", source["label"])
        self.assertEqual(result["drafts"][0]["action"], "pitch_notes")
        self.assertIn("单次成本", str(result["checks"]))
        for user, item in ((self.xiaoya, first), (self.wenhui, pitch)):
            with self.assertRaises(PermissionDenied):
                build_evidence(self.project, user, "pitch", item.pk)

    def test_month_metrics_and_attachment_scope(self):
        self.venue(self.attachment("other.txt", "不属于月报的私有说明".encode()))
        may = self.project.monthly_reports.create(
            month=date(2026, 5, 1),
            progress="招募 12 人，8 人完成有效访谈。",
            next_steps="让 6 位用户独立报名。",
            attachment=self.attachment("访谈记录.md", "第一组访谈记录".encode()),
        )
        june = self.project.monthly_reports.create(
            month=date(2026, 6, 1),
            progress="6 人均完成报名。4 人独立完成，另 2 人需要提示。",
            next_steps="核对提示原因。",
        )
        evidence = self.validate("month", self.mentor, may)
        rows = {row["label"]: row["quote"] for row in evidence["checks"]}
        self.assertEqual(rows["招募人数"], "招募 12 人")
        self.assertEqual(rows["实际访谈"], "8 人完成有效访谈")
        self.assertIn("第一组访谈记录", str(evidence["sources"]))
        self.assertNotIn("不属于月报", str(evidence))
        data = self.validate("month", self.mentor, june)
        self.assertIn(
            "4 人独立完成", next(row["quote"] for row in data["checks"] if row["label"] == "独立完成")
        )

    def test_pdf_page_numbers_visibility_and_cached_preview(self):
        attachment = self.attachment("trial.pdf", sample_pdf(b"Interview", b"Pilot cost"))
        req = self.venue(attachment)
        data = self.validate("support", self.wenhui, req)
        texts = {source["text"]: source["label"] for source in data["sources"]}
        self.assertIn("第 1 页", texts["Interview"])
        self.assertIn("第 2 页", texts["Pilot cost"])
        with patch("flow.agent_files.subprocess.run") as runner:
            self.validate("support", self.wenhui, req)
            with self.assertRaises(PermissionDenied):
                build_evidence(self.project, self.other, "support", req.pk)
            runner.assert_not_called()

    def test_pdf_mixed_scan_encrypted_and_truncated(self):
        parts, warning = extract_text(self.attachment("mix.pdf", sample_pdf(None, b"Evidence")))
        self.assertEqual(parts, [("第 2 页", "Evidence")])
        self.assertIn("未核对", warning)
        for raw in (sample_pdf(None), sample_pdf(b"Private", encrypted=True), sample_pdf(b"Partial")[:-20]):
            parts, warning = extract_text(self.attachment("unreadable.pdf", raw))
            self.assertEqual(parts, [])
            self.assertIn("未核对", warning)

    def test_pdf_size_pages_and_timeout(self):
        many = sample_pdf(*([b"Trial"] * (MAX_PAGES + 1)))
        parts, warning = extract_text(self.attachment("many.pdf", many))
        self.assertEqual(len(parts), MAX_PAGES)
        self.assertIn("未核对", warning)
        compressed = sample_pdf(b"a" * (MAX_CONTENT + 1))
        self.assertEqual(extract_text(self.attachment("over.pdf", compressed))[0], [])
        with patch("flow.agent_files.subprocess.run", side_effect=subprocess.TimeoutExpired("pdf", 3)):
            parts, warning = extract_text(self.attachment("slow.pdf", many))
            self.assertEqual(parts, [])
            self.assertIn("未核对", warning)

    def test_office_reader_limits_and_external_content(self):
        def read(text):
            return extract_text(self.attachment("note.docx", office({"word/document.xml": text})))

        self.assertEqual(read("<root><p><t>普通文字</t></p></root>")[0], [("正文摘录", "普通文字")])
        for invalid in (
            "<!DOCTYPE root><root><p><t>不处理</t></p></root>",
            "<root>",
            b"a" * (MAX_XML + 1),
            "<p>" * 50 + "<t>嵌套</t>" + "</p>" * 50,
        ):
            parts, warning = read(invalid)
            self.assertEqual(parts, [])
            self.assertIn("未核对", warning)
        self.assertIn("未核对", extract_text(self.attachment("broken.docx", b"bad file"))[1])
