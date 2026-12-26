import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .accounts import issue_code, make_user
from .core import AccessCode, DemoAccount, Project, center_username, role


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
    PILOT_DEMO=False,
    PILOT_QUICK=False,
    PILOT_XIAOYA_USERNAME="office.x",
    PILOT_WENHUI_USERNAME="office.w",
    ALLOWED_HOSTS=["localhost", "testserver"],
)
class CenterAccessTests(TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(RUNTIME=tmp, MEDIA_ROOT=tmp / "uploads"))
        self.tmp = tmp
        cache.clear()

    def setup_center(self, **options):
        with self.captureOnCommitCallbacks(execute=True):
            call_command("setup_center", stdout=StringIO(), **options)

    def card(self, name):
        lines = (self.tmp / "center" / f"{name}.txt").read_text(encoding="utf-8-sig").splitlines()
        return next(line.split(" ", 1)[1] for line in lines if line.startswith("激活码 "))

    def activate(self, name, code, password="Synthetic!Pass-4527", client=None):
        return (client or self.client).post(
            reverse("activate"),
            {
                "username": name,
                "code": code,
                "new_password1": password,
                "new_password2": password,
            },
        )

    def teacher(self):
        self.setup_center()
        self.assertEqual(self.activate("office.w", self.card("wenhui")).status_code, 302)
        return User.objects.get(username="office.w")

    def test_first_boot_is_empty_and_private_cards_are_single_use(self):
        self.setup_center()
        self.assertEqual(User.objects.count(), 2)
        self.assertFalse(User.objects.filter(is_active=True).exists())
        self.assertFalse(Project.objects.exists())
        self.assertFalse(DemoAccount.objects.exists())
        self.assertNotContains(self.client.get("/login/"), "/demo/")
        self.assertEqual(self.client.get("/demo/").status_code, 404)
        with self.assertRaises(CommandError):
            call_command("seed_trial", stdout=StringIO())
        raw = self.card("wenhui")
        self.setup_center()
        self.assertEqual(self.card("wenhui"), raw)
        issued = AccessCode.objects.get(user__username="office.w")
        self.assertNotIn(raw, issued.password_hash)
        self.assertEqual(self.activate("office.w", raw, password="1234").status_code, 400)
        issued.refresh_from_db()
        self.assertIsNone(issued.used_at)
        self.assertRedirects(self.activate("office.w", raw), "/")
        self.assertEqual(self.activate("office.w", raw, client=Client()).status_code, 400)
        self.assertTrue(AccessCode.objects.filter(user__username="office.w", used_at__isnull=False).exists())
        page = self.client.get("/")
        self.assertContains(page, "暂无已提交的申请")
        self.assertNotContains(page, "演示")
        self.assertNotContains(page, "试用")
        self.assertContains(page, "账号管理")
        self.assertIn("no-store", page.headers["Cache-Control"])

    def test_expiration_reissue_and_revocation(self):
        self.setup_center()
        raw = self.card("xiaoya")
        AccessCode.objects.filter(user__username="office.x").update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(self.activate("office.x", raw).status_code, 400)
        self.setup_center(reissue="xiaoya")
        self.assertNotEqual(self.card("xiaoya"), raw)
        self.assertEqual(self.activate("office.x", raw).status_code, 400)
        self.assertRedirects(self.activate("office.x", self.card("xiaoya")), "/")
        member = make_user("new.mentor", "导师", "mentor")
        _, old = issue_code(member)
        new_page = self.client.post("/accounts/", {"action": "reissue", "username": member.username})
        fresh = new_page.context["raw"]
        self.assertNotEqual(old, fresh)
        self.assertEqual(self.activate(member.username, old, client=Client()).status_code, 400)
        self.client.post("/accounts/", {"action": "revoke", "username": member.username})
        self.assertEqual(self.activate(member.username, fresh, client=Client()).status_code, 400)

    def test_suspension_preserves_records_invalidates_codes_and_requires_a_new_activation(self):
        staff = self.teacher()
        member = make_user("pause.student", "学生", "student")
        _, raw = issue_code(member, staff)
        other = Client()
        self.assertRedirects(self.activate(member.username, raw, client=other), "/")
        project = Project.objects.create(title="保留原记录", student=member)
        _, stale = issue_code(member, staff)
        data = {"action": "pause", "username": member.username, "reason": "本期结束"}
        self.assertEqual(other.post("/accounts/", data).status_code, 403)
        self.assertEqual(
            self.client.post("/accounts/", {**data, "username": staff.username}).status_code, 404
        )
        self.client.post("/accounts/", {**data, "reason": "  "})
        self.assertEqual(other.get("/").status_code, 200)
        self.assertRedirects(self.client.post("/accounts/", data), "/accounts/")
        member.refresh_from_db()
        self.assertFalse(member.is_active)
        self.assertFalse(member.has_usable_password())
        self.assertEqual(member.suspensions.get().paused_by, staff)
        self.assertEqual(other.get("/").status_code, 302)
        self.assertEqual(self.activate(member.username, stale, client=other).status_code, 400)
        self.assertContains(self.client.get("/accounts/"), "本期结束")
        reset = self.client.post("/accounts/", {"action": "reissue", "username": member.username}).context[
            "raw"
        ]
        self.assertRedirects(self.activate(member.username, reset, client=other), "/")
        self.assertContains(other.get("/"), project.title)
        self.assertIsNotNone(member.suspensions.get().resumed_at)

    def test_center_can_invite_only_students_and_mentors(self):
        adm = self.teacher()
        for kind in ("student", "mentor"):
            response = self.client.post(
                "/accounts/",
                {
                    "action": "invite",
                    "username": "people." + kind,
                    "name": "姓名" + kind,
                    "role": kind,
                },
            )
            self.assertContains(response, "激活码已生成")
            self.assertIn("no-store", response.headers["Cache-Control"])
            card = response.context["code"]
            self.assertEqual(card.issued_by, adm)
            self.assertFalse(card.user.is_active)
            self.assertFalse(card.user.has_usable_password())
            person = Client()
            self.assertRedirects(
                self.activate(card.user.username, response.context["raw"], client=person), "/"
            )
            card.user.refresh_from_db()
            self.assertEqual(role(card.user), kind)
            self.assertEqual(person.get("/accounts/").status_code, 403)
            self.assertEqual(person.post("/accounts/", {"action": "invite"}).status_code, 403)
            self.assertNotContains(person.get("/"), "演示")
            self.assertEqual(person.get("/kit/").status_code, 404)
            self.assertEqual(person.get("/templates/").status_code, 200)
        for kind in ("xiaoya", "wenhui", "staff", "other"):
            self.assertContains(
                self.client.post(
                    "/accounts/",
                    {
                        "action": "invite",
                        "username": "noinvites",
                        "name": "重复老师",
                        "role": kind,
                    },
                ),
                "errorlist",
            )
        self.assertEqual(
            self.client.post("/accounts/", {"action": "reissue", "username": "office.x"}).status_code, 404
        )
        self.assertFalse(User.objects.filter(username="noinvites").exists())
        self.assertContains(self.client.get("/accounts/?q=people.student"), "people.student")
        self.assertNotContains(self.client.get("/accounts/?q=people.student"), "people.mentor")

    def test_password_change_keeps_current_session_and_invalidates_others(self):
        teacher = self.teacher()
        other = Client()
        other.force_login(teacher)
        response = self.client.post(
            "/password/",
            {
                "old_password": "Synthetic!Pass-4527",
                "new_password1": "Personal!Secret-89",
                "new_password2": "Personal!Secret-89",
            },
        )
        self.assertRedirects(response, "/")
        self.assertEqual(other.get("/").status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_cannot_repurpose_an_existing_or_misconfigured_account(self):
        intruder = User.objects.create_user(username=center_username("wenhui"))
        intruder.groups.add(Group.objects.create(name="student"))
        with self.assertRaises(CommandError):
            self.setup_center()
        self.assertEqual(role(intruder), "student")
        self.assertFalse(User.objects.filter(username=center_username("xiaoya")).exists())
        for group in ("xiaoya", "wenhui"):
            alias = User.objects.create_user(username=group + ".alias")
            alias.groups.add(Group.objects.get_or_create(name=group)[0])
            self.assertEqual(role(alias), "")
            self.client.force_login(alias)
            self.assertRedirects(self.client.get("/"), "/login/", fetch_redirect_response=False)

    def test_login_redirects_only_within_this_portal_and_obeys_csrf(self):
        teacher = self.teacher()
        self.client.post("/logout/")
        credentials = {"username": teacher.username, "password": "Synthetic!Pass-4527"}
        self.assertRedirects(self.client.post("/login/", {**credentials, "next": "//outside.invalid/"}), "/")
        self.client.post("/logout/")
        self.assertRedirects(self.client.post("/login/", {**credentials, "next": "/accounts/"}), "/accounts/")
        csrf = Client(enforce_csrf_checks=True)
        self.assertEqual(csrf.post("/login/", credentials).status_code, 403)
        self.assertEqual(csrf.post("/activate/", {}).status_code, 403)
        self.assertEqual(csrf.get("/logout/").status_code, 405)
        self.assertEqual(csrf.post("/quick/", {}).status_code, 403)

    @override_settings(PILOT_QUICK=True, PILOT_DEMO=True)
    def test_local_demo_is_opt_in_allowlisted_and_has_no_account_admin(self):
        regular = User.objects.create_user(username="student")
        regular.groups.add(Group.objects.create(name="student"))
        local = Client(REMOTE_ADDR="127.0.0.1", HTTP_HOST="localhost")
        self.assertEqual(local.post("/quick/", {"username": regular.username}).status_code, 404)
        self.assertNotIn("_auth_user_id", local.session)
        call_command("seed_trial", stdout=StringIO())
        self.assertEqual(DemoAccount.objects.count(), 4)
        self.assertEqual(
            list(Project.objects.values_list("student__username", flat=True).distinct()), ["demo.student"]
        )
        self.assertEqual(local.get("/demo/").content.count(b'name="username"'), 4)
        self.assertNotContains(local.get("/login/"), 'name="username" value="demo.')
        for flags in (
            {"HTTP_X_FORWARDED_FOR": "192.0.2.1"},
            {"HTTP_FORWARDED": "for=localhost"},
            {"REMOTE_ADDR": "192.0.2.1"},
            {"secure": True},
        ):
            self.assertEqual(local.get("/demo/", **flags).status_code, 404)
            self.assertEqual(local.post("/quick/", {"username": "demo.wenhui"}, **flags).status_code, 403)
        self.assertRedirects(local.post("/quick/", {"username": "demo.wenhui"}), "/")
        self.assertEqual(local.get("/accounts/").status_code, 403)
        self.assertEqual(local.get("/password/").status_code, 403)
        self.assertEqual(local.get("/kit/").status_code, 200)
        with override_settings(PILOT_DEMO=False):
            self.assertRedirects(local.get("/"), "/login/", fetch_redirect_response=False)
            self.assertNotIn("_auth_user_id", local.session)

    @override_settings(PILOT_DEMO=True)
    def test_seed_fails_closed_on_name_collision_and_preserves_user(self):
        taken = User.objects.create_user(username="demo.mentor", first_name="已存在成员")
        taken.groups.add(Group.objects.create(name="student"))
        with self.assertRaises(CommandError):
            call_command("seed_trial", stdout=StringIO())
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(role(taken), "student")
        self.assertFalse(DemoAccount.objects.exists())
        self.assertFalse(Project.objects.exists())
