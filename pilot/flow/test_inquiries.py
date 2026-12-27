from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .chat_context import context
from .core import DemoAccount, Project
from .inquiries import board, recipient, submit
from .inquiry_models import Inquiry


@override_settings(PILOT_DEMO=True, PILOT_XIAOYA_USERNAME="xiaoya", PILOT_WENHUI_USERNAME="wenhui")
class InquiryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name in ("student", "peer", "mentor", "xiaoya", "wenhui", "demo_student", "demo_xiaoya"):
            user = User.objects.create_user(name)
            key = name.removeprefix("demo_")
            user.groups.add(Group.objects.get_or_create(name="student" if key == "peer" else key)[0])
            if name.startswith("demo_"):
                DemoAccount.objects.create(user=user, key=key)
            setattr(cls, name, user)
        cls.p = Project.objects.create(student=cls.student, title="未提交草稿私有标题")

    def test_confirmed_question_only_and_duplicate_nonce(self):
        question = "我要先提供哪些材料？"
        item = submit(self.student, self.p, question, "a" * 32)
        self.assertIsNone(item.project_id)
        self.assertEqual(item.recipient_role, "xiaoya")
        self.assertEqual(item.pk, submit(self.student, self.p, question, "A" * 32).pk)
        self.assertEqual(Inquiry.objects.count(), 1)
        with self.assertRaises(ValidationError):
            submit(self.student, self.p, "另一条问题", "a" * 32)
        self.p.stage = "submitted"
        self.p.save()
        row = board(self.xiaoya)["inquiry_pending"][0]
        self.assertEqual(row["question"], question)
        self.assertIsNone(row["visible_project"])
        self.assertNotIn("nonce", row)
        self.assertNotIn(self.p.title, str(row))
        self.assertFalse(board(self.wenhui)["inquiry_pending"])
        self.assertFalse(board(self.peer)["inquiry_pending"])
        self.assertFalse(board(self.mentor))

    def test_stage_changed_and_wrong_owner_and_invalid_input(self):
        with self.assertRaises(PermissionDenied):
            submit(self.peer, self.p, "不是我的项目", "b" * 32)
        with self.assertRaises(PermissionDenied):
            submit(self.mentor, None, "导师不能转交", "b" * 32)
        for text, nonce in ((" ", "a" * 32), ("问题", "zzz"), ("长" * 2001, "9" * 32)):
            with self.assertRaises(ValidationError):
                submit(self.student, None, text, nonce)
        Project.objects.filter(pk=self.p.pk).update(stage="pre")
        with self.assertRaises(ValidationError):
            submit(self.student, self.p, "错误收件人", "a" * 32)
        self.assertFalse(Inquiry.objects.exists())

    def test_demo_isolation_and_csrf(self):
        item = submit(self.demo_student, None, "演示问题", "c" * 32)
        self.assertFalse(board(self.xiaoya)["inquiry_pending"])
        self.assertTrue(board(self.demo_xiaoya)["inquiry_pending"])
        url = reverse("reply_inquiry", args=[item.pk])
        self.client.force_login(self.xiaoya)
        self.assertEqual(self.client.post(url, {"answer": "wrong workspace"}).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.demo_xiaoya)
        self.assertEqual(csrf.post(url, {"answer": "no csrf"}).status_code, 403)
        with self.settings(PILOT_DEMO=False):
            self.assertFalse(board(self.demo_xiaoya))
            with self.assertRaises(PermissionDenied):
                submit(self.demo_student, None, "禁用", "f" * 32)

    def test_inquiry_rejects_changed_project_even_when_teacher_is_unchanged(self):
        self.p.stage = "pre"
        self.p.save()
        Project.objects.filter(pk=self.p.pk).update(version=self.p.version + 1)
        with self.assertRaises(ValidationError):
            submit(self.student, self.p, "提交时项目已更新", "a" * 32)
        self.assertFalse(Inquiry.objects.exists())

    def test_only_assigned_seat_can_reply_first_answer_wins(self):
        self.p.stage = "passed"
        self.p.save()
        item = submit(self.student, self.p, "签约时间如何确认？", "d" * 32)
        self.assertEqual(recipient(self.p), "文慧老师")
        self.assertEqual(board(self.wenhui)["inquiry_pending"][0]["visible_project"], self.p.pk)
        url = reverse("reply_inquiry", args=[item.pk])
        for user, code in ((self.student, 403), (self.mentor, 403), (self.xiaoya, 404)):
            self.client.force_login(user)
            self.assertEqual(self.client.post(url, {"answer": "wrong role"}).status_code, code)
        self.client.force_login(self.wenhui)
        self.assertEqual(self.client.get(url).status_code, 405)
        for reply in (" ", "长" * 3001):
            self.client.post(url, {"answer": reply})
        self.assertTrue(board(self.student)["inquiry_pending"])
        response = self.client.post(url, {"answer": "请先提交三份材料。"})
        self.assertRedirects(response, reverse("home") + "#inquiries", fetch_redirect_response=False)
        self.client.post(url, {"answer": "不应覆盖"})
        item.refresh_from_db()
        self.assertEqual(item.answered_by, self.wenhui)
        self.assertEqual(item.answer, "请先提交三份材料。")
        self.assertFalse(board(self.student)["inquiry_pending"])
        self.assertEqual(board(self.student)["inquiry_answered"][0]["answer"], item.answer)
        self.assertFalse(board(self.peer)["inquiry_answered"])
        self.p.refresh_from_db()
        self.assertEqual(self.p.stage, "passed")

    def test_home_routes_questions_and_replies_without_sharing_drafts(self):
        item = submit(self.student, self.p, "待答问题文本", "a" * 32)
        for user in (self.peer, self.wenhui, self.mentor, self.demo_xiaoya):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(reverse("home")), item.question)
        self.client.force_login(self.xiaoya)
        staff = self.client.get(reverse("home"))
        self.assertContains(staff, item.question)
        self.assertNotContains(staff, self.p.title)
        summary = context(None, self.xiaoya, "center", "overview")
        self.assertIn("1 条学生提问", summary["summary"])
        self.assertNotIn(item.question, str(summary))
        reply = "工作台可以下载申请模板。"
        self.client.post(reverse("reply_inquiry", args=[item.pk]), {"answer": reply})
        self.client.force_login(self.student)
        student = self.client.get(reverse("home"))
        self.assertContains(student, reply)
        self.assertNotContains(student, "发送答复")

    def test_older_question_answered_last_heads_both_boards(self):
        items = [submit(self.student, None, f"问题 {i}", f"{i:032x}") for i in range(10)]
        Inquiry.objects.exclude(pk=items[0].pk).update(
            answer="先回复", answered_by=self.xiaoya, answered_at=timezone.now()
        )
        self.client.force_login(self.xiaoya)
        self.client.post(reverse("reply_inquiry", args=[items[0].pk]), {"answer": "最新回复"})
        expected = [items[0].pk, *(row.pk for row in reversed(items[1:]))]
        for user in (self.student, self.xiaoya):
            page_one = board(user)["inquiry_answered"]
            page_two = board(user, {"replied": "2"})["inquiry_answered"]
            self.assertEqual(page_one[0]["answer"], "最新回复")
            self.assertEqual([row["id"] for row in (*page_one, *page_two)], expected)

    def test_paginated_html_escapes_student_input(self):
        for i in range(10):
            submit(self.student, None, f"<script>正文{i}</script>", f"{i:032x}")
        fields = board(self.xiaoya, {"waiting": "2"})
        self.assertEqual(len(fields["inquiry_pending"]), 2)
        html = render_to_string("inquiries.html", fields, request=RequestFactory().get("/?waiting=2"))
        self.assertIn("&lt;script&gt;正文9", html)
        self.assertNotIn("<script>", html)
        self.assertIn("waiting=1", html)
        self.assertIn("发送答复", html)
        self.assertNotIn(
            "发送答复",
            render_to_string("inquiries.html", board(self.student), request=RequestFactory().get("/")),
        )
