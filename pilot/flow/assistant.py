"""Scoped teacher assistants. Model output never executes a domain action."""

import hashlib
import json
from datetime import timedelta
from time import monotonic

from django.conf import settings
from django.contrib.auth.models import User
from django.core import signing
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from . import agent_inference, chat_provider, support
from .agent_models import AssistantEvent, MentorQuestion
from .core import current_day, is_project_mentor, role, visible_projects

SALT = "puchuang.teacher.assistant.v1"
ROLES = {"support": "wenhui", "pitch": "xiaoya", "month": "mentor"}
EDITABLE = {
    "support_return": "request_id",
    "support_reply": "request_id",
    "support_month_review": "report_id",
}
STALE = "事项或权限已更新，旧草稿不可再用。请刷新页面，核对最新资料。"


def _offer(kind, pk, title, hint):
    return {"kind": kind, "id": pk, "title": title, "hint": hint}


def annotate_followups(user, rows):
    """Only flag questions with a report from the immediately following calendar month."""
    if not settings.PILOT_ASSISTANTS or role(user) != "mentor":
        return
    items = {row["id"]: row for row in rows if not row["finished"] and not row["guest"]}
    questions = MentorQuestion.objects.filter(
        owner=user,
        report__project__mentor=user,
        report__project_id__in=items,
        report__project__stage__in=support.HANDLING_STAGES,
    ).values_list("report__project_id", "report__month")
    targets = {(pid, (month + timedelta(days=32)).replace(day=1)) for pid, month in questions}
    if not targets:
        return
    for pid, month, pk, status in (
        support.MonthlyReport.objects.filter(project_id__in=items, month__in={month for _, month in targets})
        .order_by("-month", "-version")
        .values_list("project_id", "month", "pk", "status")
    ):
        if (pid, month) in targets and "followup" not in items[pid]:
            section = "report-" if status == support.REPORT_STATUS.PENDING else "report-log-"
            items[pid].update(followup=f"{month.month} 月进展可回看", followup_anchor=section + str(pk))


def decorate(project, user, groups, chapters):
    """Add one assistant per actual task, or the latest monthly archive in read-only mode."""
    if not settings.PILOT_ASSISTANTS:
        return False
    actor = role(user)
    pitch_added = False
    pending = set()
    for group in groups:
        keys = {item["key"] for item in group["items"]}
        if actor == "wenhui" and "support_reply" in keys:
            group["assistant"] = _offer(
                "support", group["request"].pk, "需求办理助手", "核对本次答复，准备补件说明或进展回复"
            )
        elif actor == "mentor" and "support_month_review" in keys:
            report = group["report"]
            pending.add(report.pk)
            group["assistant"] = _offer("month", report.pk, "月报指导助手", "对照上期计划，查看进展与追问")
        elif (
            actor == "xiaoya"
            and not pitch_added
            and keys.intersection({"life_schedule_pitch", "life_reschedule_pitch", "life_pitch_decide"})
        ):
            pitch = project.pitch_rounds.last()
            if pitch and not pitch.decision:
                group["assistant"] = _offer(
                    "pitch", pitch.pk, "评审准备助手", f"第 {pitch.number} 轮 · 核对材料并准备会前提纲"
                )
                pitch_added = True
    if is_project_mentor(project, user) and project.stage in support.HANDLING_STAGES:
        reports = {}
        for report in project.report_headers:
            reports.setdefault(report.month, report)
        previous = (
            set(
                MentorQuestion.objects.filter(owner=user, report__project=project).values_list(
                    "report__month", flat=True
                )
            )
            if reports
            else set()
        )
        anchors = {row["anchor"]: row for row in (*groups, *chapters)}
        for report in reports.values():
            follow = (report.month - timedelta(days=1)).replace(day=1) in previous
            entry = anchors.get(f"report-{report.pk}" if report.pk in pending else f"report-log-{report.pk}")
            if entry is not None:
                hint = "上月关注的问题有新月报可核对" if follow else "核对进展并记录下月想跟进的问题"
                entry["assistant"] = _offer("month", report.pk, "月报指导助手", hint)
    return any("assistant" in item for item in [*groups, *chapters])


def _target(project, user, kind, pk):
    if not settings.PILOT_ASSISTANTS or kind not in ROLES or role(user) != ROLES[kind]:
        raise PermissionDenied
    if kind == "support":
        item = project.support_requests.get(pk=pk, submitted_at__isnull=False)
        if "support_reply" not in support._available(project, user, item):
            raise PermissionDenied
    elif kind == "pitch":
        item = project.pitch_rounds.last()
        if project.stage not in ("submitted", "pitch") or not item or item.pk != pk or item.decision:
            raise PermissionDenied
    else:
        if not is_project_mentor(project, user) or project.stage not in support.HANDLING_STAGES:
            raise PermissionDenied
        item = project.monthly_reports.get(pk=pk)
        if project.monthly_reports.filter(month=item.month, version__gt=item.version).exists():
            raise PermissionDenied
    return item


def _questions(user, report):
    prev = (report.month - timedelta(days=1)).replace(day=1)
    return (
        MentorQuestion.objects.filter(
            owner=user, report__project_id=report.project_id, report__month__in=(prev, report.month)
        )
        .select_related("report")
        .order_by("report__month", "pk")
    )


def _watches(user, report):
    return [
        {
            "id": q.pk,
            "question": q.question,
            "current": q.report_id == report.pk,
            "previous": q.report.month != report.month,
            "label": f"{q.report.month:%Y-%m} · 第 {q.report.version} 版",
        }
        for q in _questions(user, report)
    ]


def _materials(project, user, kind, item):
    from .agent_evidence import build_evidence

    data = build_evidence(project, user, kind, item.pk)
    data["watches"] = []
    if kind == "month":
        data["watches"] = _watches(user, item)
        if item.status != support.REPORT_STATUS.PENDING or project.stage not in ("angel", "graduating"):
            for draft in data["drafts"]:
                draft.update(action="month_notes", label="个人指导笔记")
    return data


def _identity(project, user, kind, item, data):
    # Include the actual evidence, not just Project.version. Dates, roles, personal notes and
    # submitted versions can change independently of the project counter.
    serialized = json.dumps(
        {k: v for k, v in data.items() if k != "watches"}, sort_keys=True, ensure_ascii=False
    ).encode()
    watches = json.dumps(data["watches"], sort_keys=True, ensure_ascii=False).encode()
    return {
        "who": user.pk,
        "project": project.pk,
        "demo": project.is_demo,
        "version": project.version,
        "day": current_day(project).isoformat(),
        "stage": project.stage,
        "kind": kind,
        "item": item.pk,
        "digest": hashlib.sha256(serialized).hexdigest(),
        "private": hashlib.sha256(watches).hexdigest(),
    }


def _verify(token, identity, action=None):
    try:
        payload = signing.loads(token, salt=SALT, max_age=3600)
    except signing.BadSignature:
        raise ValidationError("核对结果已失效，请重新核对资料。") from None
    scope = payload["scope"]
    if action is not None:
        # Personal reminders have no bearing on the draft or the business action.
        scope["private"] = identity["private"]
    if scope != identity:
        raise ValidationError(STALE)
    if action is not None and (action not in EDITABLE or action not in payload["actions"]):
        raise PermissionDenied
    return payload["engine"]


def validate_submission(project, user, post):
    """Called under the existing project lock. Regular manual submissions work as before."""
    token = post.get("assistant_token")
    if not token:
        return
    action = post.get("action")
    if action not in EDITABLE:
        raise PermissionDenied
    kind = "month" if action == "support_month_review" else "support"
    try:
        item = _target(project, user, kind, _positive(post.get(EDITABLE[action])))
        data = _materials(project, user, kind, item)
        _verify(token, _identity(project, user, kind, item, data), action)
    except ObjectDoesNotExist:
        raise ValidationError(STALE) from None


def _positive(value):
    if not value or not value.isascii() or not value.isdigit() or len(value) > 18 or int(value) < 1:
        raise PermissionDenied
    return int(value)


def _read(actor_id, project_id, version, kind, pk, lock=False):
    user = User.objects.select_related("demo_account").get(pk=actor_id, is_active=True)
    projects = visible_projects(user).select_related("student__demo_account")
    if lock:
        projects = projects.select_for_update(of=("self",))
    project = projects.get(pk=project_id)
    if version != str(project.version):
        raise ValidationError(STALE)
    item = _target(project, user, kind, pk)
    data = _materials(project, user, kind, item)
    return project, user, item, data, _identity(project, user, kind, item, data)


def _event(project, user, kind, pk, operation, engine, start):
    AssistantEvent.objects.create(
        actor=user,
        project=project,
        project_version=project.version,
        kind=kind,
        target_id=pk,
        operation=operation,
        engine=engine,
        model=settings.PILOT_CHAT_MODEL[:140] if engine == "model" or operation == "generate" else "",
        elapsed_ms=int((monotonic() - start) * 1000),
    )


def _request(request, project_id):
    start = monotonic()
    post = request.POST
    kind, op = post.get("kind"), post.get("op")
    if not request.user.is_authenticated or op not in {"inspect", "generate", "apply", "watch", "unwatch"}:
        raise PermissionDenied
    if op in ("watch", "unwatch") and kind != "month":
        raise PermissionDenied
    pk = _positive(post.get("id"))
    args = (request.user.pk, project_id, post.get("version"), kind, pk)
    engine = "rules"
    message = ""
    suggestion = None
    if op == "generate":
        # Do not hold a database transaction or row lock while waiting for inference.
        project, user, item, data, before = _read(*args)
        if not chat_provider.enabled(user):
            raise PermissionDenied
        try:
            suggestion = agent_inference.suggest(user, kind, data)
        except agent_inference.ModelUnavailable:
            message = "模型暂时不可用或建议未通过核对。已保留资料清单和规则草稿，可继续手工办理。"
    with transaction.atomic():
        project, user, item, data, identity = _read(*args, lock=op in ("watch", "unwatch"))
        if op == "generate":
            if identity != before or not chat_provider.enabled(user):
                raise ValidationError(STALE)
            if suggestion:
                agent_inference.augment(kind, data, suggestion)
                engine = "model"
                message = "助手生成了建议追问，请先核对引用。资料清单和办理状态由系统提供。"
        if op == "apply":
            engine = _verify(post.get("token", ""), identity, post.get("action", ""))
            _event(project, user, kind, pk, op, engine, start)
            return JsonResponse({"ok": True})
        if op in ("watch", "unwatch"):
            _verify(post.get("token", ""), identity)
            if op == "watch":
                question = post.get("question", "").strip()
                if not 1 <= len(question) <= 300 or "\x00" in question:
                    return JsonResponse({"error": "请填写 1 至 300 字的跟进问题。"}, status=400)
                MentorQuestion.objects.update_or_create(
                    owner=user, report=item, defaults={"question": question}
                )
                message = "跟进问题已保存，仅本人可见。"
            else:
                _questions(user, item).get(pk=_positive(post.get("watch_id"))).delete()
                message = "已结束个人跟进，月报状态未改变。"
            data["watches"] = _watches(user, item)
            identity = _identity(project, user, kind, item, data)
        allowed = [d["action"] for d in data["drafts"] if d["action"] in EDITABLE]
        token = signing.dumps({"scope": identity, "actions": allowed, "engine": engine}, salt=SALT)
        data.update(token=token, engine=engine, message=message, can_generate=chat_provider.enabled(user))
        _event(project, user, kind, pk, op, engine, start)
        return JsonResponse(data)


@require_POST
def assistant(request, pk):
    try:
        return _request(request, pk)
    except (ObjectDoesNotExist, PermissionDenied):
        return JsonResponse({"error": "当前账号无法办理这条事项，请刷新后核对。"}, status=403)
    except ValidationError as exc:
        return JsonResponse({"error": exc.messages[0]}, status=409)
