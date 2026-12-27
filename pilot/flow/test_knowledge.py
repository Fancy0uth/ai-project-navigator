import json

from django.contrib.auth.models import AnonymousUser, Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from . import chat_agents, chat_context
from .core import DemoAccount
from .knowledge import is_policy_question, retrieve, revision
from .knowledge_models import KnowledgeDocument
from .test_agent_evidence import sample_pdf


def pdf(pages):
    return SimpleUploadedFile("handbook.pdf", sample_pdf(*pages))


@override_settings(PILOT_WENHUI_USERNAME="wenhui", PILOT_XIAOYA_USERNAME="xiaoya", PILOT_DEMO=True)
class KnowledgeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for name in ("student", "mentor", "wenhui", "xiaoya", "demo.student", "demo.wenhui"):
            group = name.split(".")[-1]
            user = User.objects.create_user(username=name)
            user.groups.add(Group.objects.get_or_create(name=group)[0])
            if name.startswith("demo."):
                DemoAccount.objects.create(user=user, key=group)
            setattr(cls, name.replace(".", "_"), user)

    def setUp(self):
        self.url = reverse("knowledge")
        self.client.force_login(self.wenhui)

    def save(self, text="", stage="draft", title="入孵申请", file=None):
        payload = {"action": "save", "title": title, "stage": stage, "text": text}
        if file:
            payload["file"] = file
        response = self.client.post(self.url, payload)
        self.assertEqual(response.status_code, 302, response.content[:100])
        doc = KnowledgeDocument.objects.latest("pk")
        self.assertIn(f"?doc={doc.pk}", response.url)
        return doc

    def change(self, doc, action="publish", expected=302, confirm="on"):
        response = self.client.post(self.url, {"document_id": doc.pk, "action": action, "confirm": confirm})
        self.assertEqual(response.status_code, expected)
        doc.refresh_from_db()
        return response

    def test_preview_publish_replacement_revoke_and_revision(self):
        previous = revision(self.student, "draft")
        draft = self.save("入孵申请要提交创业计划书。")
        self.assertEqual(previous, revision(self.student, "draft"))
        self.assertEqual(retrieve(self.student, "draft", "提交创业计划书吗"), [])
        self.assertContains(self.client.get(self.url, {"doc": draft.pk}), "创业计划书")
        self.change(draft, confirm="", expected=409)
        self.assertEqual(draft.status, "draft")
        self.change(draft)
        stamp = revision(self.student, "draft")
        self.assertNotEqual(stamp, previous)
        self.assertIn("创业计划书", retrieve(self.student, "draft", "入孵申请要交什么？")[0]["text"])
        new = self.save("入孵申请要提交产品方案。")
        self.assertEqual(new.version, 2)
        self.assertEqual(revision(self.student, "draft"), stamp)
        self.client.force_login(self.xiaoya)
        self.change(new)
        hits = retrieve(self.student, "draft", "入孵申请要交什么？")
        self.assertEqual(len(hits), 1)
        self.assertIn("第 2 版", hits[0]["label"])
        self.assertIn("第 1 段", hits[0]["label"])
        self.assertIn("产品方案", hits[0]["text"])
        self.assertNotIn("创业计划书", str(hits))
        draft.refresh_from_db()
        self.assertEqual(draft.status, "withdrawn")
        self.assertEqual(draft.withdrawn_by, self.xiaoya)
        self.assertNotEqual(stamp, revision(self.student, "draft"))
        self.change(draft, expected=409)
        self.change(new, action="withdraw")
        self.assertEqual(retrieve(self.student, "draft", "入孵申请"), [])
        self.assertNotEqual(previous, revision(self.student, "draft"))

    def test_stage_scope_relevance_and_exact_excerpts(self):
        self.change(
            self.save(
                "路演要求。" * 85 + "复评时需附详细的访谈问卷原件。", stage="revision", title="复评材料说明"
            )
        )
        self.change(self.save("符合要求的附件格式为 PDF。", stage="", title="文件上传要求"))
        self.assertEqual(retrieve(self.student, "draft", "访谈问卷需要交原件吗？"), [])
        self.assertEqual(retrieve(self.student, "revision", "明天天气如何？"), [])
        self.assertEqual(retrieve(self.student, "revision", "新的差旅报销要上传哪些材料？"), [])
        result = retrieve(self.student, "revision", "访谈问卷需要原件吗？", limit=1)
        self.assertEqual(len(result), 1)
        self.assertIn("访谈问卷原件", result[0]["text"])
        self.assertIn("第 2 段", result[0]["label"])
        self.assertIn("PDF", str(retrieve(self.student, "angel", "允许的文件格式是什么？")))
        self.assertEqual(retrieve(self.student, "missing", "文件格式"), [])
        self.assertEqual(retrieve(self.student, "angel", "文件格式", limit=0), [])

    def test_only_official_center_accounts_manage_and_demo_never_sees_formal_sources(self):
        doc = self.save("正式区专用的入孵申请编号。")
        self.change(doc)
        for person in [self.student, self.mentor, self.demo_wenhui, self.demo_student]:
            self.client.force_login(person)
            self.assertEqual(self.client.get(self.url, {"doc": doc.pk}).status_code, 403)
            self.assertEqual(
                self.client.post(self.url, {"action": "withdraw", "document_id": doc.pk}).status_code, 403
            )
        for person in [AnonymousUser(), self.mentor, self.wenhui, self.demo_wenhui]:
            self.assertEqual(retrieve(person, "draft", "入孵申请"), [])
        result = retrieve(self.demo_student, "draft", "入孵申请要上传哪些材料？")
        self.assertIn("演示资料（虚构）", result[0]["label"])
        self.assertNotIn("正式区专用", str(result))
        self.assertNotIn("演示资料", str(retrieve(self.student, "draft", "入孵申请")))
        self.assertIn(
            "12 MB", retrieve(self.demo_student, "pre", "上传文件有什么格式和大小要求？")[0]["text"]
        )
        self.assertIn("下月计划", retrieve(self.demo_student, "angel", "月报要填写什么？")[0]["text"])
        with override_settings(PILOT_DEMO=False):
            self.assertEqual(retrieve(self.demo_student, "draft", "入孵申请"), [])

    def test_shared_application_terms_do_not_authorize_an_unrelated_policy_answer(self):
        self.change(self.save("入孵申请需上传材料，请与项目负责人确认信息。"))
        self.change(self.save("项目可以申请资助，需另填申请书，金额见附件。", title="入孵资助申请"))
        self.change(self.save("活动支出按照规定审核，时限及比例请查阅附件。", title="差旅报销时限"))
        self.change(self.save("学分按学校规定认定。", title="创新创业学分"))
        for q in (
            "入孵申请补贴多少？",
            "入孵申请补贴有多少？",
            "入孵申请能拿多少补助？",
            "入孵申请能拿几个学分？",
            "课程积分能认定多少？",
            "入孵最晚什么时候申请？",
            "申请材料能否免交？",
            "出差报账需要几个工作日？",
            "差旅报销比例是多少？",
            "项目资助额度是多少？",
            "提交材料有奖励吗？",
        ):
            with self.subTest(q=q):
                self.assertTrue(is_policy_question(q))
                self.assertEqual(retrieve(self.student, "draft", q), [])
        self.assertTrue(is_policy_question("出差报账需要上传哪些材料？"))
        self.assertFalse(is_policy_question("现在要上传的材料格式和大小有什么要求？"))

    def test_policy_synonyms_and_specific_amount_deadline_and_ratio(self):
        self.change(self.save("入孵团队可申请资助，每组最高 500 元。", title="资助细则"))
        self.change(self.save("差旅费报销须于活动结束后 7 个工作日内完成。", title="费用管理"))
        self.change(self.save("中心持股 2%，按签署文本执行。", title="股权说明"))
        self.change(self.save("通过后最多可获 1.5 学分。", title="学分认定"))
        self.change(self.save("入孵申请截止于 2027-02-12。", title="申请日程"))
        for q, quote in (
            ("入孵补助多少钱？", "500 元"),
            ("能拿多少补助？", "500 元"),
            ("出差报账需要几天？", "7 个工作日"),
            ("差旅费用报销需要多少个工作日？", "7 个工作日"),
            ("课程积分能认定多少？", "1.5 学分"),
            ("入孵申请截止日期？", "2027-02-12"),
            ("项目的占股比例是多少？", "2%"),
        ):
            with self.subTest(q=q):
                hits = retrieve(self.student, "draft", q)
                self.assertEqual(len(hits), 1)
                self.assertIn(quote, hits[0]["text"])
        self.assertEqual(retrieve(self.student, "draft", "住宿费用报销需要几天？"), [])
        self.assertEqual(retrieve(self.student, "draft", "资助最晚几号申请？"), [])

    def test_generic_attachment_hits_do_not_hide_current_application_state(self):
        missing = "草稿中还缺团队材料。"
        data = {
            "title": "入孵申请",
            "sources": [
                {"label": chat_context.GUIDE + "当前材料与下一步", "text": missing},
                {"label": chat_context.GUIDE + "上传格式", "text": chat_context.UPLOADS},
            ],
        }
        refs, _ = chat_agents.student_evidence(self.demo_student, "draft", data, "现在要上传哪些材料？", [])
        self.assertIn(missing, [ref["text"] for ref in refs[:2]])
        refs, _ = chat_agents.student_evidence(
            self.demo_student, "draft", data, "文件格式和大小有什么要求？", []
        )
        self.assertIn("12 MB", refs[0]["text"])
        self.assertNotIn("入孵申请材料", str(refs[:2]))
        self.assertNotIn("入孵申请材料", str(retrieve(self.demo_student, "draft", "上传文件大小要求？")))

    def test_eligibility_and_deposit_need_their_own_sources(self):
        self.change(self.save("入孵申请必须提交团队资料，材料见附件。"))
        data = {
            "title": "入孵申请",
            "sources": [{"label": chat_context.GUIDE + "当前材料与下一步", "text": chat_context.APPLY}],
        }
        for question in ("入孵申请需要押金吗？", "休学期间可以提交入孵申请吗？", "外校学生可以申请入孵吗？"):
            with self.subTest(q=question):
                refs, policy = chat_agents.student_evidence(self.student, "draft", data, question, [])
                self.assertTrue(policy)
                self.assertEqual(refs, [])
        self.change(self.save("入孵时缴纳保证金 300 元。", title="押金说明"))
        refs, _ = chat_agents.student_evidence(self.student, "draft", data, "申请入孵的押金多少钱？", [])
        self.assertEqual(len(refs), 1)
        self.assertIn("300 元", refs[0]["text"])

    def test_verified_quote_preserves_units(self):
        quote = "每份文件最多 12 MB，须在 7 个工作日内提交。"
        sources = [{"label": "资料", "text": quote}]

        def verify(answer):
            raw = json.dumps({"answer": answer, "references": [{"n": 1, "quote": quote}]})
            return chat_agents.verified_answer(raw, sources)

        self.assertIsNotNone(verify("请在 7 工作日内上传，文件不得超过 12MB。"))
        self.assertIsNone(verify("每份文件最多 12 GB。"))
        self.assertIsNone(verify("提交期限为 7 天。"))
        self.assertIsNone(verify("请在 12 个工作日内上传不超过 7 MB 的文件。"))

    def test_uploads_partial_pdf_and_readable_text(self):
        partial = self.save(file=pdf([None, b"Rooftop protocol"]))
        self.assertIn("未核对", partial.warning)
        self.change(partial)
        result = retrieve(self.student, "draft", "Rooftop")
        self.assertIn("第 2 页", result[0]["label"])
        self.assertIn("节选", result[0]["label"])
        uploaded = self.save(file=SimpleUploadedFile("notes.md", "授权操作指引".encode()))
        self.assertEqual(uploaded.chunks.get().text, "授权操作指引")
        self.assertContains(self.client.get(self.url, {"doc": uploaded.pk}), "notes.md")

    def test_rejects_empty_binary_scan_and_broken_files(self):
        for payload in (
            {},
            {"text": "重复输入", "file": SimpleUploadedFile("notes.txt", b"text")},
            {"file": SimpleUploadedFile("bad.pdf", b"%PDF-invalid")},
            {"file": SimpleUploadedFile("bad.docx", b"unreadable")},
            {"file": SimpleUploadedFile("bad.md", b"\x00xyz")},
            {"file": SimpleUploadedFile("doc.jpg", b"jpg")},
            {"file": pdf([None])},
        ):
            response = self.client.post(self.url, {"action": "save", "title": "资料", **payload})
            self.assertEqual(response.status_code, 400)
        self.assertFalse(KnowledgeDocument.objects.exists())

    def test_stale_publish_protected_preview_escaped(self):
        earlier = self.save("旧资料")
        new = self.save("新资料 <script>bad()</script>")
        self.change(earlier, expected=409)
        response = self.client.get(self.url, {"doc": new.pk})
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "<script>bad()")
        self.change(new)
        self.change(new, expected=409)
        self.assertEqual(KnowledgeDocument.objects.filter(status="published").count(), 1)
