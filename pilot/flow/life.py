from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .core import Project, current_day, is_project_mentor, log, role, save_file, validate_file
from .life_models import Application, Closure, CommitteeDecision, Funding, PitchRound, Review, Signing
from .support import open_requests


def note_field(label, required=True):
    return forms.CharField(label=label, required=required, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))


def date_field(label, required=True):
    return forms.DateField(label=label, required=required, widget=forms.DateInput(attrs={"type": "date"}))


def meeting_field(label):
    return forms.DateTimeField(
        label=label,
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local"}),
    )


class DraftForm(forms.Form):
    support = note_field("希望中心提供的支持", required=False)
    ppt = forms.FileField(label="入孵 PPT", required=False)
    team = forms.FileField(label="团队材料", required=False)


class PitchScheduleForm(forms.Form):
    meeting_at = meeting_field("Pitch 时间")


class PitchDecisionForm(forms.Form):
    decision = forms.ChoiceField(
        label="Pitch 会议决定",
        choices=PitchRound.Decision.choices,
        help_text="试用中由小亚录入 Pitch 会议的集体决定。",
    )
    rationale = note_field("会议依据或补件要求")


class RevisionForm(forms.Form):
    note = note_field("补件说明")
    material = forms.FileField(label="补交材料")
    extra = forms.FileField(label="补交材料（可选）", required=False)


class SignatureForm(forms.Form):
    roadmap = forms.FileField(label="三个月技术与商业路线图")
    budget = forms.FileField(label="资金使用计划")
    members = forms.FileField(label="团队成员信息")


class ContractForm(forms.Form):
    signed = forms.BooleanField(
        label="双方已完成线下签署",
        help_text="试用中由文慧核对线下签署事实并代登记。",
    )
    contract_date = date_field("合同日期")
    check_note = note_field("签署材料核对意见", required=False)


class ReviewForm(forms.Form):
    review_id = forms.IntegerField(widget=forms.HiddenInput, min_value=1)


class ReviewScheduleForm(ReviewForm):
    meeting_at = meeting_field("复核会议时间")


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
        help_text="试用中由文慧录入投资委员会的集体决定。",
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
    if not pitch or pitch.scheduled_at:
        raise ValidationError("没有待安排的 Pitch 轮次。")
    pitch.scheduled_at = data["meeting_at"]
    pitch.scheduled_by = user
    pitch.save(update_fields=["scheduled_at", "scheduled_by"])
    _change_stage(project, "pitch")
    log(project, user, f"小亚安排第 {pitch.number} 轮 Pitch，时间 {_time(pitch.scheduled_at)}。")


def _decide_pitch(project, user, data):
    pitch = project.pitch_rounds.last()
    if not pitch or not pitch.scheduled_at or pitch.decision:
        raise ValidationError("没有已安排且待记录决定的 Pitch 轮次。")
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
    log(project, user, f"小亚代录第 {pitch.number} 轮 Pitch 会议集体决定「{pitch.get_decision_display()}」。{pitch.rationale}")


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
    log(project, user, "已提交签署材料，试用中由文慧核对并代登记合同日。")


def _register_contract(project, user, data):
    signing = Signing.objects.filter(project=project).first()
    if not signing or signing.registered_at or project.contract_date:
        raise PermissionDenied
    signing.registered_by = user
    signing.registered_at = timezone.now()
    signing.check_note = data["check_note"]
    signing.save(update_fields=["registered_by", "registered_at", "check_note"])
    project.contract_date = data["contract_date"]
    project.stage = "pre"
    project.save(update_fields=["contract_date", "stage"])
    Funding.objects.create(project=project, kind=Funding.Kind.PRE, amount=10000)
    log(project, user, f"签署材料已核对归档，文慧代登记合同日 {project.contract_date}，项目进入预孵化。{signing.check_note}")


ANGEL_KINDS = (Review.Kind.ANGEL_SIX, Review.Kind.ANGEL_TWELVE)
ACTIVE_REVIEW_STAGES = ("pre", "incubation", "extended", "angel")


def _new_review(project, kind, due_on):
    last = project.reviews.last()
    return Review.objects.create(project=project, number=last.number + 1 if last else 1, kind=kind, due_on=due_on)


def _add_months(value, count):
    year, offset = divmod(value.year * 12 + value.month - 1 + count, 12)
    month = offset + 1
    return date(year, month, min(value.day, monthrange(year, month)[1]))


def _stage_reviews(project):
    reviews = project.reviews.filter(decision="")
    return reviews.filter(kind__in=ANGEL_KINDS) if project.stage == "angel" else reviews.exclude(kind__in=ANGEL_KINDS)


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


def _schedule_review(project, user, review, data):
    if timezone.template_localtime(data["meeting_at"]).date() < review.due_on:
        raise ValidationError("会议时间须为本次评审节点日期或以后。")
    if review.proposed_at == data["meeting_at"]:
        return
    review.proposed_at = data["meeting_at"]
    review.proposed_by = user
    review.student_confirmed_at = None
    review.director_confirmed_at = None
    review.director_confirmed_by = None
    review.save(update_fields=[
        "proposed_at", "proposed_by", "student_confirmed_at", "director_confirmed_at", "director_confirmed_by",
    ])
    log(project, user, f"提出{review.get_kind_display()}时间 {_time(review.proposed_at)}，待学生和项目导师分别确认。")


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
        Funding.objects.get_or_create(project=project, kind=Funding.Kind.INCUBATION, defaults={"amount": 15000})
        _change_stage(project, "incubation")
    elif decision == Review.Decision.EXTEND:
        _change_stage(project, "extended")
    elif decision == Review.Decision.GRADUATE:
        _change_stage(project, "graduating")
    log(project, user, f"项目导师记录{review.get_kind_display()}决定「{review.get_decision_display()}」。{review.rationale}")


def _committee(project, user, data):
    approved = data["decision"] == "approve"
    previous = project.committee_decisions.order_by("pk").last()
    if previous and not approved and not previous.approved and previous.rationale == data["rationale"]:
        return
    CommitteeDecision.objects.create(project=project, approved=approved, rationale=data["rationale"], recorded_by=user)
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
    log(project, user, f"已登记天使轮正式评审日期，六个月节点 {data['six_on']}，十二个月节点 {data['twelve_on']}。")


def _close(project, user, data):
    review = project.reviews.filter(decision=Review.Decision.GRADUATE).last()
    if not review or Closure.objects.filter(project=project).exists():
        raise PermissionDenied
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
        yield Action("life_save_draft", "保存申请草稿", DraftForm, _save_draft, {"support": saved.support if saved else ""})
        yield Action("life_submit", "正式提交入孵申请", forms.Form, _submit)
    if stage == "submitted" and actor == "xiaoya":
        yield Action("life_schedule_pitch", "安排 Pitch", PitchScheduleForm, _schedule_pitch)
    if stage == "pitch" and actor == "xiaoya":
        yield Action("life_pitch_decide", "小亚代录 Pitch 会议决定", PitchDecisionForm, _decide_pitch)
    if stage == "revision" and actor == "student":
        yield Action("life_submit_revision", "提交本轮补件", RevisionForm, _submit_revision)
    if stage == "passed":
        has_signing = Signing.objects.filter(project=project).exists()
        if actor == "student" and not has_signing:
            yield Action("life_submit_signing", "提交签署材料", SignatureForm, _submit_signing)
        if actor == "wenhui" and has_signing:
            yield Action("life_register_contract", "文慧核对归档并登记合同日", ContractForm, _register_contract)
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
    for review in _stage_reviews(project).filter(activated_on__isnull=False, due_on__lte=current_day(project)):
        initial = {"review_id": review.pk}
        label = review.get_kind_display()
        if review.organized_at:
            if actor == "mentor":
                form = ReviewDecisionForm
                if review.kind in ANGEL_KINDS:
                    form = AngelReviewDecisionForm
                elif project.stage == "incubation":
                    form = IncubationReviewDecisionForm
                yield Action("life_review_decide", f"记录{label}决定", form, _decide_review, initial, review)
            continue
        if actor == "mentor":
            title = "调整" if review.proposed_at else "提出"
            schedule_initial = {**initial, "meeting_at": review.proposed_at}
            yield Action("life_review_schedule", f"{title}{label}时间", ReviewScheduleForm, _schedule_review, schedule_initial, review)
        if not review.proposed_at:
            continue
        confirmation = {**initial, "proposal": review.proposed_at.isoformat()}
        time = _time(review.proposed_at)
        if actor == "student" and not review.student_confirmed_at:
            yield Action("life_review_confirm_student", f"学生确认{label}时间 · {time}", ReviewConfirmationForm, _confirm_review_student, confirmation, review)
        if actor == "mentor" and not review.director_confirmed_at:
            yield Action("life_review_confirm_mentor", f"项目导师确认{label}时间 · {time}", ReviewConfirmationForm, _confirm_review_mentor, confirmation, review)
        if actor == "wenhui" and review.student_confirmed_at and review.director_confirmed_at:
            yield Action("life_review_organize", f"确认组织{label} · {time}", ReviewConfirmationForm, _organize_review, confirmation, review)


def _actions(project, user):
    if not user.is_authenticated:
        return
    actor = role(user)
    if actor == "student" and project.student_id != user.pk:
        return
    if actor == "mentor" and not is_project_mentor(project, user):
        return
    if actor == "wenhui" and user.get_username() != getattr(settings, "PILOT_WENHUI_USERNAME", "wenhui"):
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
        if isinstance(form, ReviewConfirmationForm) and form.cleaned_data["proposal"] != option.initial["proposal"]:
            raise ValidationError("会议时间已调整，请查看并确认最新时间。")
        for field, definition in form.fields.items():
            if isinstance(definition, forms.FileField) and form.cleaned_data[field]:
                validate_file(form.cleaned_data[field])
        if option.review:
            option.handler(locked, user, option.review, form.cleaned_data)
        else:
            option.handler(locked, user, form.cleaned_data)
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
    if not user.is_authenticated:
        return []
    actor = role(user)
    if actor == "student" and user.pk != project.student_id:
        return []
    if actor == "mentor" and not is_project_mentor(project, user):
        return []
    rows = []
    application = Application.objects.filter(project=project).first()
    if application and (application.submitted_at or user.pk == project.student_id):
        rows.extend([
            ("申请支持诉求", application.support or "待填写"),
            ("入孵 PPT", _file(application.ppt)),
            ("团队材料", _file(application.team)),
        ])
    for pitch in project.pitch_rounds.prefetch_related("materials").select_related("recorded_by"):
        history = [f"会议时间 {_time(pitch.scheduled_at)}"]
        history.append("本轮材料 " + "、".join(_file(item) for item in pitch.materials.all()))
        if pitch.student_note:
            history.append(f"补件说明 {pitch.student_note}")
        if pitch.decision:
            history.append(f"会议决定「{pitch.get_decision_display()}」 · 录入人 {_person(pitch.recorded_by)} · {_time(pitch.recorded_at)}")
            history.append(pitch.rationale)
        rows.append((f"Pitch 第 {pitch.number} 轮", "｜".join(history)))
    signing = Signing.objects.filter(project=project).select_related("roadmap", "budget", "members", "registered_by").first()
    if signing:
        rows.extend([
            ("三个月技术与商业路线图", _file(signing.roadmap)),
            ("资金使用计划", _file(signing.budget)),
            ("团队成员信息", _file(signing.members)),
        ])
        if signing.registered_at:
            rows.append(("合同登记", f"{project.contract_date} · 核对人 {_person(signing.registered_by)} · {_time(signing.registered_at)}"))
            if signing.check_note:
                rows.append(("签署材料核对意见", signing.check_note))
    if project.contract_date:
        rows.append(("三个月复核节点", str(_add_months(project.contract_date, 3))))
    if project.stage == "angel" and not project.reviews.filter(kind__in=ANGEL_KINDS).exists():
        rows.append(("天使轮正式评审", "六个月、十二个月节点日期待登记"))
    for review in project.reviews.select_related("decided_by", "organized_by", "director_confirmed_by"):
        status = [f"节点日期 {review.due_on}"]
        applicable = project.stage in ACTIVE_REVIEW_STAGES and ((review.kind in ANGEL_KINDS) == (project.stage == "angel"))
        if not review.decision and not applicable:
            status.append("项目已转段，此节点停止办理")
        if review.proposed_at:
            status.append(f"会议时间 {_time(review.proposed_at)}")
            status.append(f"学生 {_time(review.student_confirmed_at)}" if review.student_confirmed_at else "学生待确认")
            status.append(f"项目导师 {_time(review.director_confirmed_at)}" if review.director_confirmed_at else "项目导师待确认")
        elif review.activated_on and applicable:
            status.append("待提出会议时间")
        elif applicable:
            status.append("待到期")
        if review.organized_at:
            status.append(f"组织人 {_person(review.organized_by)} · {_time(review.organized_at)}")
        if review.decision:
            status.append(f"决定「{review.get_decision_display()}」 · {_person(review.decided_by)} · {_time(review.decided_at)}")
            status.append(review.rationale)
        rows.append((f"{review.get_kind_display()} · 第 {review.number} 次", "｜".join(status)))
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
        rows.append(("投资委员会决定", f"{status} · 录入人 {_person(decision.recorded_by)} · {_time(decision.recorded_at)}｜{decision.rationale}"))
    if project.stage in ("graduating", "closed") and role(user) == "wenhui":
        pending = [f"{item.subject}（{item.get_status_display()}）" for item in open_requests(project)]
        rows.append(("结项核对时的未结需求", "、".join(pending) or "无未结需求"))
    closure = Closure.objects.filter(project=project).select_related("checked_by").first()
    if closure:
        rows.append(("项目结项确认", f"{_person(closure.checked_by)} · {_time(closure.checked_at)} {closure.check_note}".strip()))
    return rows
