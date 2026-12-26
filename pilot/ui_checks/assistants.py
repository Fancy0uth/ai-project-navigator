"""Django + Chromium with fictional projects and hosted chat switched off."""

import os
import subprocess
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import LiveServerTestCase, override_settings
from flow.models import AssistantEvent, DemoAccount, MentorQuestion, Project


class TeacherBrowser(LiveServerTestCase):
    host = "127.0.0.1"
    static_handler = staticmethod(lambda handler: handler)

    def test_four_seats_and_teacher_work(self):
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
                SESSION_COOKIE_SECURE=False,
                CSRF_COOKIE_SECURE=False,
                SECURE_SSL_REDIRECT=False,
                SECURE_HSTS_SECONDS=0,
            ),
        ):
            call_command("seed_trial", assistants=True, stdout=StringIO())
            self.assertEqual(DemoAccount.objects.count(), 4)
            env = {
                k: v
                for k, v in os.environ.items()
                if k == "PILOT_SCREENSHOTS"
                or not k.startswith(("PILOT_", "DEEPSEEK_", "OPENAI_", "PGPASSWORD"))
            }
            subprocess.run(
                ["node", str(Path(__file__).with_name("assistants.cjs")), self.live_server_url],
                cwd=folder,
                env=env,
                check=True,
                timeout=100,
            )
            self.assertEqual(Project.objects.count(), 3)
            self.assertEqual(MentorQuestion.objects.count(), 1)
            self.assertTrue(
                Project.objects.get(title__contains="邻里问答")
                .monthly_reports.filter(month__month=8, status="approved")
                .exists()
            )
            self.assertEqual(
                Project.objects.get(title__contains="青苗实验室").support_requests.get().status, "submitted"
            )
            self.assertEqual(AssistantEvent.objects.filter(operation="apply").count(), 2)
            self.assertFalse(AssistantEvent.objects.filter(operation="generate").exists())
