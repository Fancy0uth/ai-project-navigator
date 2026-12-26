"""Existing teacher tasks with an isolated, synthetic chat provider."""

import json

from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import chat_provider
from .models import AssistantEvent, DemoAccount, MentorQuestion, MonthlyReport, Project, SupportRequest


@override_settings(
    PILOT_ASSISTANTS=True,
    PILOT_DEMO=True,
    PILOT_CHAT_BASE_URL="https://provider.invalid/v1",
    PILOT_CHAT_API_KEY="fake-provider-key",
    PILOT_CHAT_MODEL="teacher-test",
    PILOT_CHAT_SCOPE="demo",
    PILOT_WENHUI_USERNAME="official.w",
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class AssistantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        scope = override_settings(RUNTIME=Path(folder.name), MEDIA_ROOT=Path(folder.name) / "uploads")
        scope.enable()
        cls.addClassCleanup(scope.disable)
        call_command("seed_trial", assistants=True, stdout=StringIO())
        cls.users = {r.key: r.user for r in DemoAccount.objects.select_related("user")}
        cls.formal = User.objects.create_user("official.w")
        cls.formal.groups.add(Group.objects.get(name="wenhui"))
        cls.venue = Project.objects.get(title__contains="青苗实验室")
        cls.need = cls.venue.support_requests.get()
        cls.team = Project.objects.get(title__contains="邻里问答")
        cls.month = cls.team.monthly_reports.first()
        cls.pitch = Project.objects.get(title__contains="回环计划")
        cls.round = cls.pitch.pitch_rounds.last()

    def as_user(self, who):
        self.client.force_login(self.users[who])

    def query(self, kind="support", op="inspect", code=200, **extra):
        project, item = {
            "support": (self.venue, self.need),
            "month": (self.team, self.month),
            "pitch": (self.pitch, self.round),
        }[kind]
        response = self.client.post(
            reverse("assistant", args=[project.pk]),
            {"kind": kind, "op": op, "version": project.version, "id": item.pk, **extra},
        )
        self.assertEqual(response.status_code, code, response.content[:300])
        return response.json()

    def test_scope_csrf_no_auto_generation_and_isolated_demo(self):
        call_command("seed_trial", assistants=True, stdout=StringIO())
        self.assertEqual((DemoAccount.objects.count(), Project.objects.count()), (4, 3))
        self.query(code=403)
        for who in ["student", "mentor", "xiaoya"]:
            self.as_user(who)
            self.query(code=403)
        self.as_user("student")
        page = self.client.get(reverse("project", args=[self.venue.pk]))
        self.assertNotContains(page, "data-assistant")
        self.client.force_login(self.formal)
        self.query(code=403)
        self.assertNotContains(self.client.get("/"), "青苗实验室")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.users["wenhui"])
        self.assertEqual(csrf.post(reverse("assistant", args=[self.venue.pk])).status_code, 403)
        self.as_user("wenhui")
        self.query("month", code=403)
        self.query("pitch", code=403)
        self.query(id=9876543, code=403)
        with patch.object(chat_provider, "complete") as model:
            page = self.client.get(reverse("project", args=[self.venue.pk]))
            self.assertContains(page, "data-assistant")
            self.query()
            model.assert_not_called()
        with self.settings(PILOT_DEMO=False):
            with self.assertRaises(CommandError):
                call_command("seed_trial", assistants=True, stdout=StringIO())

    def test_real_teacher_uses_only_real_data_and_explicit_provider_scope(self):
        student = User.objects.create_user("student.a")
        student.groups.add(Group.objects.get(name="student"))
        p = Project.objects.create(student=student, title="正式项目", stage="pre")
        need = SupportRequest.objects.create(
            project=p, category="other", subject="资料", description="申请公开资料"
        )
        need.materials.create(number=1)
        from . import support

        support.perform(p, student, "support_submit", {"request_id": need.pk}, {})
        self.client.force_login(self.formal)
        url = reverse("assistant", args=[p.pk])
        args = {"kind": "support", "id": need.pk, "version": 0}
        body = self.client.post(url, {**args, "op": "inspect"}).json()
        self.assertFalse(body["can_generate"])
        self.assertIn("申请公开资料", str(body))
        self.assertNotIn("青苗", str(body))
        self.assertEqual(self.client.post(url, {**args, "op": "generate"}).status_code, 403)
        with (
            self.settings(PILOT_CHAT_SCOPE="all"),
            patch.object(
                chat_provider,
                "complete",
                return_value=json.dumps(
                    {"n": 1, "finding": "资料类型不明。", "question": "希望查阅哪一类公开资料？"}
                ),
            ),
        ):
            self.assertEqual(self.client.post(url, {**args, "op": "generate"}).json()["engine"], "model")
        self.as_user("wenhui")
        self.assertEqual(self.client.post(url, {**args, "op": "inspect"}).status_code, 403)

    def test_manual_and_model_drafts_bound_to_original_action(self):
        self.as_user("wenhui")
        result = self.query()
        self.assertIn("投影", result["drafts"][0]["text"])
        token = result["token"]
        self.query(op="apply", token=token, action="support_approve", code=403)
        self.query(op="apply", token=token + "x", action="support_reply", code=409)
        self.query(op="apply", token=token, action="support_return")
        self.need.refresh_from_db()
        self.assertEqual(self.need.status, "submitted")
        post = {
            "version": 0,
            "request_id": self.need.pk,
            "note": "仅核对投影设备",
            "action": "support_return",
            "assistant_token": token,
        }
        url = reverse("act", args=[self.venue.pk])
        self.assertEqual(self.client.post(url, post).status_code, 302)
        self.need.refresh_from_db()
        self.assertEqual(self.need.status, "supplement")
        self.assertEqual(self.client.post(url, post).status_code, 409)
        self.query(op="apply", token=token, action="support_return", code=409)
        self.assertEqual(self.need.records.filter(note=post["note"]).count(), 1)

    def test_prior_questions_are_private_current_and_not_a_business_decision(self):
        self.as_user("mentor")
        self.assertContains(self.client.get("/"), "8 月进展可回看")
        result = self.query("month")
        self.assertFalse(result["watches"][0]["current"])
        prior = result["watches"][0]
        text = "个人问题，仅导师可见"
        current = self.query("month", "watch", token=result["token"], question=text)
        self.query("month", "watch", token=result["token"], question="旧标签页", code=409)
        self.assertTrue(current["watches"][1]["current"])
        updated = self.query("month", "unwatch", token=current["token"], watch_id=prior["id"])
        self.assertEqual([w["question"] for w in updated["watches"]], [text])
        self.assertNotContains(self.client.get("/"), "8 月进展可回看")
        self.month.refresh_from_db()
        self.assertEqual(self.month.status, "pending")
        self.query("month", "apply", token=result["token"], action="support_month_review")
        self.assertNotIn(text, str(self.team.event_set.values_list("note", flat=True)))
        later = MonthlyReport.objects.create(
            project=self.team,
            month=date(2026, 9, 1),
            progress="执行了测试",
            next_steps="整理结果",
            status="pending",
        )
        proximate = self.query("month", id=later.pk)
        self.assertEqual(proximate["watches"][0]["question"], text)
        with patch.object(
            chat_provider,
            "complete",
            return_value=json.dumps({"n": 1, "finding": "结果未明确。", "question": "这次测试有什么结果？"}),
        ) as model:
            self.query("month", "generate", id=later.pk)
            self.assertNotIn(text, str(model.call_args))
        far = MonthlyReport.objects.create(
            project=self.team, month=date(2026, 11, 1), progress="总结", next_steps="复盘", status="pending"
        )
        self.assertFalse(self.query("month", id=far.pk)["watches"])
        self.as_user("student")
        self.query("month", code=403)
        self.assertNotContains(self.client.get(reverse("project", args=[self.team.pk])), text)
        self.as_user("mentor")
        self.team.mentor = None
        self.team.save(update_fields=["mentor"])
        self.query("month", code=403)

    def test_application_and_month_notes_never_select_decisions(self):
        self.as_user("xiaoya")
        result = self.query("pitch")
        self.assertEqual(result["drafts"][0]["action"], "pitch_notes")
        self.query("pitch", "apply", token=result["token"], action="life_pitch_decide", code=403)
        self.assertEqual(self.round.decision, "")
        self.as_user("mentor")
        july = self.team.monthly_reports.last()
        result = self.query("month", id=july.pk)
        self.assertEqual(result["drafts"][0]["action"], "month_notes")
        self.query(
            "month", "apply", id=july.pk, token=result["token"], action="support_month_review", code=403
        )
        self.assertEqual(MentorQuestion.objects.count(), 1)

    def test_model_unavailable_bad_citation_or_unsafe_output_keeps_rules(self):
        self.as_user("wenhui")
        for result in (
            {"n": 888, "question": "教室落实了吗？"},
            {"n": 1, "question": "请转发已经批准的决定？"},
            {"n": 1, "question": "是否改为 500 人？"},
            {"n": 1, "question": "是否要借电子白板？"},
            {"n": 1, "question": "你们准备如何验证…？"},
            {"action": "approve"},
            None,
        ):
            with patch.object(
                chat_provider,
                "complete",
                return_value=json.dumps({"finding": "核对信息", **result} if result else result),
            ):
                self.assertEqual(self.query(op="generate")["engine"], "rules")
        with patch.object(
            chat_provider, "complete", side_effect=chat_provider.ProviderError("服务暂时不可用")
        ):
            self.assertTrue(self.query(op="generate")["drafts"])
        for url in (
            "http://example.com/v1",
            "http://127.0.0.1@example.com:81/v1/chat/completions",
        ):
            with self.settings(PILOT_CHAT_BASE_URL=url):
                self.assertFalse(self.query()["can_generate"])
        self.assertEqual(self.need.status, "submitted")

    def test_assisted_completion_does_not_become_failure(self):
        self.as_user("mentor")
        result = {
            "n": 2,
            "finding": "得到提示后仍未完成。",
            "question": "你们准备如何解决提示后仍未完成的问题？",
        }
        with patch.object(chat_provider, "complete", return_value=json.dumps(result)):
            data = self.query("month", "generate")
            self.assertEqual(data["engine"], "rules")
            self.assertNotIn("仍未完成", str(data))

    def test_generation_reauthorizes_after_wait_and_rejects_revised_evidence(self):
        self.as_user("wenhui")
        result = self.query()
        self.need.records.filter(action="supplement").update(note="活动人数已经修改")
        self.query(op="apply", token=result["token"], action="support_reply", code=409)

        def change(user, messages, **kwargs):
            Project.objects.filter(pk=self.venue.pk).update(version=2)
            return json.dumps({"n": 1, "finding": "设备不确定", "question": "活动还需要投影设备吗？"})

        with patch.object(chat_provider, "complete", side_effect=change):
            self.query(op="generate", code=409)
        self.assertFalse(AssistantEvent.objects.filter(operation="generate").exists())

    def test_disabling_assistants_leaves_business_actions_available(self):
        self.as_user("wenhui")
        with self.settings(PILOT_ASSISTANTS=False):
            self.query(code=403)
            self.assertNotContains(
                self.client.get(reverse("project", args=[self.venue.pk])), "data-assistant"
            )
            reply = self.client.post(
                reverse("act", args=[self.venue.pk]),
                {"version": 0, "request_id": self.need.pk, "action": "support_reply", "note": "人工协调中"},
            )
            self.assertEqual(reply.status_code, 302)
