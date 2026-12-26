from datetime import date, timedelta
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import dashboard, life, support
from .core import DemoAccount, Project, current_day, role, visible_projects
from .models import Application, Attachment, MonthlyReport, Review, SupportRequest


def upload(name):
    return SimpleUploadedFile(name, b"application test file")


@override_settings(
    PILOT_XIAOYA_USERNAME="office.x",
    PILOT_WENHUI_USERNAME="office.w",
    PILOT_DEMO=True,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class WorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def person(username, group, seat=None):
            user = User.objects.create_user(username=username)
            user.groups.add(Group.objects.get_or_create(name=group)[0])
            if seat:
                DemoAccount.objects.create(user=user, key=seat)
            return user

        cls.student = person("member.s", "student")
        cls.other = person("member.other", "student")
        cls.x = person("office.x", "xiaoya")
        cls.w = person("office.w", "wenhui")
        cls.mentor = person("member.m", "mentor")
        cls.temp = person("guest.m", "mentor")
        cls.demo_student = person("trial.s", "student", "student")
        cls.demo_x = person("trial.x", "xiaoya", "xiaoya")
        cls.demo_w = person("trial.w", "wenhui", "wenhui")
        cls.demo_mentor = person("trial.m", "mentor", "mentor")
        cls.today = timezone.localdate()
        cls.p = Project.objects.create(
            title="正式项目",
            student=cls.student,
            mentor=cls.mentor,
            stage="pre",
            contract_date=cls.today - timedelta(days=120),
        )
        cls.demo = Project.objects.create(
            title="虚构项目",
            student=cls.demo_student,
            mentor=cls.demo_mentor,
            stage="pre",
            sim_date=date(2026, 4, 10),
            contract_date=date(2026, 4, 10),
        )

    def setUp(self):
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))

    def page(self, user, project):
        self.client.force_login(user)
        return self.client.get(f"/project/{project.pk}/")

    def perform(self, user, key, payload=None, project=None):
        self.client.force_login(user)
        p = project or self.p
        version = Project.objects.only("version").get(pk=p.pk).version
        return self.client.post(
            f"/project/{p.pk}/act/", {"action": key, "version": version, **(payload or {})}
        )

    def test_no_creation_or_write_without_form_tokens(self):
        self.client.force_login(self.student)
        self.client.post("/new/", {"title": "缺少表单"})
        self.assertFalse(Project.objects.filter(title="缺少表单").exists())
        result = self.client.post(
            f"/project/{self.p.pk}/act/",
            {
                "action": "support_save_draft",
                "category": "mentor",
                "subject": "缺少版本",
                "description": "不应保存",
                "draft_token": uuid4(),
            },
        )
        self.assertEqual(result.status_code, 403)
        self.assertFalse(self.p.support_requests.exists())

    def create_request(self, kind="venue", approval=False):
        data = {
            "draft_token": str(uuid4()),
            "category": kind,
            "subject": "讨论室",
            "description": "使用两小时",
            "requires_approval": approval,
        }
        support.perform(
            self.p, self.student, "support_save_draft", data, {"attachment": upload("申请材料.txt")}
        )
        request = self.p.support_requests.get(draft_token=data["draft_token"])
        support.perform(self.p, self.student, "support_submit", {"request_id": request.pk}, {})
        return request

    def month(self):
        return self.today.strftime("%Y-%m")

    def test_withdrawal_revokes_guidance_and_file_access_without_erasing_history(self):
        req = self.create_request("mentor")
        data = {"request_id": req.pk, "note": "分析测量", "share_attachment": True, "material_version": 1}
        support.perform(self.p, self.w, "support_assign", {**data, "mentor": self.temp.pk}, {})
        assignment = req.guidance.get()
        file = assignment.material.attachment
        self.assertContains(self.page(self.temp, self.p), "分析测量")
        self.assertTrue(
            support.visible_attachments(Attachment.objects.filter(pk=file.pk), self.temp).exists()
        )
        args = {"request_id": req.pk, "assignment_id": assignment.pk, "note": "专业方向调整"}
        for user in (self.x, self.mentor, self.temp, self.student, self.demo_w):
            with self.assertRaises(PermissionDenied):
                support.perform(self.p, user, "support_withdraw", args, {})
        self.assertEqual(self.perform(self.w, "support_withdraw", args).status_code, 302)
        self.assertEqual(self.page(self.temp, self.p).status_code, 404)
        self.assertFalse(
            support.visible_attachments(Attachment.objects.filter(pk=file.pk), self.temp).exists()
        )
        self.assertEqual(self.perform(self.temp, "support_feedback", args).status_code, 404)
        self.assertContains(self.page(self.w, self.p), "已撤回")
        support.perform(self.p, self.w, "support_assign", {**data, "mentor": self.mentor.pk}, {})
        self.assertEqual(req.guidance.count(), 2)
        with self.assertRaises(ValidationError):
            support.perform(self.p, self.w, "support_withdraw", args, {})
        fresh = req.guidance.get(withdrawn_at=None)
        support.perform(self.p, self.mentor, "support_feedback", {**args, "assignment_id": fresh.pk}, {})
        with self.assertRaises(PermissionDenied):
            support.perform(self.p, self.w, "support_withdraw", {**args, "assignment_id": fresh.pk}, {})
        self.assertContains(self.page(self.w, self.p), "专业方向调整")

    def test_transfer_preserves_project_but_invalidates_unfinished_appointment(self):
        life.tick(self.p, self.today)
        review = self.p.reviews.get()
        meeting = {"review_id": review.pk, "meeting_at": f"{self.today:%Y-%m-%d}T09:00", "location": "报告厅"}
        life.perform(self.p, self.mentor, "life_review_schedule", meeting, {})
        review.refresh_from_db()
        old = {"review_id": review.pk, "proposal": life.proposal_token(review)}
        life.perform(self.p, self.student, "life_review_confirm_student", old, {})
        life.perform(self.p, self.mentor, "life_review_confirm_mentor", old, {})
        life.perform(self.p, self.w, "life_review_organize", old, {})
        args = {"previous": self.mentor.pk, "mentor": self.temp.pk, "reason": "项目方向调整"}
        self.assertEqual(self.perform(self.student, "transfer_project_mentor", args).status_code, 403)
        self.assertEqual(
            self.perform(
                self.w, "transfer_project_mentor", {**args, "mentor": self.demo_mentor.pk}
            ).status_code,
            422,
        )
        self.assertEqual(
            self.perform(self.w, "transfer_project_mentor", {**args, "previous": 34}).status_code, 422
        )
        self.assertEqual(self.perform(self.w, "transfer_project_mentor", args).status_code, 302)
        self.p.refresh_from_db()
        review.refresh_from_db()
        self.assertEqual(self.p.mentor, self.temp)
        self.assertIsNone(review.proposed_at)
        self.assertIsNone(review.organized_at)
        self.assertIsNone(review.student_confirmed_at)
        self.assertEqual(self.page(self.mentor, self.p).status_code, 404)
        self.assertContains(self.page(self.student, self.p), "项目方向调整")
        self.assertContains(self.page(self.temp, self.p), 'value="life_review_schedule"')
        self.assertEqual(self.perform(self.temp, "life_review_schedule", meeting).status_code, 302)
        self.assertEqual(self.perform(self.student, "life_review_confirm_student", old).status_code, 422)

    def test_deactivated_mentor_queues_a_handover_for_both_roles(self):
        req = self.create_request("mentor")
        support.perform(
            self.p,
            self.w,
            "support_assign",
            {"request_id": req.pk, "note": "问询", "mentor": self.mentor.pk, "material_version": 1},
            {},
        )
        self.mentor.is_active = False
        self.mentor.save(update_fields=["is_active"])
        self.assertEqual(dashboard.board(self.w, {})["task_count"], 2)
        self.assertEqual(dashboard.board(self.x, {})["task_count"], 1)
        self.assertContains(self.page(self.w, self.p), "账号已停用")

    def test_month_picker_avoids_duplicates_and_offers_backfill_in_contract(self):
        now_month = self.today.replace(day=1)
        prior = (now_month - timedelta(days=1)).replace(day=1)
        self.p.contract_date = prior
        self.p.save(update_fields=["contract_date"])
        self.assertEqual(support.next_month_form(self.p)["form"].initial["month"], now_month)
        self.p.monthly_reports.create(
            month=now_month, progress="及时提交", next_steps="测试", status="submitted"
        )
        form = support.next_month_form(self.p)["form"]
        self.assertEqual(form.initial["month"], prior)
        self.assertEqual(form.fields["month"].widget.attrs["min"], f"{prior:%Y-%m}")
        self.assertContains(self.page(self.student, self.p), "补交历史月报")
        self.p.monthly_reports.create(month=prior, progress="补交", next_steps="完成", status="submitted")
        self.assertIsNone(support.next_month_form(self.p))
        self.assertNotContains(self.page(self.student, self.p), 'value="support_month_submit"')

    def test_request_details_and_mentor_choices_use_batched_queries(self):
        self.p.stage = "angel"
        self.p.save(update_fields=["stage"])
        self.create_request("mentor", True)
        self.client.force_login(self.w)
        url = f"/project/{self.p.pk}/"
        self.client.get(url)
        with CaptureQueriesContext(connection) as one:
            self.client.get(url)
        for _ in range(8):
            self.create_request("mentor", True)
        with CaptureQueriesContext(connection) as many:
            page = self.client.get(url)
        self.assertContains(page, 'value="support_assign"', count=9)
        self.assertLessEqual(len(many), len(one) + 1)

    def test_signing_needs_correction_retains_old_version_and_blocks_contract(self):
        project = Project.objects.create(
            title="重交材料", student=self.student, mentor=self.mentor, stage="passed"
        )

        def action(user, key, **data):
            return self.perform(user, "life_" + key, data, project)

        self.assertEqual(
            action(
                self.student,
                "submit_signing",
                roadmap=upload("路线图.docx"),
                members=upload("团队.pdf"),
                budget=upload("原计划.xlsx"),
            ).status_code,
            302,
        )
        old = project.signing.budget
        team_id = project.signing.members_id
        self.assertContains(self.page(self.w, project), "原计划.xlsx")
        for user in (self.x, self.mentor, self.student, self.demo_w):
            self.assertIn(action(user, "return_signing", reason="请修改").status_code, (403, 404))
        self.assertEqual(action(self.w, "return_signing", reason="请补入场地费用").status_code, 302)
        student = self.page(self.student, project)
        self.assertContains(student, "请补入场地费用")
        self.assertContains(student, 'value="life_correct_signing"')
        self.assertNotContains(self.page(self.w, project), 'value="life_register_contract"')
        self.assertEqual(
            action(self.w, "register_contract", signed="on", contract_date=self.today).status_code, 403
        )
        self.assertEqual(action(self.w, "return_signing", reason="重复").status_code, 403)
        record = project.signing_corrections.get()
        self.assertEqual(action(self.student, "correct_signing", correction_id=record.pk).status_code, 422)
        self.assertEqual(
            action(
                self.student, "correct_signing", correction_id=record.pk + 1, budget=upload("错版.xlsx")
            ).status_code,
            422,
        )
        self.assertEqual(
            action(
                self.student, "correct_signing", correction_id=record.pk, budget=upload("新计划.xlsx")
            ).status_code,
            302,
        )
        project.refresh_from_db()
        self.assertEqual(project.signing.members_id, team_id)
        self.assertNotEqual(project.signing.budget_id, old.pk)
        self.assertEqual(record.budget_id, old.pk)
        self.assertEqual(project.attachment_set.count(), 4)
        self.assertEqual(
            action(
                self.student, "correct_signing", correction_id=record.pk, budget=upload("重复.xlsx")
            ).status_code,
            403,
        )
        staff = self.page(self.w, project)
        self.assertContains(staff, "签署材料第 1 版 · 已退回")
        self.assertContains(staff, "签署材料第 2 版")
        self.assertContains(staff, "新计划.xlsx")
        for user in (self.w, self.x, self.student):
            self.assertEqual(
                support.visible_attachments(Attachment.objects.filter(project=project), user).count(), 4
            )
        for user in (self.mentor, self.other, self.demo_w):
            self.assertFalse(
                support.visible_attachments(Attachment.objects.filter(project=project), user).exists()
            )
        self.assertEqual(
            action(self.w, "register_contract", signed="on", contract_date=self.today).status_code, 302
        )
        self.assertEqual(action(self.w, "return_signing", reason="已签署").status_code, 403)
        self.assertEqual(project.funding_records.count(), 1)
        self.assertEqual(project.signing_corrections.filter(corrected_at=None).count(), 0)

    def test_cross_workspace_lists_search_direct_access_attachments_and_services(self):
        report = {"month": self.month(), "progress": "报告正文", "next_steps": "下次验证"}
        support.perform(
            self.p, self.student, "support_month_submit", report, {"attachment": upload("正式附件.pdf")}
        )
        support.perform(
            self.demo,
            self.demo_student,
            "support_month_submit",
            {**report, "month": "2026-04"},
            {"attachment": upload("样例附件.pdf")},
        )
        for user, allowed, blocked in (
            (self.w, self.p, self.demo),
            (self.x, self.p, self.demo),
            (self.mentor, self.p, self.demo),
            (self.demo_x, self.demo, self.p),
            (self.demo_w, self.demo, self.p),
            (self.demo_mentor, self.demo, self.p),
            (self.student, self.p, self.demo),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(list(visible_projects(user)), [allowed])
                self.assertNotContains(self.client.get("/", {"q": blocked.title}), blocked.title + "<")
                self.assertEqual(self.client.get("/", {"q": blocked.title}).context["all_count"], 0)
                self.assertEqual(self.client.get(f"/project/{blocked.pk}/").status_code, 404)
                self.assertEqual(
                    self.client.get(f"/files/{blocked.attachment_set.get().pk}/").status_code, 404
                )
                self.assertEqual(
                    self.client.post(f"/project/{blocked.pk}/act/", {"action": "life_close"}).status_code, 404
                )
                self.assertEqual(life.details(blocked, user), [])
                self.assertEqual(support.details(blocked, user), [])
                self.assertEqual(life.actions(blocked, user), [])
                self.assertEqual(support.actions(blocked, user), [])
        req = self.create_request()
        with self.assertRaises(PermissionDenied):
            support.perform(self.p, self.demo_w, "support_reply", {"request_id": req.pk, "note": "错区"}, {})
        self.assertEqual(req.records.count(), 1)
        self.assertNotContains(self.page(self.w, self.p), "演示日期")
        self.assertEqual(self.client.get("/kit/").status_code, 404)

    def test_project_and_guidance_mentor_choices_never_cross_spaces(self):
        p = Project.objects.create(title="试用样例 · 正式登记", student=self.student, stage="submitted")
        page = self.page(self.x, p)
        self.assertContains(page, self.mentor.username)
        self.assertNotContains(page, self.demo_mentor.username)
        for user in (self.demo_mentor, self.other, self.w):
            r = self.perform(self.x, "assign_project_mentor", {"mentor": user.pk}, p)
            self.assertEqual(r.status_code, 422)
            p.refresh_from_db()
            self.assertIsNone(p.mentor_id)
        self.assertEqual(
            self.perform(self.x, "assign_project_mentor", {"mentor": self.mentor.pk}, p).status_code, 302
        )
        req = self.create_request(kind="mentor")
        page = self.page(self.w, self.p)
        self.assertContains(page, self.temp.username)
        self.assertNotContains(page, self.demo_mentor.username)
        self.assertEqual(
            self.perform(
                self.w,
                "support_assign",
                {
                    "request_id": req.pk,
                    "material_version": 1,
                    "mentor": self.demo_mentor.pk,
                    "note": "资料",
                },
            ).status_code,
            422,
        )
        self.assertFalse(req.guidance.exists())
        self.assertEqual(self.page(self.demo_mentor, self.p).status_code, 404)

    def test_production_uses_real_date_even_with_a_legacy_clock_value(self):
        self.p.sim_date = date(2099, 1, 1)
        self.p.save(update_fields=["sim_date"])
        self.assertEqual(current_day(self.p), self.today)
        for user in (self.student, self.x, self.w, self.mentor):
            self.assertNotContains(self.page(user, self.p), "模拟日期")
            resp = self.client.post(f"/project/{self.p.pk}/date/", {"date": "2099-07-10"})
            self.assertEqual(resp.status_code, 403)
        self.assertFalse(self.p.reviews.exists())
        self.client.force_login(self.demo_w)
        self.assertEqual(
            self.client.post(f"/project/{self.p.pk}/date/", {"date": "2099-07-10"}).status_code, 404
        )
        for _ in range(2):
            self.client.post(f"/project/{self.demo.pk}/date/", {"date": "2026-07-10"})
        self.assertEqual(self.demo.reviews.count(), 1)
        self.assertEqual(self.demo.event_set.filter(note__startswith="调整本项目").count(), 1)

    def test_private_application_versions_do_not_become_center_attachments(self):
        p = Project.objects.create(student=self.student, title="未发布的材料")
        life.perform(
            p,
            self.student,
            "life_save_draft",
            {"support": "实验室"},
            {"ppt": upload("未采用的草稿.pptx"), "team": upload("已提交的团队材料.docx")},
        )
        old = p.attachment_set.get(original_name="未采用的草稿.pptx")
        life.perform(
            p,
            self.student,
            "life_save_draft",
            {"support": "实验室", "title": "改过的标题"},
            {"ppt": upload("最终提交.pptx")},
        )
        life.perform(p, self.student, "life_submit", {}, {})
        p.refresh_from_db()
        self.assertEqual(p.title, "改过的标题")
        for office in (self.x, self.w):
            page = self.page(office, p)
            self.assertNotContains(page, "未采用的草稿.pptx")
            self.assertContains(page, "最终提交.pptx")
            self.assertEqual(self.client.get(f"/files/{old.pk}/").status_code, 404)
        self.assertEqual(self.page(self.other, p).status_code, 404)
        self.assertEqual(self.client.get(f"/files/{old.pk}/").status_code, 404)
        self.assertEqual(support.visible_attachments(Attachment.objects.all(), self.student).count(), 3)

    def test_new_project_token_conflict_and_form_errors(self):
        self.client.force_login(self.student)
        data = {"title": "新项目", "token": str(uuid4())}
        self.client.post("/new/", data)
        self.client.post("/new/", data)
        p = Project.objects.get(title="新项目")
        self.assertEqual(p.event_set.count(), 1)
        response = self.perform(
            self.student,
            "life_save_draft",
            {"support": "保留用户输入", "ppt": upload("错误.bad"), "team": upload("文件.txt"), "version": 0},
            p,
        )
        self.assertContains(response, "保留用户输入", status_code=422)
        self.assertContains(response, "重新选择", status_code=422)
        self.assertFalse(p.attachment_set.exists())
        self.assertEqual(
            self.perform(self.student, "life_save_draft", {"support": "新版本", "version": 0}, p).status_code,
            302,
        )
        conflict = self.perform(self.student, "life_save_draft", {"support": "旧页面内容", "version": 0}, p)
        self.assertContains(conflict, "本次未保存", status_code=409)
        self.assertEqual(Application.objects.get(project=p).support, "新版本")

    def test_real_month_validation_and_rejection_preserve_the_full_history(self):
        self.p.stage = "angel"
        self.p.save(update_fields=["stage"])
        data = {"month": self.month(), "progress": "第一版进度", "next_steps": "第一版计划"}
        for month in (
            "2026-99",
            "0000-01",
            (self.today - timedelta(days=250)).strftime("%Y-%m"),
            (self.today + timedelta(days=40)).strftime("%Y-%m"),
        ):
            with self.assertRaises(ValidationError):
                support.perform(self.p, self.student, "support_month_submit", {**data, "month": month}, {})
        support.perform(self.p, self.student, "support_month_submit", data, {"attachment": upload("v1.pdf")})
        report = self.p.monthly_reports.get()
        support.perform(
            self.p,
            self.mentor,
            "support_month_review",
            {"report_id": report.pk, "outcome": "reject", "note": "请补充验证数据"},
            {},
        )
        self.assertContains(self.page(self.student, self.p), "请补充验证数据")
        self.assertEqual(dashboard.board(self.student, {})["task_count"], 1)
        new = {"report_id": report.pk, "progress": "更新后的数据", "next_steps": "继续"}
        for user in (self.other, self.w, self.mentor):
            with self.assertRaises(PermissionDenied):
                support.perform(self.p, user, "support_month_resubmit", new, {})
        support.perform(self.p, self.student, "support_month_resubmit", new, {"attachment": upload("v2.pdf")})
        with self.assertRaises(PermissionDenied):
            support.perform(self.p, self.student, "support_month_resubmit", new, {})
        report.refresh_from_db()
        self.assertEqual(report.progress, "第一版进度")
        self.assertEqual(report.status, MonthlyReport.Status.REJECTED)
        self.assertEqual(report.attachment.original_name, "v1.pdf")
        updated = self.p.monthly_reports.get(version=2)
        self.assertEqual(updated.attachment.original_name, "v2.pdf")
        self.assertEqual(updated.status, MonthlyReport.Status.PENDING)
        self.assertEqual(dashboard.board(self.student, {})["task_count"], 0)
        self.assertEqual(dashboard.board(self.mentor, {})["task_count"], 1)
        self.assertNotIn("support_month_resubmit", [a["key"] for a in support.actions(self.p, self.student)])

    def test_guidance_requires_feedback_on_current_material(self):
        req = self.create_request(kind="mentor")
        args = {"request_id": req.pk}
        support.perform(
            self.p,
            self.w,
            "support_assign",
            {**args, "mentor": self.temp.pk, "note": "第一版", "material_version": 1},
            {},
        )
        support.perform(
            self.p,
            self.temp,
            "support_feedback",
            {**args, "assignment_id": req.guidance.get().pk, "note": "第一版反馈"},
            {},
        )
        support.perform(self.p, self.w, "support_return", {**args, "note": "请补新数据"}, {})
        support.perform(self.p, self.student, "support_supplement", {**args, "note": "已补"}, {})
        with self.assertRaises(PermissionDenied):
            support.perform(self.p, self.w, "support_implement", {**args, "note": "不应落实"}, {})
        self.assertEqual(dashboard.board(self.w, {})["task_count"], 1)

    def test_wenhui_can_route_angel_support_to_formal_approval(self):
        self.p.stage = "angel"
        self.p.save(update_fields=["stage"])
        req = self.create_request()
        data = {"request_id": req.pk, "material_version": 1, "note": "场地预算需核对"}
        for user in (self.student, self.x, self.mentor, self.demo_w):
            with self.assertRaises(PermissionDenied):
                support.perform(self.p, user, "support_require_approval", data, {})
        support.perform(self.p, self.w, "support_require_approval", data, {})
        req.refresh_from_db()
        self.assertTrue(req.requires_approval)
        with self.assertRaises(PermissionDenied):
            support.perform(self.p, self.w, "support_implement", data, {})
        support.perform(self.p, self.w, "support_approve", {**data, "outcome": "approve"}, {})
        req.refresh_from_db()
        self.assertEqual(req.status, SupportRequest.Status.HANDLING)
        support.perform(self.p, self.w, "support_implement", data, {})
        req.refresh_from_db()
        self.assertEqual(req.status, SupportRequest.Status.IMPLEMENTED)

    def test_dashboard_queries_do_not_scale_with_number_of_projects(self):
        role(self.w)
        with CaptureQueriesContext(connection) as first:
            board = dashboard.board(self.w, {})
        self.assertEqual(board["all_count"], 1)
        self.assertEqual(board["task_count"], 0)
        Project.objects.bulk_create(
            [
                Project(
                    student=self.student,
                    mentor=self.mentor,
                    title=f"批量项目 {n}",
                    stage="pre",
                    contract_date=self.today,
                )
                for n in range(45)
            ]
        )
        with CaptureQueriesContext(connection) as many:
            board = dashboard.board(self.w, {})
        self.assertEqual(board["all_count"], 46)
        self.assertEqual(len(many), len(first))
        self.assertLessEqual(len(many), 4)
        self.client.force_login(self.w)
        self.assertEqual(len(self.client.get("/?page=2").context["projects"]), 15)
        self.assertEqual(self.client.get("/?scope=todo").context["projects"], [])
        self.assertEqual(self.client.get("/?q=批量&stage=pre").context["all_count"], 45)

    def test_reopened_meeting_requires_new_confirmations_even_if_time_unchanged(self):
        life.tick(self.p, self.today)
        review = Review.objects.get(project=self.p)
        session = timezone.localtime().replace(microsecond=0, second=0) - timedelta(hours=1)
        args = {
            "review_id": review.pk,
            "meeting_at": session.strftime("%Y-%m-%dT%H:%M"),
            "location": "会议室 A",
        }
        self.perform(self.mentor, "life_review_schedule", args)
        review.refresh_from_db()
        old = {"review_id": review.pk, "proposal": life.proposal_token(review), "version": 1}
        self.assertEqual(self.perform(self.student, "life_review_confirm_student", old).status_code, 302)
        self.assertEqual(self.perform(self.mentor, "life_review_confirm_mentor", old).status_code, 302)
        self.assertEqual(self.perform(self.w, "life_review_organize", {**old, "version": 3}).status_code, 302)
        self.perform(self.mentor, "life_review_schedule", {**args, "location": "会议室 B"})
        review.refresh_from_db()
        self.assertIsNone(review.student_confirmed_at)
        self.assertIsNone(review.director_confirmed_at)
        self.assertIsNone(review.organized_at)
        self.assertNotEqual(life.proposal_token(review), old["proposal"])
        self.assertEqual(self.perform(self.student, "life_review_confirm_student", old).status_code, 422)
        self.assertContains(self.page(self.student, self.p), "会议室 B")
        self.assertNotIn("life_review_decide", [a["key"] for a in life.actions(self.p, self.mentor)])

    def test_pitch_can_move_but_future_meetings_cannot_have_a_decision(self):
        p = Project.objects.create(title="一次评审", student=self.student)
        life.perform(
            p,
            self.student,
            "life_save_draft",
            {"support": "无"},
            {"ppt": upload("申请.pptx"), "team": upload("成员.pdf")},
        )
        life.perform(p, self.student, "life_submit", {}, {})
        future = (self.today + timedelta(days=3)).isoformat()
        initial = {"meeting_at": future + "T10:00", "location": "路演厅"}
        life.perform(p, self.x, "life_schedule_pitch", initial, {})
        with self.assertRaises(PermissionDenied):
            life.perform(p, self.x, "life_pitch_decide", {"decision": "pass", "rationale": "提前决定"}, {})
        self.assertContains(self.page(self.student, p), "路演厅")
        self.assertNotContains(self.page(self.x, p), 'value="life_pitch_decide"')
        life.perform(
            p, self.x, "life_reschedule_pitch", {"meeting_at": future + "T16:00", "location": "报告厅"}, {}
        )
        self.assertEqual(p.pitch_rounds.count(), 1)
        page = self.page(self.student, p)
        self.assertContains(page, "16:00")
        self.assertContains(page, "报告厅")
        self.assertEqual(p.pitch_rounds.get().decision, "")
        self.assertNotIn(
            "life_pitch_decide",
            [
                task.anchor
                for task in dashboard.summary(dashboard.projects_for(self.x).get(pk=p.pk), self.x)["tasks"]
            ],
        )

    def test_archiving_with_unfinished_items_requires_recorded_disposition(self):
        self.create_request()
        self.p.stage = "graduating"
        self.p.save(update_fields=["stage"])
        self.p.reviews.create(
            number=1,
            kind=Review.Kind.THREE_MONTH,
            due_on=self.today,
            decision=Review.Decision.GRADUATE,
            decided_by=self.mentor,
        )
        with self.assertRaisesMessage(ValidationError, "处置方式"):
            life.perform(self.p, self.w, "life_close", {}, {})
        self.assertFalse(hasattr(self.p, "closure"))
        life.perform(self.p, self.w, "life_close", {"check_note": "未结会议室需求已交接。"}, {})
        self.assertEqual(self.p.stage, "closed")
        self.assertNotContains(self.page(self.student, self.p), "讨论室")
        self.assertContains(self.page(self.w, self.p), "未结会议室需求已交接")
