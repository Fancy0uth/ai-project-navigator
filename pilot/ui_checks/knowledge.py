"""End-to-end knowledge publication and retrieval with synthetic browser sessions."""

import os
import secrets
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, User
from django.test import LiveServerTestCase, override_settings
from flow.chat_agents import student_evidence
from flow.knowledge import revision
from flow.models import DemoAccount, KnowledgeDocument, Project


class KnowledgeBrowser(LiveServerTestCase):
    host = "127.0.0.1"
    static_handler = staticmethod(lambda handler: handler)

    def test_student_knowledge_publication(self):
        with (
            TemporaryDirectory() as folder,
            override_settings(
                RUNTIME=Path(folder),
                MEDIA_ROOT=Path(folder) / "uploads",
                PILOT_DEMO=True,
                PILOT_QUICK=True,
                PILOT_ASSISTANTS=True,
                PILOT_CHAT_SCOPE="off",
                PILOT_CHAT_API_KEY="",
                PILOT_WENHUI_USERNAME="kb.wenhui",
                SESSION_COOKIE_SECURE=False,
                CSRF_COOKIE_SECURE=False,
                SECURE_SSL_REDIRECT=False,
                SECURE_HSTS_SECONDS=0,
            ),
        ):
            password = secrets.token_urlsafe(24)
            accounts = {}
            for name in ("kb.wenhui", "kb.student", "demo.student", "demo.wenhui"):
                group = name.split(".")[1]
                user = User.objects.create_user(username=name, password=password)
                user.groups.add(Group.objects.get_or_create(name=group)[0])
                if name.startswith("demo."):
                    DemoAccount.objects.create(user=user, key=group)
                accounts[name] = user
            Project.objects.create(student=accounts["kb.student"], title="资料验证草稿")
            env = {
                k: v
                for k, v in os.environ.items()
                if k == "PILOT_SCREENSHOTS"
                or not k.startswith(("PILOT_", "DEEPSEEK_", "OPENAI_", "PGPASSWORD"))
            }
            env["KB_TEST_PASSWORD"] = password

            def browser(operation):
                subprocess.run(
                    ["node", str(Path(__file__).with_name("knowledge.cjs")), self.live_server_url, operation],
                    cwd=folder,
                    env=env,
                    check=True,
                    timeout=90,
                )

            def sources(username="kb.student", stage="draft"):
                return student_evidence(
                    accounts[username], stage, {"sources": []}, "场地预约截止时间是什么？", []
                )[0]

            self.assertFalse(sources())
            browser("publish")
            self.assertEqual(KnowledgeDocument.objects.get().status, "published")
            self.assertIn("周四下午三点", sources()[0]["text"])
            self.assertIn("第 1 版", sources()[0]["label"])
            self.assertFalse(sources(stage="angel"))
            self.assertNotIn("周四下午三点", str(sources("demo.student")))
            stamp = revision(accounts["kb.student"], "draft")
            browser("withdraw")
            self.assertEqual(KnowledgeDocument.objects.get().status, "withdrawn")
            self.assertNotEqual(stamp, revision(accounts["kb.student"], "draft"))
            self.assertFalse(sources())
