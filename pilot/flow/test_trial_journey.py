from datetime import date
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import DemoAccount, Project
from .support_models import SupportRequest


@override_settings(
    ALLOWED_HOSTS=["testserver", "localhost"],
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    PILOT_WENHUI_USERNAME="wenhui",
    PILOT_DEMO=True,
)
class TrialJourneyTests(TestCase):
    password = "synthetic-test-account-pass"

    @classmethod
    def setUpTestData(cls):
        cls.users = {}
        for username in (
            "student",
            "student2",
            "xiaoya",
            "wenhui",
            "mentor",
            "mentor2",
            "unassigned_mentor",
        ):
            role = {"student2": "student", "mentor2": "mentor", "unassigned_mentor": "mentor"}.get(
                username, username
            )
            group, _ = Group.objects.get_or_create(name=role)
            user = get_user_model().objects.create_user(username=username, password=cls.password)
            user.groups.add(group)
            if username != "unassigned_mentor":
                DemoAccount.objects.create(user=user, key=username)
            cls.users[username] = user

    def setUp(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))

    def login(self, username):
        response = self.client.post(reverse("login"), {"username": username, "password": self.password})
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def upload(self, filename):
        return SimpleUploadedFile(filename, filename.encode("utf-8"))

    def url(self, project, name="project"):
        return reverse(name, args=(project.pk,))

    def post_action(self, project, key, data=None):
        data = data or {}
        page = self.client.get(self.url(project))
        self.assertEqual(page.status_code, 200)
        available = [
            item["form"]
            for item in page.context["actions"]
            if item["key"] == key
            and all(
                data.get(field, item["form"].initial.get(field)) == item["form"].initial.get(field)
                for field in ("request_id", "review_id")
            )
        ]
        self.assertEqual(len(available), 1, f"Action {key} should be available exactly once")
        hidden = {field.name: field.value() for field in available[0].hidden_fields()}
        response = self.client.post(
            self.url(project, "act"),
            {"action": key, "version": page.context["project"].version, **hidden, **data},
        )
        self.assertRedirects(response, self.url(project), fetch_redirect_response=False)
        project.refresh_from_db()
        return self.client.get(self.url(project))

    def test_full_project_journey_and_role_scoped_documents(self):
        title = "试用集成测试 · 虚构绿芽"
        self.login("student")
        response = self.client.post(reverse("new"), {"title": title, "token": uuid4()})
        project = Project.objects.get(title=title)
        project.sim_date = date(2026, 4, 10)
        project.save(update_fields=["sim_date"])
        self.assertRedirects(response, self.url(project), fetch_redirect_response=False)
        self.post_action(
            project,
            "life_save_draft",
            {
                "support": "申请阶段仅中心和负责人可见的诉求",
                "ppt": self.upload("绿芽申请.pptx"),
                "team": self.upload("绿芽团队.pdf"),
            },
        )
        pitch_file = project.attachment_set.get(original_name="绿芽申请.pptx")
        self.login("xiaoya")
        self.assertNotContains(self.client.get(reverse("home")), title)
        self.assertEqual(self.client.get(self.url(project)).status_code, 404)
        self.assertEqual(self.client.get(reverse("file", args=(pitch_file.pk,))).status_code, 404)
        self.login("student")
        self.post_action(project, "life_submit")
        self.assertEqual(project.stage, "submitted")
        self.assertEqual(
            self.client.post(
                self.url(project, "act"), {"action": "life_submit", "version": project.version}
            ).status_code,
            403,
        )
        self.login("xiaoya")
        response = self.client.post(
            self.url(project, "act"),
            {
                "action": "assign_project_mentor",
                "mentor": self.users["mentor"].pk,
                "version": project.version,
            },
        )
        self.assertRedirects(response, self.url(project), fetch_redirect_response=False)
        project.refresh_from_db()
        self.assertEqual(project.mentor, self.users["mentor"])

        for round_number, decision in enumerate(("revise", "revise", "pass"), start=1):
            self.login("xiaoya")
            self.assertContains(self.client.get(reverse("home")), title)
            self.post_action(
                project, "life_schedule_pitch", {"meeting_at": f"2026-04-{round_number:02d}T14:00"}
            )
            rationale = f"第 {round_number} 轮会议理由"
            self.post_action(project, "life_pitch_decide", {"decision": decision, "rationale": rationale})
            self.login("student")
            page = self.client.get(self.url(project))
            self.assertContains(page, rationale)
            if decision == "revise":
                self.post_action(
                    project,
                    "life_submit_revision",
                    {
                        "note": f"第 {round_number} 次补件说明",
                        "material": self.upload(f"补件-{round_number}.pdf"),
                    },
                )
        self.assertEqual(project.stage, "passed")
        history = self.client.get(self.url(project))
        for round_number in (1, 2, 3):
            self.assertContains(history, f"第 {round_number} 轮会议理由")
        self.assertContains(history, "补件-2.pdf")
        self.post_action(
            project,
            "life_submit_signing",
            {
                "roadmap": self.upload("路线图.pdf"),
                "budget": self.upload("用款.xlsx"),
                "members": self.upload("成员.pdf"),
            },
        )
        self.login("wenhui")
        self.post_action(
            project,
            "life_register_contract",
            {
                "signed": "on",
                "contract_date": "2026-04-10",
                "check_note": "双方签署已核对",
            },
        )
        self.assertEqual(project.stage, "pre")

        self.login("student2")
        self.assertNotContains(self.client.get(reverse("home")), title)
        self.assertEqual(self.client.get(self.url(project)).status_code, 404)
        self.assertEqual(self.client.get(reverse("file", args=(pitch_file.pk,))).status_code, 404)
        self.assertEqual(
            self.client.post(self.url(project, "act"), {"action": "life_save_draft"}).status_code, 404
        )

        self.login("student")
        owner_download = self.client.get(reverse("file", args=(pitch_file.pk,)))
        self.assertEqual(owner_download.status_code, 200)
        self.assertEqual(b"".join(owner_download.streaming_content), "绿芽申请.pptx".encode())
        self.post_action(
            project,
            "support_save_draft",
            {
                "category": "mentor",
                "subject": "实验指导",
                "description": "导师页面不可见的学生需求原文",
                "attachment": self.upload("共享实验说明.txt"),
            },
        )
        guidance = project.support_requests.get(subject="实验指导")
        self.post_action(project, "support_submit", {"request_id": guidance.pk})
        self.post_action(
            project,
            "support_save_draft",
            {
                "category": "venue",
                "subject": "内部场地需求",
                "description": "准备预约内部场地",
                "attachment": self.upload("不共享的场地附件.txt"),
            },
        )
        venue = project.support_requests.get(subject="内部场地需求")
        self.post_action(project, "support_submit", {"request_id": venue.pk})
        self.login("wenhui")
        self.assertEqual(
            self.client.post(self.url(project, "act"), {"action": "life_close"}).status_code, 403
        )
        self.post_action(
            project,
            "support_assign",
            {
                "request_id": guidance.pk,
                "mentor": self.users["mentor2"].pk,
                "material_version": 1,
                "note": "请评估实验设计",
                "share_attachment": "on",
            },
        )
        assignment = guidance.guidance.get()
        shared_file = guidance.materials.get().attachment
        private_file = venue.materials.get().attachment
        self.login("unassigned_mentor")
        self.assertNotContains(self.client.get(reverse("home")), title)
        self.assertEqual(self.client.get(self.url(project)).status_code, 404)
        self.assertEqual(self.client.get(reverse("file", args=(shared_file.pk,))).status_code, 404)
        self.assertEqual(
            self.client.post(
                self.url(project, "act"),
                {
                    "action": "support_feedback",
                    "request_id": guidance.pk,
                    "assignment_id": assignment.pk,
                    "note": "未指派导师不可反馈",
                },
            ).status_code,
            404,
        )

        self.login("mentor2")
        mentor_page = self.client.get(self.url(project))
        self.assertContains(mentor_page, "请评估实验设计")
        self.assertContains(mentor_page, "共享实验说明.txt")
        self.assertNotContains(mentor_page, "导师页面不可见的学生需求原文")
        self.assertNotContains(mentor_page, "内部场地需求")
        self.assertNotContains(mentor_page, "绿芽申请.pptx")
        self.assertEqual({action["key"] for action in mentor_page.context["actions"]}, {"support_feedback"})
        self.assertEqual(self.client.get(reverse("file", args=(private_file.pk,))).status_code, 404)
        self.assertEqual(self.client.get(reverse("file", args=(pitch_file.pk,))).status_code, 404)
        mentor_download = self.client.get(reverse("file", args=(shared_file.pk,)))
        self.assertEqual(mentor_download.status_code, 200)
        self.assertEqual(b"".join(mentor_download.streaming_content), "共享实验说明.txt".encode())
        self.post_action(
            project,
            "support_feedback",
            {
                "request_id": guidance.pk,
                "assignment_id": assignment.pk,
                "note": "先验证一轮小样本",
            },
        )

        self.login("wenhui")
        page = self.client.get(self.url(project))
        self.assertContains(page, "先验证一轮小样本")
        self.post_action(project, "support_reply", {"request_id": guidance.pk, "note": "正在协调小样本试验"})
        guidance.refresh_from_db()
        self.assertEqual(guidance.status, SupportRequest.Status.HANDLING)
        self.post_action(project, "support_implement", {"request_id": guidance.pk, "note": "试验安排已确认"})
        guidance.refresh_from_db()
        self.assertEqual(guidance.status, SupportRequest.Status.IMPLEMENTED)
        self.assertEqual(project.stage, "pre")

        clock_url = self.url(project, "clock")
        self.assertRedirects(self.client.post(clock_url, {"date": "2026-07-09"}), self.url(project))
        self.assertFalse(project.reviews.exists())
        for _ in range(2):
            self.assertRedirects(self.client.post(clock_url, {"date": "2026-07-10"}), self.url(project))
        review = project.reviews.get()
        self.login("mentor")
        self.post_action(
            project, "life_review_schedule", {"review_id": review.pk, "meeting_at": "2026-07-10T15:00"}
        )
        self.post_action(project, "life_review_confirm_mentor", {"review_id": review.pk})
        self.login("wenhui")
        self.assertNotContains(self.client.get(self.url(project)), "确认组织三个月复核")
        self.assertEqual(
            self.client.post(
                self.url(project, "act"),
                {
                    "action": "life_review_organize",
                    "review_id": review.pk,
                    "version": project.version,
                },
            ).status_code,
            403,
        )
        self.login("student")
        self.post_action(project, "life_review_confirm_student", {"review_id": review.pk})
        self.login("wenhui")
        self.post_action(project, "life_review_organize", {"review_id": review.pk})
        self.login("mentor2")
        guidance_only = self.client.get(self.url(project))
        self.assertEqual(guidance_only.status_code, 200)
        self.assertNotIn("life_review_decide", {action["key"] for action in guidance_only.context["actions"]})
        self.assertEqual(
            self.client.post(
                self.url(project, "act"),
                {
                    "action": "life_review_decide",
                    "review_id": review.pk,
                    "decision": "graduate",
                    "version": project.version,
                    "rationale": "指导导师没有阶段评审权限",
                },
            ).status_code,
            403,
        )
        self.login("mentor")
        self.post_action(
            project,
            "life_review_decide",
            {
                "review_id": review.pk,
                "decision": "graduate",
                "rationale": "试验验证完成且具备毕业条件",
            },
        )
        self.assertEqual(project.stage, "graduating")
        self.assertEqual(
            self.client.post(self.url(project, "act"), {"action": "life_close"}).status_code, 403
        )
        self.login("wenhui")
        review_page = self.client.get(self.url(project))
        self.assertContains(review_page, "试验验证完成且具备毕业条件")
        self.assertContains(review_page, "结项核对时的未结需求")
        self.assertContains(review_page, "内部场地需求")
        self.post_action(project, "life_close", {"check_note": "未结场地需求已与团队完成线下交接"})
        self.assertEqual(project.stage, "closed")
        self.assertEqual(project.closure.checked_by, self.users["wenhui"])
        self.assertEqual(
            self.client.post(self.url(project, "act"), {"action": "life_close"}).status_code, 403
        )
        self.login("student")
        receipt = self.client.get(self.url(project))
        self.assertContains(receipt, "结项回执")
        self.assertNotContains(receipt, "绿芽申请.pptx")
        self.assertEqual(self.client.get(reverse("file", args=(pitch_file.pk,))).status_code, 404)

    @override_settings(PILOT_QUICK=True)
    def test_quick_login_checks_csrf_and_loopback_origin(self):
        login_url = reverse("login")
        quick_url = reverse("quick")
        local = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", REMOTE_ADDR="127.0.0.1")
        remote = Client(enforce_csrf_checks=True, HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.10")
        self.assertTrue(local.get(login_url).context["demo_quick"])
        self.assertFalse(remote.get(login_url).context["demo_quick"])
        self.assertEqual(local.post(quick_url, {"username": "student"}).status_code, 403)
        token = remote.cookies["csrftoken"].value
        self.assertEqual(
            remote.post(quick_url, {"username": "student"}, HTTP_X_CSRFTOKEN=token).status_code, 403
        )
        self.assertNotIn("_auth_user_id", remote.session)
        token = local.cookies["csrftoken"].value
        self.assertRedirects(
            local.post(quick_url, {"username": "student"}, HTTP_X_CSRFTOKEN=token), reverse("home")
        )
        self.assertEqual(local.post(reverse("new"), {"title": "CSRF 拒绝的项目"}).status_code, 403)
        self.assertFalse(Project.objects.exists())
