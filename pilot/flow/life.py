from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .core import (
    Project,
    current_day,
    is_project_mentor,
    log,
    role,
    same_space,
    save_file,
    validate_file,
)
from .life_models import (
    Application,
    Closure,
    CommitteeDecision,
    Funding,
    PitchRound,
    Review,
    Signing,
    SigningCorrection,
)
from .support import REPORT_STATUS, latest_reports, open_requests


def note_field(label, required=True):
    return forms.CharField(
        label=label, required=required, max_length=2000, widget=forms.Textarea(attrs={"rows": 3})
    )


def date_field(label, required=True):
    return forms.DateField(label=label, required=required, widget=forms.DateInput(attrs={"type": "date"}))


def meeting_field(label):
    return forms.DateTimeField(
        label=label,
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )


class DraftForm(forms.Form):
    title = forms.CharField(
        label="修改项目名称", max_length=160, required=False, help_text="留空保留原名称。"
    )
    support = note_field("希望中心提供的支持", required=False)
    ppt = forms.FileField(label="入孵 PPT", required=False)
    team = forms.FileField(label="团队材料", required=False)


class PitchScheduleForm(forms.Form):
    meeting_at = meeting_field("Pitch 时间")
    location = forms.CharField(label="地点或线上会议方式", max_length=240, required=False)


class PitchDecisionForm(forms.Form):
    decision = forms.ChoiceField(
        label="Pitch 会议决定",
        choices=PitchRound.Decision.choices,
        help_text="由小亚录入 Pitch 会议的集体决定。",
    )
    rationale = note_field("会议依据或补件要求")


class RevisionForm(forms.Form):
    note = note_field("补件说明")
    material = forms.FileField(label="补交材料")
    extra = forms.FileField(label="另一份补交材料", required=False)


class SignatureForm(forms.Form):
    roadmap = forms.FileField(label="三个月技术与商业路线图")
    budget = forms.FileField(label="资金使用计划")
    members = forms.FileField(label="团队成员信息")


class SigningReturnForm(forms.Form):
    reason = note_field("请说明哪些签署材料需要更正，以及更正要求")


class SigningCorrectionForm(SignatureForm):
    correction_id = forms.IntegerField(widget=forms.HiddenInput, min_value=1)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for key in ("roadmap", "budget", "members"):
            self.fields[key].required = False

    def clean(self):
        data = super().clean()
        if not any(data.get(key) for key in ("roadmap", "budget", "members")):
            raise ValidationError("请至少选择一份更正后的材料。")
        return data


class ContractForm(forms.Form):
    signed = forms.BooleanField(
        label="双方已完成线下签署",
        help_text="由文慧核对线下签署事实并登记。",
    )
    contract_date = date_field("合同日期")
    check_note = note_field("签署材料核对意见", required=False)


class ReviewForm(forms.Form):
    review_id = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class ReviewScheduleForm(ReviewForm):
    meeting_at = meeting_field("复核会议时间")
    location = forms.CharField(label="地点或线上会议方式", max_length=240, required=False)


class ReviewConfirmationForm(ReviewForm):
    proposal = forms.CharField(widget=forms.HiddenInput)


class ReviewDecisionForm(ReviewForm):
    decision = forms.ChoiceField(
        label="阶段决定",
        choices=(
            (Review.Decision.GRADUATE, Review.Decision.GRADUATE.label),
            (Review.Decision.INCUBATE, Review.Decision.INCUBATE.label),
            (Review.Decision.EXTEND, Review.Decision.EXTEND.label),
        ),
    )
    rationale = note_field("评审依据")
    next_due_on = date_field("延期后的复核日期", required=False)

    def clean(self):
        data = super().clean()
        if data.get("decision") == Review.Decision.EXTEND and not data.get("next_due_on"):
            self.add_error("next_due_on", "延期时请填写下次复核日期。")
        return data


class IncubationReviewDecisionForm(ReviewDecisionForm):
    decision = forms.ChoiceField(
        label="阶段决定",
        choices=(
            (Review.Decision.GRADUATE, Review.Decision.GRADUATE.label),
            (Review.Decision.EXTEND, Review.Decision.EXTEND.label),
        ),
    )


class AngelReviewDecisionForm(ReviewForm):
    decision = forms.ChoiceField(
        label="正式评审决定",
        choices=(
            (Review.Decision.CONTINUE, Review.Decision.CONTINUE.label),
            (Review.Decision.GRADUATE, Review.Decision.GRADUATE.label),
        ),
    )
    rationale = note_field("评审依据")


class FollowupForm(forms.Form):
    due_on = date_field("后续阶段复核日期")


class AngelDatesForm(forms.Form):
    six_on = date_field("已确定的六个月正式评审日期")
    twelve_on = date_field("已确定的十二个月正式评审日期")

    def clean(self):
        data = super().clean()
        if data.get("six_on") and data.get("twelve_on") and data["six_on"] >= data["twelve_on"]:
            self.add_error("twelve_on", "十二个月正式评审日期须晚于六个月正式评审日期。")
        return data


class CommitteeForm(AngelDatesForm):
    decision = forms.ChoiceField(
        label="投资委员会决定",
        choices=(("approve", "准入"), ("decline", "暂不准入")),
        help_text="由文慧录入投资委员会的集体决定。",
    )
    rationale = note_field("委员会决定依据")
    six_on = date_field("已确定的六个月正式评审日期（可稍后登记）", required=False)
    twelve_on = date_field("已确定的十二个月正式评审日期（可稍后登记）", required=False)
    field_order = ("decision", "rationale", "six_on", "twelve_on")

    def clean(self):
        data = super().clean()
        if data.get("decision") == "approve" and bool(data.get("six_on")) != bool(data.get("twelve_on")):
            missing = "twelve_on" if data.get("six_on") else "six_on"
            if missing not in self.errors:
                self.add_error(missing, "请同时登记两个评审日期，或待确定后补登。")
        return data


class CloseForm(forms.Form):
    check_note = note_field("最终核对意见（如有未结事项，可记录处置意见）", required=False)


def _change_stage(project, value):
    project.stage = value
    project.save(update_fields=["stage"])


def _save_draft(project, user, data):
    if data["title"] and data["title"] != project.title:
        project.title = data["title"]
        project.save(update_fields=["title"])
    application, _ = Application.objects.get_or_create(project=project)
    application.support = data["support"]
    for field, label in (("ppt", "入孵 PPT"), ("team", "团队材料")):
        uploaded = data[field]
        if uploaded:
            setattr(application, field, save_file(project, user, uploaded, label))
    application.save()


def _submit(project, user, data):
    application = Application.objects.filter(project=project).first()
    if not application or not (application.support and application.ppt_id and application.team_id):
        raise ValidationError("请先在草稿中填写支持诉求（如无可填写“无”），上传入孵 PPT 和团队材料。")
    application.submitted_at = timezone.now()
    application.save(update_fields=["submitted_at"])
    pitch = PitchRound.objects.create(project=project, number=1)
    pitch.materials.add(application.ppt_id, application.team_id)
    _change_stage(project, "submitted")
    log(project, user, "已正式提交入孵申请，待小亚安排 Pitch。")


def _schedule_pitch(project, user, data):
    pitch = project.pitch_rounds.last()
    if not pitch or pitch.decision:
        raise ValidationError("没有待安排的 Pitch 轮次。")
    if pitch.scheduled_at == data["meeting_at"] and pitch.location == data["location"]:
        return
    verb = "调整" if pitch.scheduled_at else "安排"
    pitch.scheduled_at = data["meeting_at"]
    pitch.location = data["location"]
    pitch.scheduled_by = user
    pitch.save(update_fields=["scheduled_at", "scheduled_by", "location"])
    _change_stage(project, "pitch")
    place = f"，地点或方式为{pitch.location}" if pitch.location else ""
    log(project, user, f"小亚{verb}第 {pitch.number} 轮 Pitch，时间 {_time(pitch.scheduled_at)}{place}。")


def _decide_pitch(project, user, data):
    pitch = project.pitch_rounds.last()
    if not pitch or not pitch.scheduled_at or pitch.decision:
        raise ValidationError("没有已安排且待记录决定的 Pitch 轮次。")
    if not project.is_demo and pitch.scheduled_at > timezone.now():
        raise ValidationError("Pitch 会议尚未开始，请在会议后记录决定。")
    pitch.decision = data["decision"]
    pitch.rationale = data["rationale"]
    pitch.recorded_by = user
    pitch.recorded_at = timezone.now()
    pitch.save(update_fields=["decision", "rationale", "recorded_by", "recorded_at"])
    next_stage = {
        PitchRound.Decision.PASS: "passed",
        PitchRound.Decision.REVISE: "revision",
        PitchRound.Decision.STOP: "archived",
    }[pitch.decision]
    _change_stage(project, next_stage)
    log(
        project,
        user,
        f"小亚代录第 {pitch.number} 轮 Pitch 会议集体决定「{pitch.get_decision_display()}」。{pitch.rationale}",
    )


def _submit_revision(project, user, data):
    previous = project.pitch_rounds.last()
    if not previous or previous.decision != PitchRound.Decision.REVISE:
        raise ValidationError("没有待补件的 Pitch 决定。")
    pitch = PitchRound.objects.create(project=project, number=previous.number + 1, student_note=data["note"])
    for uploaded in (data["material"], data["extra"]):
        if uploaded:
            pitch.materials.add(save_file(project, user, uploaded, f"第 {pitch.number} 轮 Pitch 补件"))
    _change_stage(project, "submitted")
    log(project, user, f"已提交第 {pitch.number} 轮 Pitch 补件，待小亚排会。{pitch.student_note}")


def _submit_signing(project, user, data):
    if Signing.objects.filter(project=project).exists():
        raise PermissionDenied
    Signing.objects.create(
        project=project,
        roadmap=save_file(project, user, data["roadmap"], "三个月技术与商业路线图"),
        budget=save_file(project, user, data["budget"], "资金使用计划"),
        members=save_file(project, user, data["members"], "签署成员信息"),
    )
    log(project, user, "已提交签署材料，待文慧核对并登记合同日。")


def _return_signing(project, user, data):
    signing = project.signing
    if (
        signing.registered_at
        or project.contract_date
        or project.signing_corrections.filter(corrected_at=None).exists()
    ):
        raise PermissionDenied
    record = SigningCorrection.objects.create(
        project=project,
        number=project.signing_corrections.count() + 1,
        submitted_at=signing.submitted_at,
        requested_by=user,
        reason=data["reason"],
        roadmap_id=signing.roadmap_id,
        budget_id=signing.budget_id,
        members_id=signing.members_id,
    )
    log(project, user, f"文慧退回第 {record.number} 版签署材料。{record.reason}")


def _correct_signing(project, user, data):
    record = project.signing_corrections.filter(pk=data["correction_id"], corrected_at=None).first()
    if not record or project.contract_date or project.signing.registered_at:
        raise ValidationError("签署材料已变化，请查看文慧最新的更正要求。")
    signing = project.signing
    number = record.number + 1
    for key, label in (
        ("roadmap", "三个月技术与商业路线图"),
        ("budget", "资金使用计划"),
        ("members", "签署成员信息"),
    ):
        if data[key]:
            setattr(signing, key, save_file(project, user, data[key], f"{label} · 第 {number} 版"))
    record.corrected_at = signing.submitted_at = timezone.now()
    signing.save(update_fields=["roadmap", "budget", "members", "submitted_at"])
    record.save(update_fields=["corrected_at"])
    log(project, user, f"提交第 {number} 版签署材料，待文慧核对。")


def _register_contract(project, user, data):
    signing = Signing.objects.filter(project=project).first()
    if not signing or signing.registered_at or project.contract_date:
        raise PermissionDenied
    if data["contract_date"] > current_day(project):
        raise ValidationError("合同日期不能晚于当前日期。")
    signing.registered_by = user
    signing.registered_at = timezone.now()
    signing.check_note = data["check_note"]
    signing.save(update_fields=["registered_by", "registered_at", "check_note"])
    project.contract_date = data["contract_date"]
    project.stage = "pre"
    project.save(update_fields=["contract_date", "stage"])
    Funding.objects.create(project=project, kind=Funding.Kind.PRE, amount=10000)
    log(
        project,
        user,
        f"签署材料已核对归档，文慧代登记合同日 {project.contract_date}，项目进入预孵化。{signing.check_note}",
    )


ANGEL_KINDS = (Review.Kind.ANGEL_SIX, Review.Kind.ANGEL_TWELVE)
ACTIVE_REVIEW_STAGES = ("pre", "incubation", "extended", "angel")


def _new_review(project, kind, due_on):
    last = project.reviews.last()
    return Review.objects.create(
        project=project, number=last.number + 1 if last else 1, kind=kind, due_on=due_on
    )


def _add_months(value, count):
    year, offset = divmod(value.year * 12 + value.month - 1 + count, 12)
    month = offset + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _stage_reviews(project):
    reviews = project.reviews.filter(decision="")
    return (
        reviews.filter(kind__in=ANGEL_KINDS)
        if project.stage == "angel"
        else reviews.exclude(kind__in=ANGEL_KINDS)
    )


@transaction.atomic
def tick(project, today):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if project.stage not in ACTIVE_REVIEW_STAGES:
        return
    if project.stage == "pre" and project.contract_date:
        due_on = _add_months(project.contract_date, 3)
        if today >= due_on and not project.reviews.filter(kind=Review.Kind.THREE_MONTH).exists():
            _new_review(project, Review.Kind.THREE_MONTH, due_on)
    for review in _stage_reviews(project).filter(activated_on__isnull=True, due_on__lte=today):
        review.activated_on = today
        review.save(update_fields=["activated_on"])
        log(project, None, f"已发起{review.get_kind_display()}安排，节点日期 {review.due_on}。")


def _followup(project, user, data):
    if project.stage != "incubation" or _stage_reviews(project).exists():
        raise PermissionDenied
    _new_review(project, Review.Kind.FOLLOWUP, data["due_on"])
    log(project, user, f"已登记后续阶段复核日期 {data['due_on']}。")


def transfer_mentor(project, user, data):
    """Called under the project lock. A previous proposal cannot bind the new mentor."""
    from .dashboard import may_transfer

    if not same_space(project, user) or not may_transfer(project, user):
        raise PermissionDenied
    if project.mentor_id != data["previous"]:
        raise ValidationError("导师信息已更新，请先核对现在的项目导师。")
    previous = project.mentor
    if project.stage in ACTIVE_REVIEW_STAGES:
        _stage_reviews(project).filter(proposed_at__isnull=False).update(
            proposed_at=None,
            location="",
            proposed_by=None,
            proposal_number=F("proposal_number") + 1,
            student_confirmed_at=None,
            director_confirmed_at=None,
            director_confirmed_by=None,
            organized_at=None,
            organized_by=None,
        )
    project.mentor = data["mentor"]
    project.save(update_fields=["mentor"])
    log(project, user, f"项目导师从{_person(previous)}更换为{_person(project.mentor)}。{data['reason']}")


def _schedule_review(project, user, review, data):
    if timezone.template_localtime(data["meeting_at"]).date() < review.due_on:
        raise ValidationError("会议时间须为本次评审节点日期或以后。")
    if review.proposed_at == data["meeting_at"] and review.location == data["location"]:
        return
    review.proposed_at = data["meeting_at"]
    review.location = data["location"]
    review.proposal_number += 1
    review.proposed_by = user
    review.student_confirmed_at = None
    review.director_confirmed_at = None
    review.director_confirmed_by = None
    review.organized_at = None
    review.organized_by = None
    review.save(
        update_fields=[
            "proposed_at",
            "proposed_by",
            "student_confirmed_at",
            "director_confirmed_at",
            "director_confirmed_by",
            "location",
            "proposal_number",
            "organized_at",
            "organized_by",
        ]
    )
    place = f"，地点或方式为{review.location}" if review.location else ""
    log(
        project,
        user,
        f"提出{review.get_kind_display()}时间 {_time(review.proposed_at)}{place}，待学生和项目导师分别确认。",
    )


def _confirm_review_student(project, user, review, data):
    review.student_confirmed_at = timezone.now()
    review.save(update_fields=["student_confirmed_at"])
    log(project, user, f"学生确认{review.get_kind_display()}时间。")


def _confirm_review_mentor(project, user, review, data):
    review.director_confirmed_by = user
    review.director_confirmed_at = timezone.now()
    review.save(update_fields=["director_confirmed_by", "director_confirmed_at"])
    log(project, user, f"项目导师确认{review.get_kind_display()}时间。")


def _organize_review(project, user, review, data):
    review.organized_at = timezone.now()
    review.organized_by = user
    review.save(update_fields=["organized_at", "organized_by"])
    log(project, user, f"文慧已组织{review.get_kind_display()}。")


def _decide_review(project, user, review, data):
    if not project.is_demo and review.proposed_at > timezone.now():
        raise ValidationError("评审会议尚未开始，请在会议后记录决定。")
    decision = data["decision"]
    if decision == Review.Decision.INCUBATE and project.stage == "incubation":
        raise ValidationError("项目已经进入孵化阶段。")
    if decision == Review.Decision.EXTEND:
        next_due = data["next_due_on"]
        meeting_day = timezone.template_localtime(review.proposed_at).date()
        if next_due <= max(meeting_day, current_day(project)):
            raise ValidationError("下次复核日期须晚于本次会议日期和当前业务日期。")
        _new_review(project, Review.Kind.FOLLOWUP, next_due)
    review.decision = decision
    review.rationale = data["rationale"]
    review.decided_at = timezone.now()
    review.decided_by = user
    review.save(update_fields=["decision", "rationale", "decided_at", "decided_by"])
    if decision == Review.Decision.INCUBATE:
        Funding.objects.get_or_create(
            project=project, kind=Funding.Kind.INCUBATION, defaults={"amount": 15000}
        )
        _change_stage(project, "incubation")
    elif decision == Review.Decision.EXTEND:
        _change_stage(project, "extended")
    elif decision == Review.Decision.GRADUATE:
        _change_stage(project, "graduating")
    log(
        project,
        user,
        f"项目导师记录{review.get_kind_display()}决定「{review.get_decision_display()}」。{review.rationale}",
    )


def _committee(project, user, data):
    approved = data["decision"] == "approve"
    if not approved and (data.get("six_on") or data.get("twelve_on")):
        raise ValidationError("暂不准入时无需填写正式评审日期，请清空日期后再提交。")
    previous = project.committee_decisions.order_by("pk").last()
    if previous and not approved and not previous.approved and previous.rationale == data["rationale"]:
        return
    CommitteeDecision.objects.create(
        project=project, approved=approved, rationale=data["rationale"], recorded_by=user
    )
    if approved:
        Funding.objects.create(project=project, kind=Funding.Kind.ANGEL, amount=100000, equity=2)
        _change_stage(project, "angel")
    decision = "准入" if approved else "暂不准入"
    log(project, user, f"文慧代录投资委员会天使轮集体决定「{decision}」。{data['rationale']}")
    if approved and data["six_on"]:
        _angel_dates(project, user, data)


def _angel_dates(project, user, data):
    _new_review(project, Review.Kind.ANGEL_SIX, data["six_on"])
    _new_review(project, Review.Kind.ANGEL_TWELVE, data["twelve_on"])
    log(
        project,
        user,
        f"已登记天使轮正式评审日期，六个月节点 {data['six_on']}，十二个月节点 {data['twelve_on']}。",
    )


def unchecked_reports(project):
    return [
        report
        for report in latest_reports(project)
        if report.status in (REPORT_STATUS.PENDING, REPORT_STATUS.REJECTED)
    ]


def _close(project, user, data):
    review = project.reviews.filter(decision=Review.Decision.GRADUATE).last()
    if not review or Closure.objects.filter(project=project).exists():
        raise PermissionDenied
    if not data["check_note"] and (open_requests(project).exists() or unchecked_reports(project)):
        raise ValidationError("仍有未结需求或月报，请先处理，或在核对意见中记录处置方式。")
    Closure.objects.create(project=project, review=review, checked_by=user, check_note=data["check_note"])
    _change_stage(project, "closed")
    log(project, user, f"文慧完成最后核对，确认项目结项。{data['check_note']}")


@dataclass(frozen=True)
class Action:
    key: str
    title: str
    form: type
    handler: object
    initial: dict | None = None
    review: Review | None = None


def _base_actions(project, actor):
    stage = project.stage
    if stage == "draft" and actor == "student":
        saved = Application.objects.filter(project=project).first()
        yield Action(
            "life_save_draft",
            "保存申请草稿",
            DraftForm,
            _save_draft,
            {
                "title": project.title,
                "support": saved.support if saved else "",
            },
        )
        yield Action("life_submit", "正式提交入孵申请", forms.Form, _submit)
    if stage == "submitted" and actor == "xiaoya":
        yield Action("life_schedule_pitch", "安排 Pitch", PitchScheduleForm, _schedule_pitch)
    if stage == "pitch" and actor == "xiaoya":
        pitch = project.pitch_rounds.last()
        if pitch and pitch.scheduled_at and not pitch.decision:
            if project.is_demo or pitch.scheduled_at <= timezone.now():
                yield Action("life_pitch_decide", "小亚代录 Pitch 会议决定", PitchDecisionForm, _decide_pitch)
            yield Action(
                "life_reschedule_pitch",
                "调整 Pitch 时间或地点",
                PitchScheduleForm,
                _schedule_pitch,
                {"meeting_at": pitch.scheduled_at, "location": pitch.location},
            )
    if stage == "revision" and actor == "student":
        yield Action("life_submit_revision", "提交本轮补件", RevisionForm, _submit_revision)
    if stage == "passed":
        has_signing = Signing.objects.filter(project=project).exists()
        pending = project.signing_corrections.filter(corrected_at=None).first()
        if pending:
            if actor == "student":
                yield Action(
                    "life_correct_signing",
                    "更正并重交签署材料",
                    SigningCorrectionForm,
                    _correct_signing,
                    {"correction_id": pending.pk},
                )
            return
        if actor == "student" and not has_signing:
            yield Action("life_submit_signing", "提交签署材料", SignatureForm, _submit_signing)
        if actor == "wenhui" and has_signing:
            yield Action(
                "life_register_contract", "文慧核对归档并登记合同日", ContractForm, _register_contract
            )
            yield Action("life_return_signing", "退回签署材料", SigningReturnForm, _return_signing)
    if stage == "incubation" and actor == "wenhui":
        if not _stage_reviews(project).exists():
            yield Action("life_schedule_followup", "登记后续阶段复核日期", FollowupForm, _followup)
        yield Action("life_committee_decide", "文慧代录投资委员会准入决定", CommitteeForm, _committee)
    if stage == "angel" and actor == "wenhui" and not project.reviews.filter(kind__in=ANGEL_KINDS).exists():
        yield Action("life_angel_dates", "登记天使轮正式评审日期", AngelDatesForm, _angel_dates)
    if stage == "graduating" and actor == "wenhui":
        if project.reviews.filter(decision=Review.Decision.GRADUATE).exists():
            yield Action("life_close", "最后核对并确认结项", CloseForm, _close)


def _review_actions(project, actor):
    if project.stage not in ACTIVE_REVIEW_STAGES or actor not in ("mentor", "student", "wenhui"):
        return
    for review in _stage_reviews(project).filter(
        activated_on__isnull=False, due_on__lte=current_day(project)
    ):
        initial = {"review_id": review.pk}
        label = review.get_kind_display()
        if review.organized_at:
            if actor == "mentor" and (project.is_demo or review.proposed_at <= timezone.now()):
                form = ReviewDecisionForm
                if review.kind in ANGEL_KINDS:
                    form = AngelReviewDecisionForm
                elif project.stage == "incubation":
                    form = IncubationReviewDecisionForm
                yield Action("life_review_decide", f"记录{label}决定", form, _decide_review, initial, review)
            if actor == "mentor":
                yield Action(
                    "life_review_schedule",
                    f"调整{label}安排",
                    ReviewScheduleForm,
                    _schedule_review,
                    {**initial, "meeting_at": review.proposed_at, "location": review.location},
                    review,
                )
            continue
        if actor == "mentor":
            title = "调整" if review.proposed_at else "提出"
            schedule_initial = {**initial, "meeting_at": review.proposed_at, "location": review.location}
            yield Action(
                "life_review_schedule",
                f"{title}{label}时间",
                ReviewScheduleForm,
                _schedule_review,
                schedule_initial,
                review,
            )
        if not review.proposed_at:
            continue
        confirmation = {**initial, "proposal": proposal_token(review)}
        time = _time(review.proposed_at)
        if actor == "student" and not review.student_confirmed_at:
            yield Action(
                "life_review_confirm_student",
                f"学生确认{label}时间 · {time}",
                ReviewConfirmationForm,
                _confirm_review_student,
                confirmation,
                review,
            )
        if actor == "mentor" and not review.director_confirmed_at:
            yield Action(
                "life_review_confirm_mentor",
                f"项目导师确认{label}时间 · {time}",
                ReviewConfirmationForm,
                _confirm_review_mentor,
                confirmation,
                review,
            )
        if actor == "wenhui" and review.student_confirmed_at and review.director_confirmed_at:
            yield Action(
                "life_review_organize",
                f"确认组织{label} · {time}",
                ReviewConfirmationForm,
                _organize_review,
                confirmation,
                review,
            )


def proposal_token(review):
    return f"{review.pk}.{review.proposal_number}.{review.proposed_at.isoformat()}"


def _actions(project, user):
    if not same_space(project, user):
        return
    actor = role(user)
    if actor == "student" and project.student_id != user.pk:
        return
    if actor == "mentor" and not is_project_mentor(project, user):
        return
    yield from _base_actions(project, actor)
    yield from _review_actions(project, actor)


def actions(project, user):
    return [
        {"key": option.key, "title": option.title, "form": option.form(initial=option.initial)}
        for option in _actions(project, user)
    ]


@transaction.atomic
def perform(project, user, key, post, files):
    locked = Project.objects.select_for_update().get(pk=project.pk)
    for option in _actions(locked, user):
        if option.key != key:
            continue
        if option.review and str(option.review.pk) != str(post.get("review_id")):
            continue
        form = option.form(post, files)
        if not form.is_valid():
            raise ValidationError([message for errors in form.errors.values() for message in errors])
        if (
            isinstance(form, ReviewConfirmationForm)
            and form.cleaned_data["proposal"] != option.initial["proposal"]
        ):
            raise ValidationError("会议时间已调整，请查看并确认最新时间。")
        for field, definition in form.fields.items():
            if isinstance(definition, forms.FileField) and form.cleaned_data[field]:
                validate_file(form.cleaned_data[field])
        if option.review:
            option.handler(locked, user, option.review, form.cleaned_data)
        else:
            option.handler(locked, user, form.cleaned_data)
        if key in {
            "life_register_contract",
            "life_schedule_followup",
            "life_angel_dates",
            "life_committee_decide",
        }:
            tick(locked, current_day(locked))
        project.stage = locked.stage
        project.contract_date = locked.contract_date
        return
    raise PermissionDenied


def _time(value):
    return timezone.template_localtime(value).strftime("%Y-%m-%d %H:%M") if value else "待安排"


def _person(user):
    return (user.get_full_name() or user.get_username()) if user else "已注销账号"


def _file(attachment):
    return attachment.original_name if attachment else "待上传"


def details(project, user):
    return [row for chapter in chapters(project, user) for row in chapter["rows"]]


def chapters(project, user):
    if not same_space(project, user):
        return []
    actor = role(user)
    if project.stage == "draft" and actor != "student":
        return []
    if actor == "student" and user.pk != project.student_id:
        return []
    if actor == "mentor" and not is_project_mentor(project, user):
        return []
    sections = []

    def section(anchor, title):
        rows = []
        sections.append({"anchor": "archive-" + anchor, "title": title, "rows": rows})
        return rows

    rows = section("application", "入孵申请")
    application = Application.objects.filter(project=project).select_related("ppt", "team").first()
    if application and (application.submitted_at or user.pk == project.student_id):
        rows.extend(
            [
                ("申请支持诉求", application.support or "待填写"),
                ("入孵 PPT", _file(application.ppt)),
                ("团队材料", _file(application.team)),
            ]
        )
    rows = section("pitch", "Pitch 与复评")
    for pitch in project.pitch_rounds.prefetch_related("materials").select_related("recorded_by"):
        history = [f"会议时间 {_time(pitch.scheduled_at)}"]
        if pitch.location:
            history.append(f"地点或方式 {pitch.location}")
        history.append("本轮材料 " + "、".join(_file(item) for item in pitch.materials.all()))
        if pitch.student_note:
            history.append(f"补件说明 {pitch.student_note}")
        if pitch.decision:
            history.append(
                f"会议决定「{pitch.get_decision_display()}」 · 录入人 {_person(pitch.recorded_by)} · {_time(pitch.recorded_at)}"
            )
            history.append(pitch.rationale)
        rows.append((f"Pitch 第 {pitch.number} 轮", "\n".join(history)))
    rows = section("signing", "签署与合同")
    signing = (
        Signing.objects.filter(project=project)
        .select_related("roadmap", "budget", "members", "registered_by")
        .first()
    )
    if signing:
        history = list(
            project.signing_corrections.select_related("roadmap", "budget", "members", "requested_by")
        )
        for record in history:
            items = "、".join(_file(item) for item in (record.roadmap, record.budget, record.members))
            rows.append(
                (
                    f"签署材料第 {record.number} 版 · 已退回",
                    f"{_time(record.submitted_at)} 提交 · {items}\n"
                    f"{_person(record.requested_by)} · {_time(record.requested_at)}\n{record.reason}",
                )
            )
        if history and history[-1].corrected_at:
            rows.append((f"签署材料第 {history[-1].number + 1} 版", f"{_time(signing.submitted_at)} 已更正"))
        rows.extend(
            [
                ("三个月技术与商业路线图", _file(signing.roadmap)),
                ("资金使用计划", _file(signing.budget)),
                ("团队成员信息", _file(signing.members)),
            ]
        )
        if signing.registered_at:
            rows.append(
                (
                    "合同登记",
                    f"{project.contract_date} · 核对人 {_person(signing.registered_by)} · {_time(signing.registered_at)}",
                )
            )
            if signing.check_note:
                rows.append(("签署材料核对意见", signing.check_note))
    rows = section("review", "阶段复核与会议")
    if project.contract_date:
        rows.append(("三个月复核节点", str(_add_months(project.contract_date, 3))))
    if project.stage == "angel" and not project.reviews.filter(kind__in=ANGEL_KINDS).exists():
        rows.append(("天使轮正式评审", "六个月、十二个月节点日期待登记"))
    for review in project.reviews.select_related("decided_by", "organized_by", "director_confirmed_by"):
        status = [f"节点日期 {review.due_on}"]
        applicable = project.stage in ACTIVE_REVIEW_STAGES and (
            (review.kind in ANGEL_KINDS) == (project.stage == "angel")
        )
        if not review.decision and not applicable:
            status.append("项目已转段，此节点停止办理")
        if review.proposed_at:
            status.append(f"会议时间 {_time(review.proposed_at)}")
            if review.location:
                status.append(f"地点或方式 {review.location}")
            status.append(
                f"学生 {_time(review.student_confirmed_at)}" if review.student_confirmed_at else "学生待确认"
            )
            status.append(
                f"项目导师 {_time(review.director_confirmed_at)}"
                if review.director_confirmed_at
                else "项目导师待确认"
            )
        elif review.activated_on and applicable:
            status.append("待提出会议时间")
        elif applicable:
            status.append("待到期")
        if review.organized_at:
            status.append(f"组织人 {_person(review.organized_by)} · {_time(review.organized_at)}")
        if review.decision:
            status.append(
                f"决定「{review.get_decision_display()}」 · {_person(review.decided_by)} · {_time(review.decided_at)}"
            )
            status.append(review.rationale)
        rows.append((f"{review.get_kind_display()} · 第 {review.number} 次", "\n".join(status)))
    rows = section("funds", "资金与投资记录")
    incubation_total = 0
    for funding in project.funding_records.all():
        amount = f"{funding.amount:,} 元"
        if funding.equity is not None:
            amount += f" · 占股 {funding.equity.normalize():f}%"
        if funding.kind in (Funding.Kind.PRE, Funding.Kind.INCUBATION):
            incubation_total += funding.amount
        rows.append((f"{funding.get_kind_display()}阶段资金", amount))
    if incubation_total:
        rows.append(("预孵化与孵化资金合计", f"{incubation_total:,} 元"))
    for decision in project.committee_decisions.select_related("recorded_by").order_by("pk"):
        status = "准入" if decision.approved else "暂不准入"
        rows.append(
            (
                "投资委员会决定",
                f"{status} · 录入人 {_person(decision.recorded_by)} · {_time(decision.recorded_at)}｜{decision.rationale}",
            )
        )
    rows = section("closure", "毕业与结项核对")
    if project.stage in ("graduating", "closed") and role(user) == "wenhui":
        pending = [f"{item.subject}（{item.get_status_display()}）" for item in open_requests(project)]
        rows.append(("结项核对时的未结需求", "、".join(pending) or "无未结需求"))
        reports = [f"{r.month:%Y-%m}（{r.get_status_display()}）" for r in unchecked_reports(project)]
        rows.append(("结项核对时的未结月报", "、".join(reports) or "无未结月报"))
    closure = Closure.objects.filter(project=project).select_related("checked_by").first()
    if closure:
        rows.append(
            (
                "项目结项确认",
                f"{_person(closure.checked_by)} · {_time(closure.checked_at)} {closure.check_note}".strip(),
            )
        )
    sections = [chapter for chapter in sections if chapter["rows"]]
    focus = {
        "passed": "signing",
        "pre": "review",
        "incubation": "review",
        "extended": "review",
        "angel": "review",
        "graduating": "closure",
        "closed": "closure",
    }.get(project.stage, "pitch")
    selected = next((s for s in sections if s["anchor"] == "archive-" + focus), None)
    if sections:
        (selected or sections[-1])["expanded"] = True
    return sections
