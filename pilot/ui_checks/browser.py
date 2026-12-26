"""Run with manage.py test ui_checks.browser and Node Playwright available."""

import os
import subprocess
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.conf import settings
from django.core.management import call_command
from django.test import LiveServerTestCase, override_settings
from flow.core import DemoAccount, Project
from flow.life_models import SigningCorrection


class PortalBrowserChecks(LiveServerTestCase):
    host = "127.0.0.1"
    # Exercise the real allowlisted /static/ route as it runs in production.
    static_handler = staticmethod(lambda handler: handler)

    def test_public_ui_and_five_independent_sessions(self):
        # All codes, accounts, files and changes belong to this test database.
        with (
            TemporaryDirectory() as tmp,
            override_settings(
                RUNTIME=Path(tmp),
                MEDIA_ROOT=Path(tmp) / "uploads",
                PILOT_DEMO=True,
                PILOT_QUICK=True,
                PILOT_XIAOYA_USERNAME="center.xiaoya",
                PILOT_WENHUI_USERNAME="center.wenhui",
                SESSION_COOKIE_SECURE=False,
                CSRF_COOKIE_SECURE=False,
                SECURE_SSL_REDIRECT=False,
                SECURE_HSTS_SECONDS=0,
            ),
        ):
            for command in ("setup_center", "seed_trial"):
                call_command(command, stdout=StringIO())
            self.assertEqual(DemoAccount.objects.count(), 4)
            self.assertEqual(Project.objects.count(), 8)
            with ZipFile(settings.BASE_DIR / "resources" / "application-kit.zip") as kit:
                for name in kit.namelist():
                    if name.endswith(".pptx"):
                        (Path(tmp) / "application.pptx").write_bytes(kit.read(name))
                    elif name.endswith(".docx"):
                        (Path(tmp) / "team.docx").write_bytes(kit.read(name))
            runner = Path(__file__).with_name("portal.cjs")
            subprocess.run(
                ["node", str(runner), self.live_server_url],
                cwd=tmp,
                env=os.environ.copy(),
                check=True,
                timeout=150,
            )
            project = Project.objects.get(student__demo_account__isnull=True)
            self.assertEqual(project.stage, "closed")
            self.assertEqual(project.pitch_rounds.count(), 2)
            self.assertEqual(SigningCorrection.objects.filter(project=project).count(), 1)
            self.assertEqual(project.support_requests.get().status, "implemented")
            self.assertEqual(project.monthly_reports.count(), 1)
            self.assertEqual(Project.objects.filter(student__demo_account__isnull=False).count(), 8)
