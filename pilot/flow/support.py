import uuid
from datetime import date, timedelta

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import F, Prefetch, Q
from django.utils import timezone

from .core import (
    current_day,
    is_project_mentor,
    log,
    mentor_choices,
    role,
    same_space,
    save_file,
    visible_projects,
)
from .models import Project
from .support_models import (
    GuidanceAssignment,
    MonthlyReport,
    SupportRecord,
    SupportRequest,
)

ACTIVE_STAGES = {"pre", "incubation", "extended", "angel"}
HANDLING_STAGES = ACTIVE_STAGES | {"graduating"}
REQUEST_STATUS = SupportRequest.Status
RECORD_ACTION = SupportRecord.Action
REPORT_STATUS = MonthlyReport.Status
OUTCOMES = (("approve", "通过"), ("reject", "未通过"))


class DraftForm(forms.Form):
    draft_token = forms.UUIDField(widget=forms.HiddenInput)
    category = forms.ChoiceField(label="需求类型", choices=SupportRequest.Category.choices)
    subject = forms.CharField(label="需求标题", max_length=100)
    description = forms.CharField(label="需求原文", max_length=5000, widget=forms.Textarea(attrs={"rows": 3}))
    attachment = forms.FileField(label="需求材料", required=False)

    def __init__(self, *args, angel=False, **kwargs):
        super().__init__(*args, **kwargs)
        if angel:
            self.fields["requires_approval"] = forms.BooleanField(label="此需求需要正式审批", required=False)


class EditDraftForm(DraftForm):
    draft_token = None
    request_id = forms.IntegerField(widget=forms.HiddenInput)


class RequestForm(forms.Form):
    request_id = forms.IntegerField(widget=forms.HiddenInput)


class NoteForm(RequestForm):
    note = forms.CharField(label="办理意见", max_length=3000, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, note_label, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["note"].label = note_label


class SupplementForm(NoteForm):
    attachment = forms.FileField(label="补充附件", required=False)


class CurrentMaterialForm(NoteForm):
    material_version = forms.IntegerField(widget=forms.HiddenInput)


class AssignForm(CurrentMaterialForm):
    mentor = forms.ModelChoiceField(label="导师账号", queryset=get_user_model().objects.none())
    share_attachment = forms.BooleanField(label="将本次材料版本的附件共享给这位导师", required=False)

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mentor"].queryset = mentor_choices(project)
        self.fields["mentor"].label_from_instance = lambda u: (
            f"{u.get_full_name() or u.username}（{u.username}）"
        )


class DecisionForm(CurrentMaterialForm):
    outcome = forms.ChoiceField(label="审批结果", choices=OUTCOMES)


class FeedbackForm(NoteForm):
    assignment_id = forms.IntegerField(widget=forms.HiddenInput)


class MonthField(forms.Field):
    widget = forms.DateInput(attrs={"type": "month"}, format="%Y-%m")
    default_error_messages = {"invalid": "请输入有效月份，格式为 YYYY-MM。"}

    def to_python(self, value):
        if value in self.empty_values:
            return None
        try:
            month = date.fromisoformat(f"{value}-01")
        except ValueError as error:
            raise ValidationError(self.error_messages["invalid"], code="invalid") from error
        return month


class MonthForm(forms.Form):
    month = MonthField(label="报告月份")
    progress = forms.CharField(label="项目进展", max_length=5000, widget=forms.Textarea(attrs={"rows": 3}))
    next_steps = forms.CharField(label="下月计划", max_length=5000, widget=forms.Textarea(attrs={"rows": 3}))
    attachment = forms.FileField(label="月报附件", required=False)


class MonthReviewForm(forms.Form):
    report_id = forms.IntegerField(widget=forms.HiddenInput)
    outcome = forms.ChoiceField(label="审批结果", choices=OUTCOMES)
    note = forms.CharField(label="项目导师意见", max_length=3000, widget=forms.Textarea(attrs={"rows": 2}))


class ResubmitForm(MonthForm):
    month = None
    report_id = forms.IntegerField(widget=forms.HiddenInput)


REQUEST_FORMS = {
    "support_edit_draft": ("修改草稿", EditDraftForm, {}),
    "support_submit": ("提交中心办理", RequestForm, {}),
    "support_supplement": ("补交材料", SupplementForm, {"note_label": "补充说明"}),
    "support_return": ("要求补件", NoteForm, {"note_label": "需要补充的内容"}),
    "support_reply": ("回复办理进展", NoteForm, {"note_label": "进展回复"}),
    "support_assign": ("指派导师", AssignForm, {"note_label": "发给导师的指导事项"}),
    "support_withdraw": ("撤回指导指派", FeedbackForm, {"note_label": "撤回原因（学生可见）"}),
    "support_feedback": ("提交导师反馈", FeedbackForm, {"note_label": "导师意见与接下来的行动"}),
    "support_approve": ("正式审批", DecisionForm, {"note_label": "审批意见"}),
    "support_require_approval": ("转入正式审批", CurrentMaterialForm, {"note_label": "要求正式审批的原因"}),
    "support_implement": ("登记落实", NoteForm, {"note_label": "落实情况"}),
}


def open_requests(project):
    return project.support_requests.exclude(
        status__in=(REQUEST_STATUS.DRAFT, REQUEST_STATUS.IMPLEMENTED, REQUEST_STATUS.REJECTED)
    )


def mentor_projects(user):
    return visible_projects(user) if role(user) == "mentor" else Project.objects.none()


def mentor_attachment_ids(user, project=None):
    assignments = GuidanceAssignment.objects.none()
    if role(user) == "mentor":
        assignments = GuidanceAssignment.objects.filter(
            mentor=user,
            withdrawn_at=None,
            share_attachment=True,
            material__attachment__project_id=F("request__project_id"),
        )
        if project is not None:
            assignments = assignments.filter(request__project=project)
    return assignments.values_list("material__attachment_id", flat=True)


def visible_attachments(queryset, user):
    who = role(user)
    queryset = queryset.filter(project_id__in=visible_projects(user).values("pk"))
    if who == "mentor":
        own_project_reports = Q(project__mentor=user, monthly_report__project_id=F("project_id"))
        return queryset.filter(Q(pk__in=mentor_attachment_ids(user)) | own_project_reports)

    # Only submitted versions are visible to the center. An attachment from
    # an overwritten application draft is still private to its author.
    ordinary = Q(support_material__isnull=True, monthly_report__isnull=True)
    if who == "student":
        queryset = queryset.exclude(project__stage="closed")
        own = Q(support_material__request__project__student=user) | Q(monthly_report__project__student=user)
        return queryset.filter(ordinary | own)
    ordinary &= (
        Q(pitchround__isnull=False)
        | Q(project__signing__members_id=F("pk"))
        | Q(project__signing__budget_id=F("pk"))
        | Q(project__signing__roadmap_id=F("pk"))
        | Q(old_roadmaps__project_id=F("project_id"))
        | Q(old_budgets__project_id=F("project_id"))
        | Q(old_members__project_id=F("project_id"))
    )
    if who == "wenhui":
        submitted = Q(support_material__records__action__in=(RECORD_ACTION.SUBMIT, RECORD_ACTION.SUPPLEMENT))
        reports = Q(monthly_report__isnull=False)
        return queryset.filter(ordinary | submitted | reports).distinct()
    return queryset.filter(ordinary).distinct()


def _owns(project, user):
    return role(user) == "student" and project.student_id == user.pk


def _is_wenhui(user):
    return role(user) == "wenhui"


def _latest_material(request):
    if hasattr(request, "loaded_materials"):
        return request.loaded_materials[-1]
    return request.materials.latest("number")


def _latest_approval(request):
    if hasattr(request, "loaded_records"):
        current = _latest_material(request)
        return next(
            (
                r
                for r in request.loaded_records
                if r.material_id == current.pk and r.action == RECORD_ACTION.APPROVE
            ),
            None,
        )
    return request.records.filter(action=RECORD_ACTION.APPROVE, material=_latest_material(request)).first()


def _pending_guidance(request, user=None):
    if hasattr(request, "loaded_assignments"):
        return next(
            (
                a
                for a in request.loaded_assignments
                if (not user or a.mentor_id == user.pk) and not a.submitted_at and not a.withdrawn_at
            ),
            None,
        )
    pending = request.guidance.filter(submitted_at=None, withdrawn_at=None)
    return (pending.filter(mentor=user) if user else pending).first()


def _has_feedback(request):
    current = _latest_material(request)
    if hasattr(request, "loaded_assignments"):
        return any(a.material_id == current.pk and a.submitted_at for a in request.loaded_assignments)
    return request.guidance.filter(material=current, submitted_at__isnull=False).exists()


def _available(project, user, request):
    if project.stage not in HANDLING_STAGES:
        return ()
    if _owns(project, user):
        if request.status == REQUEST_STATUS.DRAFT and project.stage in ACTIVE_STAGES:
            return ("support_edit_draft", "support_submit")
        if request.status == REQUEST_STATUS.SUPPLEMENT:
            return ("support_supplement",)
        return ()

    who = role(user)
    if who == "mentor" and request.status == REQUEST_STATUS.MENTOR and _pending_guidance(request, user):
        return ("support_feedback",)
    if who == "wenhui" and request.status == REQUEST_STATUS.MENTOR and _pending_guidance(request):
        return ("support_withdraw",)
    if who != "wenhui" or request.status not in (REQUEST_STATUS.SUBMITTED, REQUEST_STATUS.HANDLING):
        return ()

    options = ["support_return", "support_reply"]
    needs_guidance = request.category == SupportRequest.Category.MENTOR
    if needs_guidance:
        options.append("support_assign")
    approved = not request.requires_approval or _latest_approval(request)
    has_feedback = not needs_guidance or _has_feedback(request)
    if approved and has_feedback:
        options.append("support_implement")
    if not approved and _is_wenhui(user):
        options.append("support_approve")
    if project.stage == "angel" and not request.requires_approval and _is_wenhui(user):
        options.append("support_require_approval")
    return options


def _draft_values(request):
    return {
        "category": request.category,
        "subject": request.subject,
        "description": request.description,
        "requires_approval": request.requires_approval,
    }


def _present(key, title, form, *, task_id=None, task_title=None):
    return {"key": key, "title": title, "form": form, "task_id": task_id, "task_title": task_title}


def next_month_form(project):
    """Default to the most recent missing month within the contract, skipping every submitted edition."""
    headers = getattr(project, "report_headers", None)
    submitted = (
        {report.month for report in headers}
        if headers is not None
        else set(project.monthly_reports.values_list("month", flat=True))
    )
    latest = current_day(project).replace(day=1)
    earliest = (project.contract_date or date.min).replace(day=1)
    candidate = latest
    while candidate in submitted:
        if candidate <= earliest:
            return None
        candidate = (candidate - timedelta(days=1)).replace(day=1)
    if candidate < earliest:
        return None
    form = MonthForm(initial={"month": candidate})
    attrs = form.fields["month"].widget.attrs
    attrs["max"] = latest.strftime("%Y-%m")
    if project.contract_date:
        attrs["min"] = earliest.strftime("%Y-%m")
    if candidate != latest:
        form.fields["month"].help_text = "本月已提交，可补交合同期内尚未提交的历史月报。"
    return _present("support_month_submit", "提交月报" if candidate == latest else "补交历史月报", form)


def requests_for_display(project, user):
    """Batch material and decision lookups for a single authorized detail view."""
    qs = project.support_requests.all()
    who = role(user)
    if not same_space(project, user) or (who == "student" and not _owns(project, user)):
        return []
    if not _owns(project, user):
        qs = qs.exclude(status=REQUEST_STATUS.DRAFT)
    if who == "mentor" and not is_project_mentor(project, user):
        qs = qs.filter(guidance__mentor=user, guidance__submitted_at=None, guidance__withdrawn_at=None)
    elif who not in ("student", "wenhui", "mentor"):
        return []
    if who == "mentor":
        return list(
            qs.prefetch_related(
                Prefetch(
                    "guidance",
                    queryset=GuidanceAssignment.objects.filter(mentor=user, withdrawn_at=None),
                    to_attr="loaded_assignments",
                )
            )
        )
    return list(
        qs.prefetch_related(
            Prefetch("materials", to_attr="loaded_materials"),
            Prefetch(
                "records",
                queryset=SupportRecord.objects.select_related("material", "actor"),
                to_attr="loaded_records",
            ),
            Prefetch(
                "guidance",
                queryset=GuidanceAssignment.objects.select_related("mentor"),
                to_attr="loaded_assignments",
            ),
        )
    )


def actions(project, user, *, loaded_requests=None):
    if not same_space(project, user):
        return []
    who = role(user)
    owner = _owns(project, user)
    result = []
    if owner and project.stage in ACTIVE_STAGES:
        result.append(
            _present(
                "support_save_draft",
                "新建支持需求草稿",
                DraftForm(initial={"draft_token": uuid.uuid4()}, angel=project.stage == "angel"),
            )
        )
        monthly = next_month_form(project)
        if monthly:
            result.append(monthly)
    if loaded_requests is not None:
        requests = loaded_requests
    elif owner or who == "wenhui":
        requests = project.support_requests.all()
    elif who == "mentor":
        requests = project.support_requests.filter(
            guidance__mentor=user, guidance__submitted_at=None, guidance__withdrawn_at=None
        )
    else:
        requests = project.support_requests.none()
    for request in requests:
        for key in _available(project, user, request):
            title, form, kwargs = REQUEST_FORMS[key]
            initial = {"request_id": request.pk}
            if key == "support_assign":
                kwargs = {**kwargs, "project": project}
            if key == "support_edit_draft":
                initial.update(_draft_values(request))
                kwargs = {"angel": project.stage == "angel"}
            subject = request.subject
            if key == "support_withdraw":
                initial["assignment_id"] = _pending_guidance(request).pk
            if who == "mentor":
                assignment = _pending_guidance(request, user)
                if assignment is None:
                    continue
                initial["assignment_id"] = assignment.pk
                subject = f"指导事项 #{assignment.pk}"
            task_title = f"办理支持需求 · {subject}" if who == "wenhui" else f"{title} · {subject}"
            if issubclass(form, CurrentMaterialForm):
                initial["material_version"] = _latest_material(request).number
                subject += f" · 材料第 {initial['material_version']} 版"
            result.append(
                _present(
                    key,
                    f"{title} · {subject}",
                    form(initial=initial, **kwargs),
                    task_id=f"request:{request.pk}",
                    task_title=task_title,
                )
            )
    if owner and project.stage in ("angel", "graduating"):
        for report in latest_reports(project):
            if report.status == REPORT_STATUS.REJECTED:
                title = f"修改并重交月报 · {report.month:%Y-%m}"
                result.append(
                    _present(
                        "support_month_resubmit",
                        title,
                        ResubmitForm(
                            initial={
                                "report_id": report.pk,
                                "progress": report.progress,
                                "next_steps": report.next_steps,
                            }
                        ),
                        task_id=f"report:{report.pk}",
                        task_title=title,
                    )
                )
    if is_project_mentor(project, user) and project.stage in ("angel", "graduating"):
        for report in project.monthly_reports.filter(status=REPORT_STATUS.PENDING):
            title = f"审批天使月报 · {report.month:%Y-%m}"
            result.append(
                _present(
                    "support_month_review",
                    title,
                    MonthReviewForm(initial={"report_id": report.pk}),
                    task_id=f"report:{report.pk}",
                    task_title=title,
                )
            )
    return result


def _validate(form):
    if form.is_valid():
        return form.cleaned_data
    raise ValidationError(form.errors.as_text())


def _object_id(form, post, field):
    return _validate(form(post))[field]


def _add_material(request, user, uploaded, note):
    number = request.materials.count() + 1
    attachment = None
    if uploaded:
        attachment = save_file(request.project, user, uploaded, f"需求 #{request.pk} · 材料第 {number} 版")
    return request.materials.create(number=number, attachment=attachment, note=note)


def _record(request, user, action, note="", material=None):
    request.records.create(
        actor=user, action=action, note=note, material=material or _latest_material(request)
    )
    summary = f"支持需求 · {request.subject} · {RECORD_ACTION(action).label.replace(' ', '')}"
    if action in (
        RECORD_ACTION.REPLY,
        RECORD_ACTION.IMPLEMENT,
        RECORD_ACTION.RETURN,
        RECORD_ACTION.FEEDBACK,
        RECORD_ACTION.APPROVE,
        RECORD_ACTION.REJECT,
    ):
        summary += " · " + note[:100] + ("…" if len(note) > 100 else "")
    log(request.project, user, summary)


def _save_draft(project, user, post, files, request=None):
    options = {"angel": project.stage == "angel"}
    form = EditDraftForm(post, files, **options) if request else DraftForm(post, files, **options)
    data = _validate(form)
    fields = {
        "category": data["category"],
        "subject": data["subject"],
        "description": data["description"],
        "requires_approval": data.get("requires_approval", False),
    }
    if request is None:
        if project.support_requests.filter(draft_token=data["draft_token"]).exists():
            return
        request = project.support_requests.create(draft_token=data["draft_token"], **fields)
        _add_material(request, user, data["attachment"], "")
        return
    for field, value in fields.items():
        setattr(request, field, value)
    request.save(update_fields=fields)
    if data["attachment"]:
        _add_material(request, user, data["attachment"], "")


def _perform_request(project, user, request, key, post, files):
    if key == "support_edit_draft":
        _save_draft(project, user, post, files, request=request)
        return
    if key == "support_submit":
        request.status = REQUEST_STATUS.SUBMITTED
        request.submitted_at = timezone.now()
        request.save(update_fields=("status", "submitted_at"))
        _record(request, user, RECORD_ACTION.SUBMIT)
        return

    _, form, kwargs = REQUEST_FORMS[key]
    if key == "support_assign":
        kwargs = {**kwargs, "project": project}
    data = _validate(form(post, files, **kwargs))
    note = data["note"]
    material = _latest_material(request)
    if "material_version" in data and data["material_version"] != material.number:
        raise ValidationError("材料已更新，请先查看最新版本。")

    if key == "support_supplement":
        material = _add_material(request, user, data["attachment"], note)
        request.status = REQUEST_STATUS.SUBMITTED
        _record(request, user, RECORD_ACTION.SUPPLEMENT, note, material)
    elif key == "support_return":
        request.status = REQUEST_STATUS.SUPPLEMENT
        _record(request, user, RECORD_ACTION.RETURN, note)
    elif key == "support_reply":
        request.status = REQUEST_STATUS.HANDLING
        _record(request, user, RECORD_ACTION.REPLY, note)
    elif key == "support_assign":
        if role(data["mentor"]) != "mentor":
            raise PermissionDenied
        if data["share_attachment"] and not material.attachment_id:
            raise ValidationError("当前材料版本没有可共享的附件。")
        request.guidance.create(
            mentor=data["mentor"], material=material, share_attachment=data["share_attachment"], brief=note
        )
        request.status = REQUEST_STATUS.MENTOR
        _record(request, user, RECORD_ACTION.ASSIGN, f"已指派 {data['mentor'].get_username()}", material)
    elif key == "support_withdraw":
        assignment = _pending_guidance(request)
        if not assignment or assignment.pk != data["assignment_id"]:
            raise ValidationError("指派已经变化。请核对当前指导事项。")
        assignment.withdrawn_at = timezone.now()
        assignment.withdrawn_by = user
        assignment.save(update_fields=("withdrawn_at", "withdrawn_by"))
        request.status = REQUEST_STATUS.HANDLING
        _record(request, user, RECORD_ACTION.WITHDRAW, note, assignment.material)
    elif key == "support_feedback":
        assignment = _pending_guidance(request, user)
        if assignment.pk != data["assignment_id"]:
            raise ValidationError("指导事项已更新，请重新打开当前事项。")
        assignment.feedback = note
        assignment.submitted_at = timezone.now()
        assignment.save(update_fields=("feedback", "submitted_at"))
        request.status = REQUEST_STATUS.HANDLING
        _record(request, user, RECORD_ACTION.FEEDBACK, note, assignment.material)
    elif key == "support_require_approval":
        request.requires_approval = True
        request.save(update_fields=["requires_approval"])
        _record(request, user, RECORD_ACTION.REQUIRE, note, material)
    elif key == "support_approve":
        approved = data["outcome"] == "approve"
        request.status = REQUEST_STATUS.HANDLING if approved else REQUEST_STATUS.REJECTED
        action = RECORD_ACTION.APPROVE if approved else RECORD_ACTION.REJECT
        _record(request, user, action, note, material)
    elif key == "support_implement":
        request.status = REQUEST_STATUS.IMPLEMENTED
        _record(request, user, RECORD_ACTION.IMPLEMENT, note)
    request.save(update_fields=("status",))


def latest_reports(project):
    # Version history stays immutable, including the previous mentor's decision and file.
    return project.monthly_reports.order_by("-month", "-version").distinct("month")


def _submit_month(project, user, post, files):
    data = _validate(MonthForm(post, files))
    if data["month"] > current_day(project).replace(day=1):
        raise ValidationError("不能提前提交未来月份的月报。")
    if project.contract_date and data["month"] < project.contract_date.replace(day=1):
        raise ValidationError("报告月份不能早于合同所在月份。")
    if project.monthly_reports.filter(month=data["month"]).exists():
        raise ValidationError("该月已经提交。若审批未通过，请在对应月份的「修改并重交月报」中办理。")
    attachment = None
    if data["attachment"]:
        attachment = save_file(project, user, data["attachment"], f"{data['month']:%Y-%m} 月报附件")
    status = REPORT_STATUS.PENDING if project.stage == "angel" else REPORT_STATUS.SUBMITTED
    project.monthly_reports.create(
        month=data["month"],
        progress=data["progress"],
        next_steps=data["next_steps"],
        status=status,
        attachment=attachment,
    )
    log(project, user, f"提交月报 · {data['month']:%Y-%m}")


def _resubmit_month(project, user, post, files):
    if not _owns(project, user) or project.stage not in ("angel", "graduating"):
        raise PermissionDenied
    data = _validate(ResubmitForm(post, files))
    previous = project.monthly_reports.filter(pk=data["report_id"], status=REPORT_STATUS.REJECTED).first()
    if (
        not previous
        or project.monthly_reports.filter(month=previous.month, version__gt=previous.version).exists()
    ):
        raise PermissionDenied
    number = previous.version + 1
    attachment = None
    if data["attachment"]:
        attachment = save_file(
            project, user, data["attachment"], f"{previous.month:%Y-%m} 月报附件 · 第 {number} 版"
        )
    project.monthly_reports.create(
        month=previous.month,
        version=number,
        progress=data["progress"],
        next_steps=data["next_steps"],
        status=REPORT_STATUS.PENDING,
        attachment=attachment,
    )
    log(project, user, f"重交月报 · {previous.month:%Y-%m} · 第 {number} 版")


def _review_month(project, user, post):
    if not is_project_mentor(project, user) or project.stage not in ("angel", "graduating"):
        raise PermissionDenied
    data = _validate(MonthReviewForm(post))
    report = project.monthly_reports.filter(pk=data["report_id"], status=REPORT_STATUS.PENDING).first()
    if report is None:
        raise PermissionDenied
    report.status = REPORT_STATUS.APPROVED if data["outcome"] == "approve" else REPORT_STATUS.REJECTED
    report.review_note = data["note"]
    report.reviewer = user
    report.reviewed_at = timezone.now()
    report.save(update_fields=("status", "review_note", "reviewer", "reviewed_at"))
    log(project, user, f"审批天使月报 · {report.month:%Y-%m} · {report.get_status_display()}")


@transaction.atomic
def perform(project, user, key, post, files):
    project = Project.objects.select_for_update().get(pk=project.pk)
    if not same_space(project, user):
        raise PermissionDenied
    if key == "support_save_draft":
        if not _owns(project, user) or project.stage not in ACTIVE_STAGES:
            raise PermissionDenied
        _save_draft(project, user, post, files)
    elif key == "support_month_submit":
        if not _owns(project, user) or project.stage not in ACTIVE_STAGES:
            raise PermissionDenied
        _submit_month(project, user, post, files)
    elif key == "support_month_review":
        _review_month(project, user, post)
    elif key == "support_month_resubmit":
        _resubmit_month(project, user, post, files)
    elif key in REQUEST_FORMS:
        request_id = _object_id(RequestForm, post, "request_id")
        request = project.support_requests.filter(pk=request_id).first()
        if request is None:
            raise PermissionDenied
        if (
            key == "support_submit"
            and request.submitted_at
            and _owns(project, user)
            and project.stage in ACTIVE_STAGES
        ):
            return
        if key not in _available(project, user, request):
            raise PermissionDenied
        _perform_request(project, user, request, key, post, files)
    else:
        raise PermissionDenied


def _time(value):
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M")


def _guidance_details(project, user):
    sections = []
    assignments = GuidanceAssignment.objects.filter(request__project=project, mentor=user, withdrawn_at=None)
    for assignment in assignments:
        state = (
            "反馈已提交"
            if assignment.submitted_at
            else "项目已结项"
            if project.stage == "closed"
            else "待提交反馈"
        )
        rows = []
        sections.append(
            {
                "anchor": f"guidance-log-{assignment.pk}",
                "title": f"指导事项 #{assignment.pk}",
                "state": state,
                "rows": rows,
                "updated": assignment.submitted_at or assignment.created_at,
            }
        )
        rows.append((f"指导事项 #{assignment.pk} · {state}", assignment.brief))
        if assignment.feedback:
            rows.append(("我的反馈", assignment.feedback))
    return sections


def details(project, user, *, loaded_requests=None):
    return [
        row for section in chapters(project, user, loaded_requests=loaded_requests) for row in section["rows"]
    ]


def chapters(project, user, *, loaded_requests=None):
    if not same_space(project, user):
        return []
    who = role(user)
    owner = _owns(project, user)
    project_mentor = is_project_mentor(project, user)
    sections = _guidance_details(project, user) if who == "mentor" else []
    if who == "mentor" and not project_mentor:
        if sections:
            sections[-1]["expanded"] = True
        return sections
    if not (owner or project_mentor or who == "wenhui"):
        return []

    requests = loaded_requests if loaded_requests is not None else requests_for_display(project, user)
    for request in requests:
        state = request.get_status_display()
        if (
            not project_mentor
            and request.requires_approval
            and request.submitted_at
            and request.status
            not in (
                REQUEST_STATUS.IMPLEMENTED,
                REQUEST_STATUS.REJECTED,
            )
        ):
            approval = _latest_approval(request)
            state += " · 正式审批已通过" if approval else " · 需正式审批"
        title = f"需求 #{request.pk} · {request.get_category_display()} · {request.subject}"
        rows = []
        records = getattr(request, "loaded_records", ())
        sections.append(
            {
                "anchor": f"request-log-{request.pk}",
                "title": request.subject,
                "state": state,
                "rows": rows,
                "updated": records[-1].created_at if records else request.submitted_at or request.created_at,
            }
        )
        if project_mentor:
            rows.append((title, state))
            continue
        rows.append((f"{title} · {state}", request.description))
        for record in request.loaded_records:
            label = f"{record.get_action_display()} · 材料第 {record.material.number} 版"
            description = f"{_time(record.created_at)} · {record.actor.get_username()}"
            if record.note:
                description += f"\n{record.note}"
            rows.append((label, description))
        if who == "wenhui":
            for assignment in request.loaded_assignments:
                status = "（已撤回）" if assignment.withdrawn_at else ""
                rows.append(
                    (f"发给导师 {assignment.mentor.get_username()} 的指导事项{status}", assignment.brief)
                )

    for report in project.monthly_reports.select_related("reviewer"):
        rows = []
        sections.append(
            {
                "anchor": f"report-log-{report.pk}",
                "title": f"{report.month:%Y-%m} 月报 · 第 {report.version} 版",
                "state": report.get_status_display(),
                "rows": rows,
                "updated": report.reviewed_at or report.created_at,
            }
        )
        rows.append(
            (
                f"{report.month:%Y-%m} 月报 · 第 {report.version} 版 · {report.get_status_display()}",
                f"项目进展\n{report.progress}\n下月计划\n{report.next_steps}",
            )
        )
        if report.reviewer:
            rows.append(
                (
                    f"{report.month:%Y-%m} 月报审批意见 · 第 {report.version} 版",
                    f"{_time(report.reviewed_at)} · {report.reviewer.get_username()}\n{report.review_note}",
                )
            )
    if sections:
        sections.sort(key=lambda section: section["updated"], reverse=True)
        sections[0]["expanded"] = True
    return sections
