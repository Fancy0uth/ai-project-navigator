import tempfile
from io import StringIO
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from .core import ACCOUNTS, Project
from .life_models import Funding, Review
from .support_models import GuidanceAssignment


@override_settings(PILOT_DEMO=True)
class OnboardingTests(TestCase):
    def test_seed_from_empty_and_repeat_preserve_work(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            override_settings(
                RUNTIME=Path(tmp),
                MEDIA_ROOT=Path(tmp) / "uploads",
                PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
            ),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                call_command("seed_trial", stdout=StringIO())
            self.assertEqual(User.objects.count(), len(ACCOUNTS))
            self.assertEqual(Project.objects.count(), 8)
            self.assertEqual(GuidanceAssignment.objects.get().mentor.username, "demo.mentor")
            self.assertEqual(
                set(Funding.objects.filter(project__stage="angel").values_list("amount", flat=True)),
                {10000, 15000, 100000},
            )
            self.assertTrue(Review.objects.filter(project__stage="graduating", decision="graduate").exists())
            self.assertEqual(len(list((Path(tmp) / "accounts").glob("*.txt"))), len(ACCOUNTS))
            cp = (Path(tmp) / "accounts/demo.student.txt").read_bytes()
            call_command("seed_trial", stdout=StringIO())
            self.assertEqual(Project.objects.count(), 8)
            self.assertEqual(cp, (Path(tmp) / "accounts/demo.student.txt").read_bytes())
            call_command("seed_trial", fresh_set=True, stdout=StringIO())
            self.assertEqual(Project.objects.count(), 16)
