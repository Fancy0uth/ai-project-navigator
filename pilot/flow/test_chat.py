"""Exercise production chat endpoints, never a live model provider."""

import json
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import chat, chat_agents, chat_provider
from .models import Conversation, DemoAccount, Inquiry, KnowledgeDocument, Project, SupportRequest


@override_settings(
    PILOT_WENHUI_USERNAME="wenhui",
    PILOT_XIAOYA_USERNAME="xiaoya",
    PILOT_DEMO=True,
    PILOT_ASSISTANTS=True,
    PILOT_CHAT_SCOPE="off",
    PILOT_CHAT_API_KEY="",
    PILOT_CHAT_MODEL="local-test-stub",
)
class ChatEndpointTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name in ("student", "peer", "wenhui", "xiaoya", "mentor", "guest", "demo.wenhui", "demo.student"):
            user = User.objects.create_user(username=name)
            group = {"peer": "student", "guest": "mentor"}.get(name, name.split(".")[-1])
            user.groups.add(Group.objects.get_or_create(name=group)[0])
            if name.startswith("demo."):
                DemoAccount.objects.create(user=user, key=group)
            setattr(cls, name.replace(".", "_"), user)
        cls.project = Project.objects.create(
            student=cls.student,
            mentor=cls.mentor,
            title="测试项目",
            stage="pre",
            contract_date=timezone.localdate(),
        )

        def request(subject, description):
            req = cls.project.support_requests.create(
                category="venue",
                subject=subject,
                description=description,
                status=SupportRequest.Status.SUBMITTED,
                submitted_at=timezone.now(),
            )
            material = req.materials.create(number=1)
            req.records.create(actor=cls.student, action="submit", material=material)
            return req

        cls.request = request("场地", "4 月 17 日 14:00 至 16:00，20 人。投影待确认。")
        cls.second = request("活动室", "另一个独立事项，35 人。")
        cls.url = reverse("project_dialog", args=[cls.project.pk])
        cls.home = reverse("dialog")
        cls.target = {"kind": "support", "target": str(cls.request.pk), "version": "0"}
        cls.student_view = {"kind": "project", "target": "overview", "version": "0"}

    def setUp(self):
        self.client.force_login(self.wenhui)
        self.complete = self.enterContext(
            patch.object(chat_provider, "complete", side_effect=AssertionError("unexpected completion"))
        )
        self.stream = self.enterContext(
            patch.object(chat_provider, "stream", side_effect=AssertionError("unexpected model stream"))
        )

    def post(self, op, *, url=None, target=None, status=200, **more):
        response = self.client.post(url or self.url, dict(target or self.target, op=op, **more))
        self.assertEqual(response.status_code, status, op)
        return response

    def state(self, **kwargs):
        return self.post("state", **kwargs).json()

    def events(self, response):
        self.assertTrue(response.streaming)
        return [json.loads(line) for line in response.streaming_content if line.strip()]

    def ask(self, question, *, target=None, url=None, cursor=None):
        if cursor is None:
            cursor = self.state(url=url, target=target)["cursor"]
        events = self.events(self.post("ask", url=url, target=target, cursor=cursor, question=question))
        self.assertEqual(events[0]["event"], "start")
        self.assertEqual(events[-1]["event"], "done", events[-1])
        return events[-1]

    def apply(self, result, **kwargs):
        return self.post("apply", cursor=result["cursor"], turn=result["turn"]["id"], **kwargs).json()

    def test_role_project_demo_and_operation_boundaries(self):
        self.client.logout()
        self.post("state", status=403)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        for user in (
            self.peer,
            self.guest,
            self.xiaoya,
            self.mentor,
            self.student,
            self.demo_student,
            self.demo_wenhui,
        ):
            self.client.force_login(user)
            self.post("state", status=403)
        self.client.force_login(self.student)
        self.post("state", target=self.student_view)
        self.post("state", target={"kind": "center", "target": "overview"}, url=self.home, status=403)
        self.client.force_login(self.wenhui)
        self.post("state", target=dict(self.target, target="not-a-request"), status=403)
        self.post("state", target=dict(self.target, version="91"), status=409)
        with override_settings(PILOT_ASSISTANTS=False):
            self.post("state", status=403)
        self.assertFalse(Conversation.objects.exists())

    def test_private_history_scoped_to_one_matter_and_reset(self):
        first = self.ask("帮我起草一份回复")
        turn = first["turn"]
        self.assertEqual(turn["draft"]["action"], "support_reply")
        self.assertNotIn("另一个独立事项", str(turn))
        self.assertEqual(self.state()["turns"], [turn])
        other = dict(self.target, target=str(self.second.pk))
        self.assertEqual(self.state(target=other)["turns"], [])
        self.post("apply", target=other, cursor=first["cursor"], turn=turn["id"], status=409)
        self.post(
            "apply", target=other, cursor=self.state(target=other)["cursor"], turn=turn["id"], status=403
        )
        followup = self.ask("改得简短一点")
        self.assertEqual(followup["turn"]["draft"]["action"], turn["draft"]["action"])
        self.assertEqual(len(self.state()["turns"]), 2)
        cleared = self.post("clear", cursor=followup["cursor"]).json()
        self.assertEqual(self.state()["turns"], [])
        self.post("apply", cursor=cleared["cursor"], turn=turn["id"], status=403)
        self.post("clear", cursor=first["cursor"], status=409)
        self.assertEqual(Conversation.objects.get().turns, [])

    def test_invalid_questions_and_history_cap(self):
        cursor = self.state()["cursor"]
        for question in ("  ", "长" * 2001, "无效\x00内容"):
            self.post("ask", question=question, cursor=cursor, status=400)
        with patch.object(chat, "MAX_TURNS", 2):
            for q in ("需求一", "需求二", "需求三"):
                cursor = self.ask(q, cursor=cursor)["cursor"]
        self.assertEqual([t["question"] for t in self.state()["turns"]], ["需求二", "需求三"])

    def test_two_tabs_and_clear_while_answer_is_running(self):
        version = self.state()["cursor"]
        a = self.post("ask", cursor=version, question="需求 A")
        b = self.post("ask", cursor=version, question="需求 B")
        done = self.events(b)[-1]
        self.assertEqual(done["event"], "done")
        self.assertEqual(self.events(a)[-1]["event"], "error")
        self.assertEqual(self.state()["turns"], [done["turn"]])
        waiting = self.post("ask", cursor=done["cursor"], question="需求 C")
        self.post("clear", cursor=done["cursor"])
        self.assertEqual(self.events(waiting)[-1]["event"], "error")
        self.assertEqual(self.state()["turns"], [])

    def test_stop_invalidates_only_the_pending_answer(self):
        first = self.ask("对照这条需求")
        cursor = first["cursor"]
        pending = self.post("ask", cursor=cursor, question="起草回复")
        self.post("cancel", cursor=cursor)
        self.assertEqual(self.events(pending)[-1]["event"], "error")
        self.assertEqual(self.state()["turns"], [first["turn"]])

    @patch.object(chat_provider, "enabled", return_value=True)
    def test_stop_during_classification_skips_generation(self, _enabled):
        cursor = self.state()["cursor"]

        def cancel(*args, **kwargs):
            self.post("cancel", cursor=cursor)
            return "support"

        self.complete.side_effect = cancel
        self.stream.side_effect = [iter(["已经停止，不应发送。"])]
        events = self.events(self.post("ask", cursor=cursor, question="帮我看看"))
        self.complete.assert_called_once()
        self.stream.assert_not_called()
        self.assertEqual(events[-1]["event"], "error")
        self.assertFalse(self.state()["turns"])

    @patch.object(chat_provider, "enabled", return_value=True)
    def test_withdrawal_during_classification_stops_before_sending_material(self, _enabled):
        req = self.request
        req.category = "mentor"
        req.status = SupportRequest.Status.MENTOR
        req.save()
        assignment = req.guidance.create(
            mentor=self.guest, material=req.materials.get(), brief="仅限本次指导"
        )
        self.client.force_login(self.guest)
        target = dict(self.target, kind="task", target=f"request-{req.pk}")

        def withdraw(*args, **kwargs):
            assignment.withdrawn_at = timezone.now()
            assignment.save()
            return "guidance"

        self.complete.side_effect = withdraw
        self.stream.side_effect = [iter(["指导材料已撤回。"])]
        pending = self.post(
            "ask", target=target, cursor=self.state(target=target)["cursor"], question="给点建议"
        )
        self.assertEqual(self.events(pending)[-1]["event"], "error")
        self.complete.assert_called_once()
        self.stream.assert_not_called()
        self.assertFalse(Conversation.objects.exists())

    def test_student_own_return_reason_and_different_procedure(self):
        req = self.request
        req.status = SupportRequest.Status.SUPPLEMENT
        req.save()
        req.records.create(
            action="return", actor=self.wenhui, material=req.materials.get(), note="补交投影规格"
        )
        self.client.force_login(self.student)
        target = dict(self.target, kind="task", target=f"request-{req.pk}")
        self.assertIn("补交投影规格", self.ask("老师让我补什么？", target=target)["turn"]["answer"])
        self.assertIn("下月计划", self.ask("月报要填写什么？", target=target)["turn"]["answer"])
        self.assertNotIn("投影规格", self.ask("报账要上传什么？", target=target)["turn"]["answer"])

    def test_unavailable_return_never_defaults_to_progress_reply(self):
        data = {"drafts": [{"action": "support_reply"}]}
        self.assertIsNone(chat_agents.draft_for(data, "帮我写补件要求", []))

    def test_inflight_revocation_and_suspension_never_save_answers(self):
        req = self.request
        req.category = "mentor"
        req.status = SupportRequest.Status.MENTOR
        req.save()
        assignment = req.guidance.create(
            mentor=self.guest, material=req.materials.get(), brief="请核对验证范围"
        )
        self.client.force_login(self.guest)
        target = dict(self.target, kind="task", target=f"request-{req.pk}")
        waiting = self.post(
            "ask", target=target, cursor=self.state(target=target)["cursor"], question="写一份指导反馈"
        )
        assignment.withdrawn_at = timezone.now()
        assignment.save()
        self.assertEqual(self.events(waiting)[-1]["event"], "error")
        self.post("state", target=target, status=403)
        self.client.force_login(self.student)
        waiting = self.post(
            "ask",
            target=self.student_view,
            cursor=self.state(target=self.student_view)["cursor"],
            question="请问怎么提交",
        )
        self.student.is_active = False
        self.student.save()
        self.assertEqual(self.events(waiting)[-1]["event"], "error")
        self.assertFalse(Conversation.objects.exists())

    def test_draft_only_fills_matched_text_then_authorized_form_commits(self):
        result = self.ask("帮我写一段要求补件的回复")
        applied = self.apply(result)
        self.assertEqual(applied["action"], "support_return")
        self.assertIn("投影", applied["text"])
        self.assertEqual(self.request.records.count(), 1)
        act = reverse("act", args=[self.project.pk])
        payload = {
            "action": applied["action"],
            "version": "0",
            "request_id": self.request.pk,
            "assistant_token": applied["token"],
            "note": "老师改写后确认是否需要投影",
        }
        for change in ({"action": "support_reply"}, {"request_id": self.second.pk}):
            self.assertEqual(self.client.post(act, {**payload, **change}).status_code, 403)
        self.assertEqual(self.request.records.count(), 1)
        self.assertEqual(self.client.post(act, payload).status_code, 302)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, SupportRequest.Status.SUPPLEMENT)
        self.assertEqual(self.request.records.last().note, payload["note"])
        self.assertEqual(self.client.post(act, payload).status_code, 409)
        self.assertEqual(self.request.records.count(), 2)

    def test_changed_evidence_without_project_version_invalidates_draft(self):
        first = self.ask("帮我写个回复")
        applied = self.apply(first)
        self.request.records.create(
            action="reply",
            actor=self.wenhui,
            note="另一名办理人更新了记录",
            material=self.request.materials.get(),
        )
        self.assertEqual(self.state()["turns"], [])
        self.post("apply", cursor=first["cursor"], turn=first["turn"]["id"], status=409)
        act = reverse("act", args=[self.project.pk])
        payload = {
            "action": applied["action"],
            "version": "0",
            "request_id": self.request.pk,
            "assistant_token": applied["token"],
            "note": applied["text"],
        }
        self.assertEqual(self.client.post(act, payload).status_code, 422)
        self.assertEqual(self.request.records.count(), 2)

    def document(self, stage="pre"):
        row = KnowledgeDocument.objects.create(
            title="创业课程学分管理",
            stage=stage,
            version=1,
            status="published",
            created_by=self.xiaoya,
            published_by=self.xiaoya,
            published_at=timezone.now(),
        )
        row.chunks.create(number=1, location="第 2 页", text="创业课程学分认定需在 12 天内提交证明。")
        return row

    def test_student_publication_withdrawal_and_history_invalidation(self):
        self.client.force_login(self.student)
        target = self.student_view
        q = "创业课程学分认定需要几天？"
        before = self.ask(q, target=target)
        self.assertEqual(before["turn"]["references"], [])
        row = self.document()
        self.assertFalse(self.state(target=target)["turns"])
        result = self.ask(q, target=target)
        self.assertIn("12 天", result["turn"]["answer"])
        self.assertIn("第 2 页", result["turn"]["references"][0]["label"])
        waiting = self.post("ask", target=target, cursor=result["cursor"], question=q)
        row.status = "withdrawn"
        row.withdrawn_at = timezone.now()
        row.save()
        self.assertEqual(self.events(waiting)[-1]["event"], "error")
        self.assertEqual(self.state(target=target)["turns"], [])
        self.assertNotIn("12 天", self.ask(q, target=target)["turn"]["answer"])
        self.assertFalse(Inquiry.objects.exists())

    def test_student_escalation_explicit_limited_and_replay_safe(self):
        self.client.force_login(self.student)
        target = self.student_view
        ask = self.ask("咨询一条尚未公布的学分政策，含个人背景", target=target)
        self.assertFalse(Inquiry.objects.exists())
        self.assertIn("文慧", ask["turn"]["recipient"])
        request = {"target": target, "turn": ask["turn"]["id"], "question": "请确认学分政策。"}
        saved = self.post("escalate", cursor=ask["cursor"], **request).json()
        self.post("escalate", cursor=ask["cursor"], status=409, **request)
        self.post("escalate", cursor=saved["cursor"], status=409, **{**request, "question": "改成另一件事。"})
        inquiry = Inquiry.objects.get()
        self.assertEqual(inquiry.question, "请确认学分政策。")
        self.assertEqual(inquiry.student_id, self.student.pk)
        self.assertEqual(inquiry.recipient_role, "wenhui")
        self.assertEqual(inquiry.project_id, self.project.pk)
        self.assertTrue(self.state(target=target)["turns"][0]["sent"])
        home = {"kind": "student", "target": "overview"}
        fresh = self.ask("入孵申请由谁受理？", target=home, url=self.home)
        self.assertIn("小亚", fresh["turn"]["recipient"])
        self.post(
            "escalate",
            url=self.home,
            target=home,
            cursor=fresh["cursor"],
            turn=fresh["turn"]["id"],
            question="补交申请材料需几份？",
        )
        self.assertTrue(Inquiry.objects.filter(recipient_role="xiaoya", project=None).exists())

    @patch.object(chat_provider, "enabled", return_value=True)
    def test_teacher_stream_keeps_relevant_history_for_rewrite(self, _enabled):
        self.stream.side_effect = [iter(["请确认", "投影条件。"]), iter(["需要投影吗？"])]
        events = self.events(self.post("ask", question="帮我起草需求回复", cursor=self.state()["cursor"]))
        self.assertEqual([e["text"] for e in events if e["event"] == "delta"], ["请确认", "投影条件。"])
        original = events[-1]["turn"]
        self.assertEqual(original["answer"], "请确认投影条件。")
        shortened = self.ask("简短一点，改成一句话")
        self.assertEqual(shortened["turn"]["intent"], original["intent"])
        self.assertEqual(shortened["turn"]["draft"], original["draft"])
        self.assertEqual(self.apply(shortened)["text"], "需要投影吗？")
        messages = self.stream.call_args.args[1]
        self.assertIn({"role": "assistant", "content": original["answer"]}, messages)
        self.assertNotIn("另一个独立事项", str(messages))
        self.complete.assert_not_called()

    @patch.object(chat_provider, "enabled", return_value=True)
    def test_unavailable_or_interrupted_model_keeps_manual_workflow(self, _enabled):
        self.complete.side_effect = chat_provider.ProviderError("本地测试，模型不可用。")
        turn = self.ask("请提供建议")["turn"]
        self.assertTrue(turn["notice"])
        self.assertIn("投影", turn["answer"])
        self.stream.assert_not_called()

        def interrupted():
            yield "未完成的片段"
            raise chat_provider.ProviderError("本地测试，返回中断。")

        self.stream.side_effect = iter([interrupted()])
        done = self.ask("请起草需求回复")
        self.assertIn("中断", done["turn"]["notice"])
        self.assertNotIn("未完成的片段", done["turn"]["answer"])
        self.assertEqual(self.apply(done)["action"], "support_reply")
        self.assertEqual(self.request.records.count(), 1)

    @patch.object(chat_provider, "enabled", return_value=True)
    def test_student_model_requires_grounded_citations_no_unverified_deltas(self, _enabled):
        self.document()
        self.client.force_login(self.student)
        q = "创业课程学分认定需要几天？"
        quote = "创业课程学分认定需在 12 天内提交证明。"

        def payload(answer, ref=quote):
            return json.dumps({"answer": answer, "references": [{"n": 1, "quote": ref}]})

        self.complete.side_effect = [
            payload("请在 12 天内提交证明。"),
            payload("请在 2 天内提交证明。"),
            payload("请在 12 天内提交证明。", "根本没有提到的条款"),
            "not valid JSON",
            chat_provider.ProviderError("模型暂停"),
        ]
        target = self.student_view
        events = self.events(
            self.post("ask", question=q, target=target, cursor=self.state(target=target)["cursor"])
        )
        self.assertFalse(any(e["event"] == "delta" for e in events))
        self.assertEqual(events[-1]["turn"]["answer"], "请在 12 天内提交证明。")
        for _ in range(3):
            invalid = self.ask(q, target=target)["turn"]
            self.assertEqual(invalid["answer"], chat_agents.UNSUPPORTED)
        fallback = self.ask(q, target=target)["turn"]
        self.assertIn(quote, fallback["answer"])
        self.assertIn("暂停", fallback["notice"])
        self.stream.assert_not_called()
