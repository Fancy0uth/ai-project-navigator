"""Conversation inputs are scoped before any model or retrieval call."""

from datetime import date
from tempfile import TemporaryDirectory

from django.contrib.auth.models import AnonymousUser, Group, User
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from . import support
from .chat_context import GUIDE, context, fallback
from .core import DemoAccount, Project, save_file
from .life_models import Application, Signing
from .support_models import SupportRequest


@override_settings(PILOT_DEMO=True, PILOT_XIAOYA_USERNAME="xiaoya", PILOT_WENHUI_USERNAME="wenhui")
class ChatContextTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name in ("xiaoya", "wenhui", "mentor", "guest", "student", "peer"):
            user = User.objects.create_user(name)
            group = {"guest": "mentor", "peer": "student"}.get(name, name)
            user.groups.add(Group.objects.get_or_create(name=group)[0])
            setattr(cls, name, user)
        cls.p = Project.objects.create(
            student=cls.student, mentor=cls.mentor, title="种子项目", stage="pre"
        )

    def setUp(self):
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))

    def upload(self, name, text):
        return save_file(self.p, self.student, SimpleUploadedFile(name + ".txt", text.encode()), name)

    def need(self, subject="导师资源"):
        req = self.p.support_requests.create(
            category="mentor",
            subject=subject,
            description="需求内容只能给中心",
            status=SupportRequest.Status.SUBMITTED,
            submitted_at=timezone.now(),
        )
        material = req.materials.create(number=1)
        req.records.create(actor=self.student, material=material, action="submit")
        return req, material

    def stage(self, stage):
        self.p.stage = stage
        self.p.save(update_fields=["stage"])

    def test_student_application_and_receipt_have_distinct_guides(self):
        initial = context(None, self.student, "student", "overview")
        self.assertIn("发起项目", fallback(initial, "student", "如何申请？"))
        with self.assertRaises(PermissionDenied):
            context(None, self.mentor, "student", "overview")
        self.stage("draft")
        saved = Application.objects.create(project=self.p, support="私有内容")
        result = context(self.p, self.student, "task", "application")
        self.assertIn("入孵 PPT", result["summary"])
        self.assertNotIn("私有内容", str(result))
        self.assertIn("12 MB", fallback(result, "student", "什么格式，多大？"))
        self.assertIn("小亚", fallback(result, "student", "交给谁？"))
        self.assertTrue(all(row["label"].startswith(GUIDE) for row in result["sources"]))
        saved.team = self.upload("成员", "人员信息")
        saved.ppt = self.upload("演示", "申请材料")
        saved.save()
        self.assertIn("均已保存", context(self.p, self.student, "project", "overview")["summary"])
        self.stage("closed")
        closed = context(self.p, self.student, "project", "overview")
        self.assertIn("回执", fallback(closed, "student", "缺什么材料？"))
        self.assertNotIn("12 MB", str(closed))
        with self.assertRaises(PermissionDenied):
            context(self.p, self.student, "task", "application")

    def test_unknown_actor_target_and_stale_authority(self):
        for user in (self.peer, self.guest, AnonymousUser()):
            with self.assertRaises(PermissionDenied):
                context(self.p, user, "project", "overview")
        for kind, target in (
            ("project", "wrong"),
            ("task", "life_close"),
            ("task", "request-not-a-number"),
            ("month", "-3"),
            ("center", "overview"),
            ("other", "overview"),
        ):
            with self.assertRaises(PermissionDenied):
                context(self.p, self.wenhui, kind, target)
        self.student.groups.clear()
        with self.assertRaises(PermissionDenied):
            context(self.p, self.student, "project", "overview")

    def test_center_scope_counts_and_reproducibility(self):
        self.need()
        Project.objects.create(student=self.student, title="未提交申请")
        DemoAccount.objects.create(user=self.peer, key="student")
        Project.objects.create(student=self.peer, title="演示项目", stage="submitted")
        for user in (self.student, self.mentor):
            with self.assertRaises(PermissionDenied):
                context(None, user, "center", "overview")
        w = context(None, self.wenhui, "center", "overview")
        self.assertEqual(w, context(None, self.wenhui, "center", "overview"))
        self.assertIn("导师资源", fallback(w, "management", "列出我的待办"))
        for text in ("演示项目", "未提交申请", "需求内容只能给中心"):
            self.assertNotIn(text, str(w))
        x = context(None, self.xiaoya, "center", "overview")
        self.assertNotIn("导师资源", str(x))
        self.assertIn("0 件待办", x["summary"])

    def test_guidance_reads_exact_shared_version_and_rechecks_withdrawal(self):
        req, material = self.need()
        material.attachment = self.upload("本次版本", "授权文本")
        material.save()
        req.materials.create(number=2, attachment=self.upload("另一版本", "不应出现"))
        req.status = SupportRequest.Status.MENTOR
        req.save()
        assign = req.guidance.create(mentor=self.guest, material=material, brief="核对单次访谈")
        args = self.p, self.guest, "task", f"request-{req.pk}"
        result = context(*args)
        option = next(i for i in support.actions(self.p, self.guest) if i["key"] == "support_feedback")
        self.assertEqual(option["form"]["request_id"].value(), req.pk)
        self.assertEqual(option["form"]["assignment_id"].value(), assign.pk)
        self.assertTrue(option["form"]["request_id"].is_hidden)
        self.assertTrue(option["form"]["assignment_id"].is_hidden)
        self.assertIn("核对单次访谈", str(result))
        self.assertNotIn("授权文本", str(result))
        self.assertNotIn(req.description, str(result))
        self.assertEqual(result["drafts"][0]["action"], "support_feedback")
        assign.share_attachment = True
        assign.save()
        shared = context(*args)
        self.assertIn("授权文本", str(shared))
        self.assertNotIn("不应出现", str(shared))
        self.assertNotIn("授权文本", str(shared["drafts"]))
        with self.assertRaises(PermissionDenied):
            context(self.p, self.mentor, "task", f"request-{req.pk}")
        assign.withdrawn_at = timezone.now()
        assign.save()
        with self.assertRaises(PermissionDenied):
            context(*args)

    def test_requests_never_mix_actions_or_recipients(self):
        req, material = self.need()
        other, _ = self.need("另一个独立事项")
        other.description = "跨事项内容"
        other.save()
        data = context(self.p, self.wenhui, "support", str(req.pk))
        self.assertEqual(data, context(self.p, self.wenhui, "task", f"request-{req.pk}"))
        self.assertNotIn("跨事项内容", str(data))
        self.assertNotIn(req.description, str(data["drafts"]))
        self.assertIn("手动选择导师", fallback(data, "resources", "谁可以指导？"))
        self.assertIn("不代表", fallback(data, "support", "落实了吗？"))
        with self.assertRaises(PermissionDenied):
            context(self.p, self.xiaoya, "support", req.pk)
        req.status = SupportRequest.Status.SUPPLEMENT
        req.save()
        req.records.create(action="return", actor=self.wenhui, material=material, note="明确验证对象")
        student = context(self.p, self.student, "task", f"request-{req.pk}")
        self.assertIn("明确验证对象", str(student))
        self.assertNotIn("跨事项内容", str(student))
        self.assertNotIn(
            req.description, str([s for s in student["sources"] if s["label"].startswith(GUIDE)])
        )
        with self.assertRaises(PermissionDenied):
            context(self.p, self.wenhui, "support", req.pk)

    def test_month_notes_rejection_and_stale_versions(self):
        month = date(2026, 3, 1)
        report = self.p.monthly_reports.create(month=month, progress="招募十人", next_steps="访谈")
        args = self.p, self.mentor, "month", report.pk
        result = context(*args)
        self.assertEqual(result["drafts"][0]["action"], "month_notes")
        self.assertIn("访谈", fallback(result, "month", "指导"))
        self.stage("angel")
        report.status, report.review_note = "rejected", "补充具体目标"
        report.save()
        self.assertIn("补充具体目标", str(context(self.p, self.student, "task", f"report-{report.pk}")))
        current = self.p.monthly_reports.create(
            month=month, version=2, status="pending", progress="访谈", next_steps="试用"
        )
        self.assertEqual(
            context(self.p, self.mentor, "task", f"report-{current.pk}")["drafts"][0]["action"],
            "support_month_review",
        )
        with self.assertRaises(PermissionDenied):
            context(*args)
        with self.assertRaises(PermissionDenied):
            context(self.p, self.wenhui, "month", current.pk)

    def test_scheduling_signing_and_meeting_guides(self):
        self.stage("submitted")
        pitch = self.p.pitch_rounds.create(number=1, student_note="原型试用")
        self.assertIn("会前", fallback(context(self.p, self.xiaoya, "pitch", pitch.pk), "pitch", "问题"))
        self.stage("revision")
        pitch.decision, pitch.rationale = "revise", "说明实际付款情况"
        pitch.save()
        self.assertIn(
            "说明实际付款情况", str(context(self.p, self.student, "task", "life_submit_revision"))
        )
        self.stage("passed")
        self.assertIn("资金使用计划", str(context(self.p, self.student, "task", "life_submit_signing")))
        Signing.objects.create(
            project=self.p,
            roadmap=self.upload("路线图", "内容1"),
            budget=self.upload("预算", "内容2"),
            members=self.upload("成员名单", "不传人员信息"),
        )
        check = context(self.p, self.wenhui, "task", "life_register_contract")
        self.assertIn("成员名单", str(check))
        self.assertNotIn("不传人员信息", str(check))
        self.stage("pre")
        date_due = timezone.localdate()
        review = self.p.reviews.create(number=1, kind="three_month", due_on=date_due, activated_on=date_due)
        self.assertIn("先填写", str(context(self.p, self.mentor, "task", f"review-{review.pk}")))
        review.proposed_at, review.location = timezone.now(), "一楼"
        review.save()
        confirmation = context(self.p, self.student, "task", f"review-{review.pk}")
        self.assertIn("一楼", str(confirmation))
        self.assertIn("重新确认", str(confirmation))

    def test_close_only_lists_outstanding_no_automatic_draft(self):
        self.stage("graduating")
        self.p.reviews.create(
            number=1,
            kind="three_month",
            due_on=timezone.localdate(),
            decision="graduate",
            rationale="同意毕业的依据",
        )
        self.need()
        result = context(self.p, self.wenhui, "task", "life_close")
        self.assertIn("1 条未结需求", result["summary"])
        self.assertIn("同意毕业的依据", str(result))
        self.assertEqual(result["drafts"], [])
