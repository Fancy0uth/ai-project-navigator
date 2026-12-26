"""Read models for the dashboard. No forms, writes or per-project lookups."""

from dataclasses import dataclass

from django.db.models import Exists, OuterRef, Prefetch, Q, Subquery
from django.utils import timezone

from . import life
from .core import CENTER, STAGES, Event, current_day, role, visible_projects
from .life_models import (
    CommitteeDecision,
    PitchRound,
    Review,
    Signing,
    SigningCorrection,
)
from .support import ACTIVE_STAGES, HANDLING_STAGES, REPORT_STATUS, REQUEST_STATUS
from .support_models import GuidanceAssignment, MonthlyReport, SupportRequest


@dataclass(frozen=True)
class Task:
    title: str
    anchor: str
    rank: int = 2


def projects_for(user):
    actor = role(user)
    projects = visible_projects(user).select_related("student__demo_account", "mentor")
    last_pitch = PitchRound.objects.filter(project=OuterRef("pk")).order_by("-number")
    projects = projects.annotate(
        has_signing=Exists(Signing.objects.filter(project=OuterRef("pk"))),
        needs_signing_fix=Exists(SigningCorrection.objects.filter(project=OuterRef("pk"), corrected_at=None)),
        has_committee=Exists(CommitteeDecision.objects.filter(project=OuterRef("pk"))),
        pitch_time=Subquery(last_pitch.values("scheduled_at")[:1]),
    )
    # Request bodies, report content and files are loaded only on an authorized detail page.
    if actor in ("student", "wenhui"):
        if actor == "student":
            others = Event.objects.filter(project=OuterRef("pk")).exclude(actor=user).order_by("-pk")
            projects = projects.annotate(
                last_update=Subquery(others.values("note")[:1]),
                updated=Subquery(others.values("created_at")[:1]),
            )
        statuses = (
            (REQUEST_STATUS.DRAFT, REQUEST_STATUS.SUPPLEMENT)
            if actor == "student"
            else (REQUEST_STATUS.SUBMITTED, REQUEST_STATUS.HANDLING)
        )
        pending = Q(status__in=statuses)
        if actor == "wenhui":
            pending |= Q(
                status=REQUEST_STATUS.MENTOR,
                guidance__mentor__is_active=False,
                guidance__submitted_at=None,
                guidance__withdrawn_at=None,
            )
        projects = projects.prefetch_related(
            Prefetch(
                "support_requests",
                queryset=SupportRequest.objects.filter(pending)
                .distinct()
                .only("id", "project_id", "subject", "status"),
                to_attr="todo_requests",
            )
        )
    if actor in ("mentor", "student"):
        reports = MonthlyReport.objects.only("id", "project_id", "month", "version", "status")
        projects = projects.prefetch_related(
            Prefetch("monthly_reports", queryset=reports, to_attr="report_headers")
        )
    if actor == "mentor":
        assignments = GuidanceAssignment.objects.filter(
            mentor=user,
            submitted_at=None,
            withdrawn_at=None,
        ).only("id", "request_id")
        assigned = (
            SupportRequest.objects.filter(
                guidance__mentor=user,
                guidance__submitted_at=None,
                guidance__withdrawn_at=None,
                status=REQUEST_STATUS.MENTOR,
            )
            .only("id", "project_id")
            .prefetch_related(Prefetch("guidance", queryset=assignments, to_attr="assigned"))
        )
        projects = projects.prefetch_related(
            Prefetch("support_requests", queryset=assigned, to_attr="guidance_todos")
        )
    review_headers = Review.objects.only(
        "id",
        "project_id",
        "due_on",
        "kind",
        "activated_on",
        "proposed_at",
        "decision",
        "location",
        "director_confirmed_at",
        "student_confirmed_at",
        "organized_at",
    ).order_by("due_on", "pk")
    return projects.prefetch_related(Prefetch("reviews", queryset=review_headers, to_attr="review_headers"))


def may_assign(project, user):
    return (
        role(user) in CENTER
        and project.stage not in ("draft", "archived", "graduating", "closed")
        and not project.mentor_id
    )


def appointment(value):
    return timezone.localtime(value).strftime("%m 月 %d 日 %H:%M")


def may_transfer(project, user):
    return (
        role(user) in CENTER
        and project.mentor_id is not None
        and not project.is_demo
        and project.stage not in ("draft", "archived", "graduating", "closed")
    )


def review_tasks(p, actor, tasks, today):
    angel = p.stage == "angel"
    active = [r for r in p.review_headers if not r.decision and (r.kind in life.ANGEL_KINDS) == angel]
    if actor == "wenhui":
        if angel and not any(r.kind in life.ANGEL_KINDS for r in p.review_headers):
            tasks.append(Task("登记天使轮评审日期", "life_angel_dates"))
        if p.stage == "incubation" and not active:
            tasks.append(Task("登记后续复核日期", "life_schedule_followup", 3))
    next_step = ""
    for review in active:
        label = review.get_kind_display()
        anchor = f"review-{review.pk}"
        if not review.activated_on or review.due_on > today:
            next_step = next_step or f"{review.due_on:%Y-%m-%d} · {label}"
            continue
        if review.organized_at:
            if review.proposed_at and review.proposed_at > timezone.now() and not p.is_demo:
                note = f"{appointment(review.proposed_at)} · {label}"
            else:
                note = f"等待项目导师记录{label}决定"
                if actor == "mentor":
                    tasks.append(Task(f"记录{label}决定", anchor, 0))
        elif not review.proposed_at:
            note = "等待项目导师提出会议时间"
            if actor == "mentor":
                tasks.append(Task(f"提出{label}时间", anchor, 0))
        elif review.student_confirmed_at and review.director_confirmed_at:
            note = "等待文慧组织复核会议"
            if actor == "wenhui":
                tasks.append(Task(f"组织{label}", anchor, 0))
        else:
            note = "等待学生确认时间" if not review.student_confirmed_at else "等待项目导师确认时间"
            if (actor == "student" and not review.student_confirmed_at) or (
                actor == "mentor" and not review.director_confirmed_at
            ):
                tasks.append(Task(f"确认{label}时间", anchor, 0))
        next_step = next_step or note
    if not next_step and p.stage == "pre" and p.contract_date:
        next_step = f"{life._add_months(p.contract_date, 3):%Y-%m-%d} · 三个月复核"
    return next_step


def summary(p, user):
    """A choice of several actions on one request is still one task."""
    actor = role(user)
    today = current_day(p)
    stage = p.stage
    tasks = []
    waiting = "查看项目档案"
    guest = actor == "mentor" and p.mentor_id != user.pk
    if guest:
        waiting = "查看已分配的指导事项"
    elif stage == "draft":
        tasks.append(Task("完善并提交申请", "application", 2))
    elif stage == "submitted":
        waiting = "等待小亚安排 Pitch"
        if actor == "xiaoya":
            tasks.append(Task("安排 Pitch", "life_schedule_pitch", 1))
    elif stage == "revision":
        waiting = "等待学生补交材料"
        if actor == "student":
            tasks.append(Task("按评审意见补件", "life_submit_revision", 0))
    elif stage == "pitch":
        future = p.pitch_time and p.pitch_time > timezone.now() and not p.is_demo
        waiting = f"{appointment(p.pitch_time)} · Pitch" if future else "等待小亚录入会议决定"
        if actor == "xiaoya" and not future:
            tasks.append(Task("录入 Pitch 会议决定", "life_pitch_decide", 1))
    elif stage == "passed":
        waiting = "等待文慧登记合同" if p.has_signing else "等待学生提交签署材料"
        if p.needs_signing_fix:
            waiting = "等待学生更正签署材料"
            if actor == "student":
                tasks.append(Task("更正签署材料", "life_correct_signing", 0))
        elif actor == "wenhui" and p.has_signing:
            tasks.append(Task("核对并登记合同", "life_register_contract", 1))
        if actor == "student" and not p.has_signing:
            tasks.append(Task("提交签署材料", "life_submit_signing", 1))
    elif stage == "graduating":
        waiting = "等待文慧最终核对"
        if actor == "wenhui":
            tasks.append(Task("核对毕业决定并结项", "life_close", 2))
    elif stage == "closed":
        waiting = "查看结项回执" if actor == "student" else "查看结项记录"
    elif stage == "archived":
        waiting = "查看归档原因"
    elif stage in ACTIVE_STAGES:
        waiting = review_tasks(p, actor, tasks, today) or "查看孵化进展"
        if stage == "incubation" and actor == "wenhui" and not p.has_committee:
            tasks.append(Task("录入投资委员会决定", "life_committee_decide", 2))
    if may_assign(p, user):
        tasks.append(Task("指定项目导师", "assign_project_mentor", 2))
    if may_transfer(p, user) and not p.mentor.is_active:
        tasks.append(Task("接替已停用的项目导师", "transfer_project_mentor", 0))
    if stage in HANDLING_STAGES:
        for req in getattr(p, "todo_requests", ()):
            if req.status == REQUEST_STATUS.DRAFT:
                if stage in ACTIVE_STAGES:
                    tasks.append(Task(f"完成草稿 · {req.subject}", f"request-{req.pk}", 3))
            elif req.status == REQUEST_STATUS.MENTOR and actor == "wenhui":
                tasks.append(Task(f"撤回已停用导师的指派 · {req.subject}", f"request-{req.pk}", 0))
            else:
                prefix = "补交材料" if actor == "student" else "办理需求"
                tasks.append(Task(f"{prefix} · {req.subject}", f"request-{req.pk}", 1))
        for req in getattr(p, "guidance_todos", ()):
            if req.assigned:
                tasks.append(Task(f"提交指导反馈 #{req.assigned[0].pk}", f"request-{req.pk}", 1))
        latest = {}
        for report in getattr(p, "report_headers", ()):
            latest.setdefault(report.month, report)
        if not guest:
            if stage in ("angel", "graduating"):
                for report in latest.values():
                    if actor == "mentor" and report.status == REPORT_STATUS.PENDING:
                        tasks.append(Task(f"审批 {report.month:%Y-%m} 月报", f"report-{report.pk}", 1))
                    elif actor == "student" and report.status == REPORT_STATUS.REJECTED:
                        tasks.append(Task(f"重交 {report.month:%Y-%m} 月报", f"report-{report.pk}", 1))
            if actor == "student" and stage in ACTIVE_STAGES and today.replace(day=1) not in latest:
                tasks.append(Task(f"提交 {today:%Y-%m} 月报", "support_month_submit", 3))
    tasks.sort(key=lambda t: t.rank)
    first = tasks[0] if tasks else None
    return {
        "id": p.pk,
        "title": p.display_title,
        "stage": stage,
        "stage_label": p.stage_label,
        "last_update": getattr(p, "last_update", None) if stage != "closed" else None,
        "updated": getattr(p, "updated", None),
        "student": None if guest else p.student,
        "mentor": None if guest else p.mentor,
        "guest": guest,
        "tasks": tasks,
        "action_count": len(tasks),
        "waiting": waiting,
        "next_step": first.title if first else waiting,
        "anchor": first.anchor if first else "",
        "priority": first.rank if first else 9,
        "date": today,
        "finished": stage in ("closed", "archived"),
    }


def board(user, params):
    q = params.get("q", "").strip()[:120]
    stage = params.get("stage", "")
    scope = params.get("scope", "all")
    if scope not in ("todo", "all", "done"):
        scope = "all"
    projects = projects_for(user)
    if q:
        conditions = Q(title__icontains=q)
        if role(user) in CENTER:
            conditions |= Q(student__first_name__icontains=q) | Q(mentor__first_name__icontains=q)
        projects = projects.filter(conditions)
    if stage in STAGES:
        projects = projects.filter(stage=stage)
    else:
        stage = ""
    items = [summary(p, user) for p in projects.order_by("-pk")]
    items.sort(key=lambda item: (item["finished"], item["priority"]))
    pending = [item for item in items if item["action_count"]]
    done = [item for item in items if item["finished"]]
    result = {"all": items, "todo": pending, "done": done}[scope]
    queue = [{"project": item, "task": task} for item in pending for task in item["tasks"]]
    queue.sort(key=lambda entry: entry["task"].rank)
    return {
        "items": result,
        "q": q,
        "stage": stage,
        "scope": scope,
        "all_count": len(items),
        "pending_count": len(pending),
        "done_count": len(done),
        "task_count": sum(i["action_count"] for i in pending),
        "spotlight": pending[0] if pending and scope != "done" and not (q or stage) else None,
        "up_next": queue[1:4],
        "recent": next(
            (
                i
                for i in sorted(
                    (item for item in items if item["last_update"] and not item["finished"]),
                    key=lambda item: item["updated"],
                    reverse=True,
                )
            ),
            None,
        )
        if not (pending or stage or q) and scope == "all"
        else None,
        "stages": STAGES.items(),
    }
