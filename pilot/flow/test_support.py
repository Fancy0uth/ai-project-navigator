import uuid
from datetime import date
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from . import support
from .models import Attachment, Project
from .support_models import MonthlyReport, SupportRecord, SupportRequest


@override_settings(PILOT_WENHUI_USERNAME="wenhui")
class SupportWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        accounts = {
            "student": "student",
            "other": "student",
            "wenhui": "wenhui",
            "substitute": "wenhui",
            "mentor": "mentor",
            "temp_mentor": "mentor",
            "other_mentor": "mentor",
            "xiaoya": "xiaoya",
        }
        for username, role in accounts.items():
            user = get_user_model().objects.create_user(username=username)
            group, _ = Group.objects.get_or_create(name=role)
            user.groups.add(group)
            setattr(cls, username, user)
        cls.project = Project.objects.create(
            student=cls.student,
            mentor=cls.mentor,
            title="试用项目",
            stage="pre",
            contract_date=date(2026, 4, 10),
        )

    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def perform(self, user, action, data, attachment=None, *, project=None):
        files = {}
        if attachment:
            files["attachment"] = SimpleUploadedFile(
                attachment, b"pilot attachment", content_type="text/plain"
            )
        support.perform(project or self.project, user, f"support_{action}", data, files)

    def draft(self, category="venue", attachment=None, **extra):
        data = {
            "draft_token": str(uuid.uuid4()),
            "category": category,
            "subject": "需要支持",
            "description": "只对学生和办理老师可见的需求原文",
            **extra,
        }
        self.perform(self.student, "save_draft", data, attachment)
        return self.project.support_requests.get(draft_token=data["draft_token"]), data

    def set_stage(self, stage):
        self.project.stage = stage
        self.project.save(update_fields=("stage",))

    def action_keys(self, user):
        return {action["key"] for action in support.actions(self.project, user)}

    def all_visible_files(self, user):
        return support.visible_attachments(Attachment.objects.all(), user)

    def test_draft_submit_supplement_reply_and_implementation(self):
        request, data = self.draft(attachment="v1.txt")
        original = request.materials.get().attachment
        self.perform(self.student, "save_draft", data, "duplicate.txt")
        self.assertEqual(self.project.support_requests.count(), 1)
        self.assertEqual(request.materials.count(), 1)
        self.assertFalse(self.action_keys(self.wenhui))
        self.assertFalse(self.all_visible_files(self.wenhui).filter(pk=original.pk).exists())
        self.assertFalse(self.all_visible_files(self.other).filter(pk=original.pk).exists())
        self.assertEqual(support.details(self.project, self.other), [])
        self.assertEqual(support.details(self.project, self.mentor), [])

        payload = {"request_id": request.pk}
        with self.assertRaises(PermissionDenied):
            self.perform(self.other, "submit", payload)
        self.perform(self.student, "submit", payload)
        self.perform(self.student, "submit", payload)
        self.assertEqual(request.records.filter(action=SupportRecord.Action.SUBMIT).count(), 1)
        self.assertIn("support_reply", self.action_keys(self.wenhui))
        self.assertTrue(self.all_visible_files(self.wenhui).filter(pk=original.pk).exists())
        self.assertIn(request.subject, str(support.details(self.project, self.mentor)))
        self.assertNotIn(request.description, str(support.details(self.project, self.mentor)))
        self.assertFalse(self.all_visible_files(self.mentor).exists())

        self.perform(self.wenhui, "return", {**payload, "note": "补充使用时间"})
        self.perform(self.student, "supplement", {**payload, "note": "周三下午"}, "v2.txt")
        self.perform(self.wenhui, "reply", {**payload, "note": "已联系场地"})
        request.refresh_from_db()
        self.assertEqual(request.status, SupportRequest.Status.HANDLING)
        self.assertIn(request, support.open_requests(self.project))
        self.assertEqual(
            list(request.materials.values_list("number", flat=True)),
            [1, 2],
        )
        request_attachments = request.materials.values_list("attachment_id", flat=True)
        self.assertEqual(self.all_visible_files(self.wenhui).filter(pk__in=request_attachments).count(), 2)

        self.perform(self.wenhui, "implement", {**payload, "note": "场地已确认"})
        request.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual(request.status, SupportRequest.Status.IMPLEMENTED)
        self.assertEqual(self.project.stage, "pre")
        self.assertFalse(support.open_requests(self.project))
        history = str(support.details(self.project, self.student))
        self.assertIn("已联系场地", history)
        self.assertIn("场地已确认", history)

    def test_mentor_feedback_is_scoped_and_returns_to_wenhui(self):
        request, _ = self.draft(category="mentor", attachment="share-with-mentor.txt")
        other_request, _ = self.draft(attachment="private-venue.txt")
        self.perform(self.student, "submit", {"request_id": other_request.pk})
        payload = {"request_id": request.pk}
        self.perform(self.student, "submit", payload)
        with self.assertRaises(PermissionDenied):
            self.perform(self.wenhui, "implement", {**payload, "note": "无导师反馈"})
        self.perform(
            self.wenhui,
            "assign",
            {
                **payload,
                "mentor": self.temp_mentor.pk,
                "note": "请评估实验设计",
                "material_version": 1,
                "share_attachment": "on",
            },
        )
        assignment = request.guidance.get()
        self.assertIn(self.project, support.mentor_projects(self.mentor))
        self.assertIn(self.project, support.mentor_projects(self.temp_mentor))
        self.assertNotIn(self.project, support.mentor_projects(self.other_mentor))
        self.assertEqual(
            support.details(self.project, self.temp_mentor),
            [(f"指导事项 #{assignment.pk} · 待提交反馈", "请评估实验设计")],
        )
        self.assertEqual(
            list(self.all_visible_files(self.temp_mentor).values_list("pk", flat=True)),
            [request.materials.get().attachment_id],
        )
        self.assertFalse(self.all_visible_files(self.mentor).exists())
        self.assertFalse(self.all_visible_files(self.other_mentor).exists())
        self.assertEqual(self.action_keys(self.temp_mentor), {"support_feedback"})

        feedback = {**payload, "assignment_id": assignment.pk, "note": "建议先跑小样本"}
        for user in (self.mentor, self.other_mentor):
            with self.assertRaises(PermissionDenied):
                self.perform(user, "feedback", feedback)
        with self.assertRaises(PermissionDenied):
            self.perform(self.temp_mentor, "implement", {**payload, "note": "越权落实"})
        self.perform(self.temp_mentor, "feedback", feedback)
        request.refresh_from_db()
        self.assertEqual(request.status, SupportRequest.Status.HANDLING)
        self.assertFalse(self.action_keys(self.temp_mentor))
        self.assertIn("support_implement", self.action_keys(self.wenhui))
        self.perform(self.wenhui, "implement", {**payload, "note": "已安排首轮小样本验证"})
        self.assertIn(("我的反馈", "建议先跑小样本"), support.details(self.project, self.temp_mentor))
        other_request.refresh_from_db()
        self.assertEqual(other_request.status, SupportRequest.Status.SUBMITTED)

    def test_angel_final_approval_uses_wenhui_account_and_current_version(self):
        self.set_stage("angel")
        request, _ = self.draft(requires_approval="on", attachment="v1.txt")
        payload = {"request_id": request.pk}
        self.perform(self.student, "submit", payload)
        old_decision = {**payload, "material_version": 1, "outcome": "approve", "note": "符合要求"}
        for user in (self.substitute, self.mentor, self.xiaoya):
            with self.subTest(user=user.username):
                with self.assertRaises(PermissionDenied):
                    self.perform(user, "approve", old_decision)
        with self.assertRaises(PermissionDenied):
            self.perform(self.wenhui, "implement", {**payload, "note": "尚未审批"})

        self.perform(self.wenhui, "return", {**payload, "note": "补交使用计划"})
        self.perform(self.student, "supplement", {**payload, "note": "使用计划已补交"}, "v2.txt")
        with self.assertRaisesMessage(ValidationError, "材料已更新"):
            self.perform(self.wenhui, "approve", old_decision)
        self.perform(self.wenhui, "approve", {**old_decision, "material_version": 2})
        approval = request.records.get(action=SupportRecord.Action.APPROVE)
        self.assertEqual(approval.material.number, 2)
        self.assertEqual(approval.actor, self.wenhui)
        request.refresh_from_db()
        self.assertEqual(request.status, SupportRequest.Status.HANDLING)
        self.perform(self.wenhui, "implement", {**payload, "note": "资源已落实"})

    def test_month_reports_are_visible_and_reviewable_by_the_assigned_project_mentor(self):
        april = {"month": "2026-04", "progress": "完成访谈", "next_steps": "设计原型"}
        self.perform(self.student, "month_submit", april, "april.txt")
        with self.assertRaises(ValidationError):
            self.perform(self.student, "month_submit", april)
        self.set_stage("angel")
        may = {**april, "month": "2026-05"}
        self.perform(self.student, "month_submit", may, "report.txt")
        self.assertEqual(self.project.monthly_reports.count(), 2)
        angel = self.project.monthly_reports.get(month=date(2026, 5, 1))
        ordinary = self.project.monthly_reports.get(month=date(2026, 4, 1))
        self.assertEqual(ordinary.status, MonthlyReport.Status.SUBMITTED)

        request, _ = self.draft(category="mentor")
        self.perform(self.student, "submit", {"request_id": request.pk})
        self.perform(
            self.wenhui,
            "assign",
            {
                "request_id": request.pk,
                "mentor": self.temp_mentor.pk,
                "material_version": 1,
                "note": "请点评验证流程",
            },
        )
        mentor_request, _ = self.draft(category="mentor", subject="请项目导师指导")
        self.perform(self.student, "submit", {"request_id": mentor_request.pk})
        self.perform(
            self.wenhui,
            "assign",
            {
                "request_id": mentor_request.pk,
                "mentor": self.mentor.pk,
                "material_version": 1,
                "note": "请看看访谈方案",
            },
        )
        other_project = Project.objects.create(
            student=self.other, mentor=self.other_mentor, title="另一项目", stage="angel"
        )
        self.perform(self.other, "month_submit", may, "other-project.txt", project=other_project)
        other_report = other_project.monthly_reports.get()

        self.assertIn("完成访谈", str(support.details(self.project, self.mentor)))
        self.assertNotIn("完成访谈", str(support.details(self.project, self.temp_mentor)))
        self.assertEqual(support.details(self.project, self.other_mentor), [])
        self.assertCountEqual(
            self.all_visible_files(self.mentor).values_list("pk", flat=True),
            [angel.attachment_id, ordinary.attachment_id],
        )
        self.assertFalse(self.all_visible_files(self.temp_mentor).exists())
        self.assertEqual(self.action_keys(self.mentor), {"support_month_review", "support_feedback"})
        self.assertEqual(self.action_keys(self.temp_mentor), {"support_feedback"})
        self.perform(
            self.mentor,
            "feedback",
            {
                "request_id": mentor_request.pk,
                "assignment_id": mentor_request.guidance.get().pk,
                "note": "先访谈早期试用者",
            },
        )
        self.assertEqual(self.action_keys(self.mentor), {"support_month_review"})
        payload = {"report_id": angel.pk, "outcome": "approve", "note": "认可本月进展"}
        for user in (self.wenhui, self.temp_mentor, self.other_mentor):
            with self.subTest(user=user.username):
                with self.assertRaises(PermissionDenied):
                    self.perform(user, "month_review", payload)
        with self.assertRaises(PermissionDenied):
            self.perform(
                self.mentor, "month_review", {**payload, "report_id": other_report.pk}, project=other_project
            )
        with self.assertRaises(PermissionDenied):
            self.perform(self.mentor, "month_review", {**payload, "report_id": ordinary.pk})
        self.assertIn(MonthlyReport.Status.PENDING.label, str(support.details(self.project, self.wenhui)))
        self.perform(self.mentor, "month_review", payload)
        angel.refresh_from_db()
        self.assertEqual(angel.status, MonthlyReport.Status.APPROVED)
        self.assertEqual(angel.reviewer, self.mentor)
        self.assertIn("认可本月进展", str(support.details(self.project, self.student)))
