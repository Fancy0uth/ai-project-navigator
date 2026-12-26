from datetime import date
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from . import life
from .core import DemoAccount, Project
from .life_models import Review


@override_settings(PILOT_DEMO=True)
class LifeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.users = {}
        for actor in ("student", "xiaoya", "mentor", "wenhui"):
            user = User.objects.create_user(username=actor)
            user.groups.add(Group.objects.create(name=actor))
            DemoAccount.objects.create(user=user, key=actor)
            cls.users[actor] = user
        cls.other = User.objects.create_user(username="other")
        cls.other.groups.add(Group.objects.get(name="student"))
        DemoAccount.objects.create(user=cls.other, key="student2")
        cls.alias = User.objects.create_user(username="wenhui_alias")
        cls.alias.groups.add(Group.objects.get(name="wenhui"))
        cls.other_mentor = User.objects.create_user(username="other_mentor")
        cls.other_mentor.groups.add(Group.objects.get(name="mentor"))
        DemoAccount.objects.create(user=cls.other_mentor, key="mentor2")

    def setUp(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        self.project = Project.objects.create(
            title="绿芽虚构试用项目",
            student=self.users["student"],
            mentor=self.users["mentor"],
            sim_date=date(2026, 4, 10),
        )

    def act(self, actor, action, data=None, files=None):
        user = self.users[actor]
        key = f"life_{action}"
        if data and data.get("review_id"):
            for option in life.actions(self.project, user):
                initial = option["form"].initial
                if option["key"] == key and initial.get("review_id") == data["review_id"]:
                    data = {**initial, **data}
                    break
        life.perform(self.project, user, key, data or {}, files or {})
        self.project.refresh_from_db()

    def available(self, actor):
        return {action["key"] for action in life.actions(self.project, self.users[actor])}

    def assert_stage(self, expected):
        self.project.refresh_from_db()
        self.assertEqual(self.project.stage, expected)

    def upload(self, name):
        return SimpleUploadedFile(name, b"synthetic test attachment")

    def submit(self):
        self.act(
            "student",
            "save_draft",
            {"support": "希望预约试验场地"},
            {
                "ppt": self.upload("申请.pptx"),
                "team": self.upload("团队.pdf"),
            },
        )
        self.act("student", "submit")

    def pitch(self, decision, note="经会议讨论决定。"):
        self.act("xiaoya", "schedule_pitch", {"meeting_at": "2026-04-10T14:30"})
        self.act("xiaoya", "pitch_decide", {"decision": decision, "rationale": note})

    def contract(self):
        self.submit()
        self.pitch("pass")
        self.act(
            "student",
            "submit_signing",
            files={
                "roadmap": self.upload("三个月路线图.pdf"),
                "budget": self.upload("用款.xlsx"),
                "members": self.upload("成员.pdf"),
            },
        )
        self.act("wenhui", "register_contract", {"signed": True, "contract_date": "2026-04-10"})

    def advance(self, today):
        self.project.sim_date = today
        self.project.save(update_fields=["sim_date"])
        life.tick(self.project, today)

    def organize(self, review):
        data = {"review_id": review.pk}
        self.act("mentor", "review_schedule", {**data, "meeting_at": f"{review.due_on}T15:30"})
        self.act("student", "review_confirm_student", data)
        self.act("mentor", "review_confirm_mentor", data)
        self.act("wenhui", "review_organize", data)
        return data

    def test_application_saves_draft_rejects_replay_and_preserves_three_pitch_rounds(self):
        self.assertNotIn("life_schedule_pitch", self.available("xiaoya"))
        with self.assertRaises(ValidationError):
            self.act("student", "submit")
        self.submit()
        with self.assertRaises(PermissionDenied):
            self.act("student", "submit")
        self.assertEqual(self.project.pitch_rounds.count(), 1)
        self.assertEqual(self.project.pitch_rounds.get().materials.count(), 2)
        self.act("xiaoya", "schedule_pitch", {"meeting_at": "2026-04-10T14:30"})
        with self.assertRaises(PermissionDenied):
            self.act("wenhui", "pitch_decide", {"decision": "pass", "rationale": "无权代录"})
        self.act("xiaoya", "pitch_decide", {"decision": "revise", "rationale": "补首轮数据"})
        for number, decision in ((2, "revise"), (3, "pass")):
            payload = {"note": f"第 {number} 轮补件"}
            life.perform(
                self.project,
                self.users["student"],
                "life_submit_revision",
                payload,
                {
                    "material": self.upload(f"第{number}轮数据.xlsx"),
                },
            )
            self.pitch(decision)
        self.assert_stage("passed")
        self.assertEqual(
            list(self.project.pitch_rounds.values_list("decision", flat=True)), ["revise", "revise", "pass"]
        )
        rounds = [
            item
            for label, item in life.details(self.project, self.users["student"])
            if label.startswith("Pitch 第")
        ]
        self.assertEqual(len(rounds), 3)
        self.assertIn("补首轮数据", rounds[0])
        self.assertIn("录入人 xiaoya", rounds[2])
        self.assertIn("第3轮数据.xlsx", rounds[2])

    def test_archived_application_is_read_only_and_project_owner_is_required(self):
        self.submit()
        self.pitch("stop")
        self.assert_stage("archived")
        for actor in ("student", "xiaoya", "mentor", "wenhui"):
            self.assertFalse(self.available(actor))
        with self.assertRaises(PermissionDenied):
            self.act("student", "submit_revision")
        self.assertEqual(life.details(self.project, self.other), [])
        with self.assertRaises(PermissionDenied):
            life.perform(self.project, self.other, "life_save_draft", {}, {})

    def test_three_month_review_needs_both_confirmations_and_wenhui_final_check(self):
        with self.assertRaises(PermissionDenied):
            self.act("wenhui", "close")
        self.contract()
        self.assertEqual(self.project.contract_date, date(2026, 4, 10))
        self.assertEqual(self.project.funding_records.get().amount, 10000)
        self.advance(date(2026, 7, 9))
        self.assertFalse(self.project.reviews.exists())
        self.advance(date(2026, 7, 10))
        self.advance(date(2026, 7, 10))
        review = self.project.reviews.get(kind=Review.Kind.THREE_MONTH)
        self.assertEqual(self.project.event_set.filter(note__startswith="已发起").count(), 1)
        data = {"review_id": review.pk}
        self.assertFalse(life.actions(self.project, self.other_mentor))
        self.assertFalse(life.details(self.project, self.other_mentor))
        with self.assertRaises(PermissionDenied):
            life.perform(
                self.project,
                self.other_mentor,
                "life_review_schedule",
                {
                    **data,
                    "meeting_at": "2026-07-10T14:00",
                },
                {},
            )
        self.act("mentor", "review_schedule", {**data, "meeting_at": "2026-07-10T14:00"})
        original = life.actions(self.project, self.users["student"])[0]["form"].initial
        self.act("student", "review_confirm_student", data)
        with self.assertRaises(PermissionDenied):
            self.act("wenhui", "review_organize", data)
        self.act("mentor", "review_schedule", {**data, "meeting_at": "2026-07-10T16:00"})
        review.refresh_from_db()
        self.assertIsNone(review.student_confirmed_at)
        with self.assertRaises(ValidationError):
            self.act("student", "review_confirm_student", original)
        self.act("mentor", "review_confirm_mentor", data)
        self.act("student", "review_confirm_student", data)
        with self.assertRaises(PermissionDenied):
            self.act("mentor", "review_decide", {**data, "decision": "graduate", "rationale": "验收通过"})
        self.act("wenhui", "review_organize", data)
        self.act("mentor", "review_decide", {**data, "decision": "graduate", "rationale": "验收通过"})
        self.assert_stage("graduating")
        for actor in ("mentor", "xiaoya"):
            with self.assertRaises(PermissionDenied):
                self.act(actor, "close")
        with self.assertRaises(PermissionDenied):
            life.perform(self.project, self.alias, "life_close", {}, {})
        self.act("wenhui", "close", {"check_note": "已核对毕业决定与需求记录。"})
        with self.assertRaises(PermissionDenied):
            self.act("wenhui", "close")
        self.assert_stage("closed")
        self.assertEqual(self.project.closure.review.decided_by, self.users["mentor"])
        self.assertEqual(self.project.closure.checked_by, self.users["wenhui"])

    def test_extension_then_incubation_and_committee_open_independent_angel_reviews(self):
        self.contract()
        self.advance(date(2026, 7, 10))
        data = self.organize(self.project.reviews.get())
        self.act(
            "mentor",
            "review_decide",
            {
                **data,
                "decision": "extend",
                "rationale": "复核额外实验数据",
                "next_due_on": "2026-08-10",
            },
        )
        self.assert_stage("extended")
        self.assertNotIn("life_close", self.available("wenhui"))
        next_review = self.project.reviews.get(kind=Review.Kind.FOLLOWUP)
        self.assertIsNone(next_review.activated_on)
        self.advance(date(2026, 8, 10))
        data = self.organize(next_review)
        self.act("mentor", "review_decide", {**data, "decision": "incubate", "rationale": "实验结果符合预期"})
        self.assert_stage("incubation")
        self.assertEqual(list(self.project.funding_records.values_list("amount", flat=True)), [10000, 15000])
        self.assertNotIn("life_close", self.available("wenhui"))
        with self.assertRaises(PermissionDenied):
            self.act("mentor", "committee_decide", {"decision": "approve", "rationale": "无权代录"})
        decline = {"decision": "decline", "rationale": "委员会暂缓"}
        self.act("wenhui", "committee_decide", decline)
        self.act("wenhui", "committee_decide", decline)
        self.assertEqual(self.project.committee_decisions.count(), 1)
        self.act("wenhui", "committee_decide", {"decision": "approve", "rationale": "委员会通过"})
        self.assert_stage("angel")
        self.assertEqual(self.project.funding_records.get(kind="angel").equity, 2)
        self.act("wenhui", "angel_dates", {"six_on": "2027-02-10", "twelve_on": "2027-08-10"})
        self.advance(date(2027, 2, 10))
        six = self.project.reviews.get(kind=Review.Kind.ANGEL_SIX)
        self.assertEqual(six.activated_on, date(2027, 2, 10))
        twelve = self.project.reviews.get(kind=Review.Kind.ANGEL_TWELVE)
        self.assertIsNone(twelve.activated_on)
        data = self.organize(six)
        self.act("mentor", "review_decide", {**data, "decision": "continue", "rationale": "进入下一评审周期"})
        self.assert_stage("angel")
        self.advance(date(2027, 8, 10))
        data = self.organize(twelve)
        self.act("mentor", "review_decide", {**data, "decision": "graduate", "rationale": "满足结项指标"})
        self.assert_stage("graduating")
        self.act("wenhui", "close")
        self.assert_stage("closed")

    def test_file_validation_precedes_saving_any_attachment(self):
        with self.assertRaises(ValidationError):
            self.act(
                "student",
                "save_draft",
                {"support": "预约试验场地"},
                {
                    "ppt": self.upload("申请.pptx"),
                    "team": self.upload("非法扩展名.invalid"),
                },
            )
        self.assertFalse(self.project.attachment_set.exists())
        self.assert_stage("draft")
