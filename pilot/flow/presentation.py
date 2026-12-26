"""Group related actions by the item being handled, not by the number of buttons."""

from collections import OrderedDict

from django import forms
from django.core.exceptions import PermissionDenied

from . import life, support
from .core import ALLOWED_EXTENSIONS, is_project_mentor, mentor_choices, role
from .dashboard import may_assign, may_transfer

BUTTONS = {
    "life_save_draft": "保存草稿",
    "life_submit": "确认提交申请",
    "life_submit_revision": "提交补件",
    "life_submit_signing": "提交签署材料",
    "life_register_contract": "确认归档并登记",
    "life_return_signing": "退回给学生",
    "life_correct_signing": "重交签署材料",
    "life_schedule_pitch": "保存会议时间",
    "life_pitch_decide": "记录会议决定",
    "life_reschedule_pitch": "保存新安排",
    "life_review_schedule": "保存会议时间",
    "life_review_confirm_mentor": "确认时间",
    "life_review_confirm_student": "确认时间",
    "life_review_organize": "确认组织会议",
    "life_review_decide": "记录评审决定",
    "life_committee_decide": "记录委员会决定",
    "life_close": "核对并结项",
    "assign_project_mentor": "确认指定导师",
    "transfer_project_mentor": "确认更换导师",
    "support_save_draft": "保存需求草稿",
    "support_month_resubmit": "重交月报",
    "support_month_submit": "提交月报",
    "support_month_review": "保存月报审批意见",
    **{key: value[0] for key, value in support.REQUEST_FORMS.items()},
}
CONFIRM = {
    "life_close": "确认结项后，学生只能查看结项回执，不能继续办理事项。确定结项吗？",
    "life_pitch_decide": "请核对会议决定与依据。记录后项目将进入下一阶段，确定继续吗？",
    "life_committee_decide": "请核对委员会决定。准入后将登记天使轮资金与占股，确定继续吗？",
    "life_review_decide": "请确认评审决定和依据，提交后不能直接修改。",
    "life_register_contract": "确认双方已完成线下签署，且合同日期与原件一致吗？",
    "life_return_signing": "确认退回签署材料吗？学生更正后，才能继续核对和登记合同。",
    "life_submit_signing": "请核对三份签署材料。提交后需要文慧老师退回才能更正，确定提交吗？",
    "life_correct_signing": "将重交本次更正的材料，其他文件沿用原版本。确定提交吗？",
    "support_implement": "确定资源已实际落实吗？这会结束此项需求。",
    "support_approve": "确定记录本次正式审批结果吗？",
    "support_require_approval": "此项需求将需要文慧老师正式批准后才能登记落实，确定继续吗？",
    "support_withdraw": "确认撤回指派吗？这位导师将无法再通过本次指派打开共享文件，已经下载的副本无法收回。",
    "transfer_project_mentor": "确定更换项目导师吗？待评审会议要重新排期和确认，已有评审决定和独立指派的指导事项将保留。",
    "support_month_review": "确定提交本次月报审批意见吗？",
    "assign_project_mentor": "指定后，这位导师将负责项目评审和月报审批。确定吗？",
    "support_submit": "确认将这条需求和当前版本的材料提交给中心吗？",
    "life_submit": "确认将当前已保存的申请和附件提交给中心吗？",
}


class MentorForm(forms.Form):
    mentor = forms.ModelChoiceField(label="本项目导师", queryset=None)

    def __init__(self, project, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["mentor"]
        field.queryset = mentor_choices(project)
        field.label_from_instance = lambda u: f"{u.get_full_name() or u.username}（{u.username}）"
        field.empty_label = "请选择导师"
        field.help_text = "只能指定已激活的导师。导师将负责阶段评审、毕业决定和天使轮月报审批。"

    def clean_mentor(self):
        user = self.cleaned_data["mentor"]
        if role(user) != "mentor":
            raise PermissionDenied
        return user


class TransferForm(MentorForm):
    previous = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    reason = forms.CharField(
        label="更换原因（学生可见）", max_length=300, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, project, *args, **kwargs):
        super().__init__(project, *args, **kwargs)
        self.initial["previous"] = project.mentor_id
        field = self.fields["mentor"]
        field.label = "接任项目导师"
        field.queryset = field.queryset.exclude(pk=project.mentor_id)
        field.help_text = "未完成的复核会议需重新安排。已记录的决定、月报意见和单独的指导指派保持不变。"


def is_receipt(project, user):
    return role(user) == "student" and project.stage == "closed"


def tasks(project, user, *, loaded_requests=None):
    if is_receipt(project, user):
        return []
    full = role(user) != "mentor" or is_project_mentor(project, user)
    options = life.actions(project, user) if full else []
    options.extend(support.actions(project, user, loaded_requests=loaded_requests))
    if may_assign(project, user):
        options.append(
            {"key": "assign_project_mentor", "title": "指定本项目导师", "form": MentorForm(project)}
        )
    if may_transfer(project, user):
        options.append(
            {"key": "transfer_project_mentor", "title": "更换项目导师", "form": TransferForm(project)}
        )
    return options


def anchor_for(item):
    initial = item["form"].initial
    if item["key"] == "life_return_signing":
        return "life_register_contract"
    for entity in ("request", "report", "review"):
        if initial.get(f"{entity}_id"):
            return f"{entity}-{initial[entity + '_id']}"
    if item["key"] in ("life_save_draft", "life_submit"):
        return "application"
    return item["key"]


def matches(item, post):
    if item["key"] != post.get("action"):
        return False
    return all(
        not item["form"].initial.get(field) or str(item["form"].initial[field]) == post.get(field)
        for field in ("request_id", "review_id", "report_id", "correction_id", "assignment_id", "previous")
    )


def group_tasks(project, user, items, summary, files, *, loaded_requests=None, failed=None, error=None):
    groups = OrderedDict()
    priority = {task.anchor: idx for idx, task in enumerate(summary["tasks"])}
    draft = getattr(project, "application", None) if project.stage == "draft" else None
    ready = draft and draft.support and draft.ppt_id and draft.team_id
    error_seen = False
    mentor_lists = {}
    for idx, item in enumerate(items):
        key, form = item["key"], item["form"]
        if key == "life_submit" and not ready:
            continue
        anchor = anchor_for(item)
        item["button"] = BUTTONS.get(key, item["title"])
        item["confirm"] = CONFIRM.get(key, "")
        item["uid"] = f"action-{idx}"
        form.auto_id = f"{key}_{idx}_%s"
        for field in form.fields.values():
            if isinstance(field, forms.ModelChoiceField) and "mentor" in form.fields:
                scope = isinstance(form, TransferForm)
                if scope not in mentor_lists:
                    mentor_lists[scope] = [(u.pk, field.label_from_instance(u)) for u in field.queryset]
                mentor_options = mentor_lists[scope]
                field.choices = [("", "请选择导师"), *mentor_options]
                item["no_mentors"] = not mentor_options
            if isinstance(field, forms.FileField):
                field.widget.attrs["accept"] = ",".join(ALLOWED_EXTENSIONS)
            if isinstance(field, forms.ChoiceField) and not isinstance(field, forms.ModelChoiceField):
                if field.label in (
                    "审批结果",
                    "阶段决定",
                    "正式评审决定",
                    "Pitch 会议决定",
                    "投资委员会决定",
                ):
                    field.choices = [("", "请选择决定"), *field.choices]
        if failed is not None and matches(item, failed.POST):
            if failed.POST.get("assistant_token"):
                item["assistant_token"] = failed.POST["assistant_token"][:2048]
            # Bind the current form definition, preserving text but refreshing server-issued IDs.
            values = failed.POST.copy()
            for hidden in form.hidden_fields():
                if hidden.name in form.initial:
                    values[hidden.name] = str(form.initial[hidden.name])
            form.data = values
            form.files = failed.FILES
            form.is_bound = True
            form.full_clean()
            if not form.errors:
                form.add_error(None, error)
            if form.is_multipart() and failed.FILES:
                form.add_error(None, "出于浏览器隐私保护，请重新选择要上传的文件。")
            item["failed"] = error_seen = True
        if key.startswith("support_") and form.initial.get("request_id"):
            item["short_title"] = item["title"].split(" · ", 1)[0]
        else:
            item["short_title"] = item["title"]
        group = groups.setdefault(
            anchor, {"anchor": anchor, "items": [], "priority": priority.get(anchor, 99)}
        )
        if anchor == "application":
            group["title"] = "核对已保存的申请" if ready else "填写入孵申请"
            if ready:
                group["preview"] = draft
                if key == "life_save_draft":
                    item["short_title"] = "修改申请草稿"
        elif anchor.startswith("request-"):
            title = item.get("task_title") or item["title"]
            group["title"] = title.split(" · ", 1)[-1]
            group["kind"] = "支持需求"
        elif anchor.startswith("review-"):
            group["title"] = "阶段评审"
        if item.get("failed"):
            group["failed"] = True
        group["items"].append(item)
    ordered = sorted(groups.values(), key=lambda g: (not g.get("failed", False), g["priority"]))
    attach_context(project, user, groups, files, loaded_requests)
    for pos, group in enumerate(ordered):
        if group.get("preview"):
            group["items"].sort(key=lambda i: i["key"] != "life_submit")
        if group["anchor"].startswith("review-"):
            group["items"].sort(key=lambda i: i["key"] == "life_review_schedule")
        if group["anchor"].startswith("request-"):
            group["items"].sort(
                key=lambda i: {
                    "support_submit": 0,
                    "support_reply": 0,
                    "support_approve": 1,
                    "support_assign": 2,
                    "support_return": 3,
                    "support_implement": 4,
                }.get(i["key"], 1)
            )
        for j, item in enumerate(group["items"]):
            item["expanded"] = item.get("failed") or (
                not failed
                and pos == 0
                and j == 0
                and not item["key"].startswith("support_return")
                and (
                    group["priority"] != 99
                    or (
                        len(ordered) == 1
                        and item["key"] not in ("transfer_project_mentor", "support_withdraw")
                    )
                )
            )
    return ordered, error_seen


def attach_context(project, user, groups, files, loaded_requests=None):
    """The relevant note and shared version must be visible next to the decision."""
    if "life_submit_revision" in groups:
        groups["life_submit_revision"]["context"] = project.pitch_rounds.last().rationale
    if "life_correct_signing" in groups:
        record = project.signing_corrections.get(corrected_at=None)
        groups["life_correct_signing"]["context"] = record.reason
    for key in ["life_correct_signing", "life_register_contract"]:
        if key in groups:
            signing = project.signing
            groups[key]["signing_files"] = [
                ("路线图", signing.roadmap),
                ("资金计划", signing.budget),
                ("团队成员", signing.members),
            ]
    if "life_pitch_decide" in groups:
        pitch = project.pitch_rounds.last()
        if pitch:
            groups["life_pitch_decide"]["meeting"] = pitch.scheduled_at
            groups["life_pitch_decide"]["location"] = pitch.location
            groups["life_pitch_decide"]["context"] = pitch.student_note or getattr(
                getattr(project, "application", None), "support", ""
            )
    if "life_schedule_pitch" in groups:
        pitch = project.pitch_rounds.last()
        if pitch:
            groups["life_schedule_pitch"]["context"] = pitch.student_note or getattr(
                getattr(project, "application", None), "support", ""
            )
    if "life_close" in groups:
        last = project.reviews.filter(decision="graduate").last()
        groups["life_close"]["context"] = last.rationale
        groups["life_close"]["unresolved"] = support.open_requests(project).count() + len(
            life.unchecked_reports(project)
        )
    for review in project.review_headers:
        key = f"review-{review.pk}"
        if key in groups:
            groups[key]["title"] = review.get_kind_display()
            groups[key]["meeting"] = review.proposed_at
            groups[key]["location"] = review.location
    if "support_month_submit" in groups:
        groups["support_month_submit"]["submitted_months"] = [
            month for month in dict.fromkeys(r.month for r in getattr(project, "report_headers", ()))
        ][:6]
    file_map = {f.pk: f for f in files}

    def ids(kind):
        return [int(anchor.split("-")[1]) for anchor in groups if anchor.startswith(kind + "-")]

    for report in project.monthly_reports.filter(pk__in=ids("report")):
        group = groups[f"report-{report.pk}"]
        group["report"] = report
        group["file"] = file_map.get(report.attachment_id)
    request_ids = set(ids("request"))
    if role(user) == "mentor":
        for assignment in support.GuidanceAssignment.objects.filter(
            mentor=user,
            request__project=project,
            request_id__in=request_ids,
            submitted_at=None,
            withdrawn_at=None,
        ).select_related("material"):
            group = groups[f"request-{assignment.request_id}"]
            group["context"] = assignment.brief
            if assignment.share_attachment:
                group["file"] = file_map.get(assignment.material.attachment_id)
        return
    if loaded_requests is None:
        loaded_requests = support.requests_for_display(project, user)
    for req in loaded_requests:
        if req.pk not in request_ids:
            continue
        group = groups[f"request-{req.pk}"]
        current = req.loaded_materials
        records = req.loaded_records
        group["context"] = req.description
        group["request"] = req
        if req.status == support.REQUEST_STATUS.MENTOR and role(user) == "wenhui":
            assigned = next(
                (a for a in req.loaded_assignments if not a.submitted_at and not a.withdrawn_at), None
            )
            if assigned:
                group["assigned"] = assigned
        if current:
            group["file"] = file_map.get(current[-1].attachment_id)
            group["edition"] = current[-1].number
        if records and records[-1].note:
            group["note"] = records[-1].note
            group["note_label"] = records[-1].get_action_display()


def progress(project, chapters=()):
    """Only show real milestones. The optional angel branch is not a requirement for graduation."""
    stage = project.stage
    available = {c["anchor"] for c in chapters}

    def anchor(topic):
        value = f"archive-{topic}"
        return value if value in available else ""

    if stage == "archived":
        return [
            ("申请", "done", anchor("application")),
            ("Pitch", "done", anchor("pitch")),
            ("归档", "current", anchor("pitch")),
        ]
    steps = [
        ("入孵申请", ("draft", "submitted")),
        ("Pitch 评审", ("pitch", "revision")),
        ("签署", ("passed",)),
        ("预孵化", ("pre",)),
    ]
    if stage in ("incubation", "extended", "angel") or (
        stage in ("graduating", "closed") and project.funding_records.filter(kind="incubation").exists()
    ):
        steps.append(("延期跟进" if stage == "extended" else "孵化", ("incubation", "extended")))
    if stage == "angel" or (
        stage in ("graduating", "closed") and project.funding_records.filter(kind="angel").exists()
    ):
        steps.append(("天使轮", ("angel",)))
    final = "已结项" if stage == "closed" else "毕业核对" if stage == "graduating" else "阶段复核"
    steps.append((final, ("graduating", "closed")))
    active = next((idx for idx, (_, values) in enumerate(steps) if stage in values), 0)
    if stage in life.ACTIVE_REVIEW_STAGES and any(
        r.activated_on and not r.decision and (r.kind in life.ANGEL_KINDS) == (stage == "angel")
        for r in getattr(project, "review_headers", ())
    ):
        active = len(steps) - 1
    result = []
    for index, (name, _) in enumerate(steps):
        topic = ("application", "pitch", "signing", "review")[index] if index < 4 else "funds"
        state = "current" if index == active else "done" if index < active else "later"
        target = anchor(topic) if state == "done" else ""
        if state == "current":
            target = anchor("closure") if stage == "closed" else "work"
        result.append((name, state, target))
    return result


def file_groups(files):
    groups = OrderedDict()
    for attachment in files:
        label = attachment.label
        title = (
            "需求材料"
            if label.startswith("需求 #")
            else "月报附件"
            if "月报附件" in label
            else "签署材料"
            if label.startswith(("三个月技术与商业路线图", "资金使用计划", "签署成员信息"))
            else "申请与复评"
        )
        groups.setdefault(title, []).append(attachment)
    return groups.items()
