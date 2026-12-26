from datetime import date
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import connection, transaction
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import assistant, chat, dashboard, inquiries, life, support
from .accounts import failed_attempt, rate_key, role_context
from .core import (
    ACCOUNTS,
    Attachment,
    DemoAccount,
    Event,
    Project,
    current_day,
    is_demo,
    is_project_mentor,
    log,
    role,
    visible_projects,
)
from .presentation import (
    MentorForm,
    TransferForm,
    file_groups,
    group_tasks,
    is_receipt,
    may_assign,
    progress,
    tasks,
)


def local_quick(request):
    return (
        settings.PILOT_DEMO
        and settings.PILOT_QUICK
        and request.META.get("REMOTE_ADDR") in ("127.0.0.1", "::1")
        and request.get_host().split(":")[0] in ("127.0.0.1", "localhost")
        and not request.is_secure()
        and not any(
            request.META.get(header)
            for header in (
                "HTTP_X_FORWARDED_FOR",
                "HTTP_FORWARDED",
                "HTTP_X_FORWARDED_HOST",
                "HTTP_X_REAL_IP",
            )
        )
        and request.META.get("HTTP_ORIGIN", "") != "null"
    )


def login_data(request, error=""):
    target = request.POST.get("next", request.GET.get("next", ""))
    if not (
        target.startswith("/")
        and url_has_allowed_host_and_scheme(
            target,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        target = ""
    return {"next": target, "error": error, "demo_quick": local_quick(request)}


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def signin(request):
    if request.method == "GET":
        if request.user.is_authenticated:
            return redirect("home")
        return render(request, "login.html", login_data(request))
    username = request.POST.get("username", "").strip()[:150]
    throttle = rate_key(request, "login", username)
    if cache.get(throttle, 0) >= 12:
        return render(
            request, "login.html", login_data(request, "尝试次数过多，请在 5 分钟后重试。"), status=429
        )
    user = authenticate(request, username=username, password=request.POST.get("password", ""))
    if user and role(user):
        cache.delete(throttle)
        login(request, user)
        return redirect(login_data(request)["next"] or "home")
    failed_attempt(throttle)
    return render(
        request, "login.html", login_data(request, "账号或密码不正确。首次使用请先激活账号。"), status=401
    )


@require_GET
def demo(request):
    if not local_quick(request):
        raise Http404
    if request.user.is_authenticated:
        return redirect("home")
    options = []
    seats = {s.key: s.user for s in DemoAccount.objects.select_related("user").filter(user__is_active=True)}
    for key, group, label in ACCOUNTS:
        if key in seats and role(seats[key]) == group:
            options.append({"key": key, "username": seats[key].username, "label": label})
    return render(request, "demo.html", {"demo_accounts": options, "center_people": settings.CENTER_PEOPLE})


@require_POST
def quick(request):
    if not local_quick(request) or request.user.is_authenticated:
        raise PermissionDenied
    seat = get_object_or_404(
        DemoAccount.objects.select_related("user"),
        user__username=request.POST.get("username", ""),
        user__is_active=True,
        key__in=[key for key, _, _ in ACCOUNTS],
    )
    if not role(seat.user):
        raise PermissionDenied
    login(request, seat.user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect("home")


@require_POST
def signout(request):
    back_to_demo = is_demo(request.user) and local_quick(request)
    logout(request)
    return redirect("demo" if back_to_demo else "login")


class NewProjectForm(forms.Form):
    title = forms.CharField(label="项目名称", min_length=1, max_length=160)
    token = forms.UUIDField(widget=forms.HiddenInput)


def home_page(request, form=None):
    user = request.user
    data = dashboard.board(user, request.GET)
    page = Paginator(data.pop("items"), 15).get_page(request.GET.get("page"))
    assistant.annotate_followups(user, page.object_list)
    return render(
        request,
        "home.html",
        {
            **role_context(user),
            **data,
            **inquiries.board(user, request.GET),
            "chat_kind": ("student" if role(user) == "student" else "center")
            if settings.PILOT_ASSISTANTS and role(user) in ("student", "wenhui", "xiaoya") else "",
            "page": page,
            "projects": page.object_list,
            "new_form": form or NewProjectForm(initial={"token": uuid4()}),
            "center_people": settings.CENTER_PEOPLE,
            "today": timezone.localdate(),
        },
        status=400 if form is not None else 200,
    )


@login_required
@require_GET
def home(request):
    return home_page(request)


@login_required
@require_POST
def new(request):
    if role(request.user) != "student":
        raise PermissionDenied
    form = NewProjectForm(request.POST)
    if not form.is_valid():
        if "token" in form.errors:
            messages.error(request, "创建页面已失效，请从工作台重新发起项目。")
            return redirect("home")
        return home_page(request, form)
    with transaction.atomic():
        project, created = Project.objects.get_or_create(
            student=request.user,
            creation_token=form.cleaned_data["token"],
            defaults={
                "title": form.cleaned_data["title"],
                "sim_date": timezone.localdate() if is_demo(request.user) else None,
            },
        )
        if created:
            log(project, request.user, "建立入孵申请草稿")
    return redirect("project", pk=project.pk)


def attachments_for(p, user):
    return support.visible_attachments(Attachment.objects.filter(project=p), user)


def may_clock(project, user):
    return (
        project.is_demo
        and is_demo(user)
        and (role(user) == "wenhui" or is_project_mentor(project, user))
        and project.stage in life.ACTIVE_REVIEW_STAGES
    )


def project_page(request, pk, *, error=None, status=200):
    user = request.user
    p = get_object_or_404(dashboard.projects_for(user), pk=pk)
    summary = dashboard.summary(p, user)
    receipt = is_receipt(p, user)
    loaded_requests = [] if receipt else support.requests_for_display(p, user)
    options = tasks(p, user, loaded_requests=loaded_requests)
    details = []
    support_details = []
    events = []
    files = []
    if receipt:
        details = [("结项回执", "项目导师已作出毕业决定，文慧老师已完成最终核对。")]
        closure = getattr(p, "closure", None)
        if closure:
            details.append(("结项时间", timezone.localtime(closure.checked_at).strftime("%Y-%m-%d %H:%M")))
    else:
        if not summary["guest"]:
            details = life.chapters(p, user)
        support_details = support.chapters(p, user, loaded_requests=loaded_requests)
        if role(user) != "mentor":
            events = Event.objects.filter(project=p).select_related("actor").order_by("-pk")
            if role(user) == "xiaoya":
                events = events.exclude(note__startswith="支持需求").exclude(note__contains="月报")
        files = list(attachments_for(p, user).order_by("-pk"))
    grouped, shown = group_tasks(
        p,
        user,
        options,
        summary,
        files,
        loaded_requests=loaded_requests,
        failed=request if error else None,
        error=error,
    )
    has_assistant = assistant.decorate(p, user, grouped, support_details)
    return render(
        request,
        "project.html",
        {
            "project": p,
            "actions": options,
            "groups": grouped,
            "has_assistant": has_assistant,
            "chat_kind": "project" if settings.PILOT_ASSISTANTS and not receipt else "",
            "summary": summary,
            "details": details,
            "support_details": support_details,
            "events": events,
            "attachments": files,
            "file_groups": file_groups(files),
            "receipt": receipt,
            "can_clock": may_clock(p, user),
            "clock_date": current_day(p).isoformat(),
            "steps": [] if summary["guest"] or receipt else progress(p, details),
            "error": error,
            "error_shown": shown,
            **role_context(user),
        },
        status=status,
    )


@login_required
@require_GET
def project_view(request, pk):
    return project_page(request, pk)


def locked_project(user, pk):
    return get_object_or_404(
        Project.objects.select_for_update(of=("self",))
        .select_related("student__demo_account")
        .filter(pk__in=visible_projects(user).values("pk")),
        pk=pk,
    )


def bump_version(project):
    project.version += 1
    project.save(update_fields=["version"])


@login_required
@require_POST
def act(request, pk):
    user = request.user
    try:
        with transaction.atomic():
            project = locked_project(user, pk)
            if is_receipt(project, user):
                raise PermissionDenied
            key = request.POST.get("action", "")
            version = request.POST.get("version")
            if version is None or not version.isdecimal():
                raise PermissionDenied
            confirm = key in ("life_review_confirm_student", "life_review_confirm_mentor")
            # Both parties can confirm the same proposal from already-open tabs. The proposal
            # token below is checked under the row lock and changes on every reschedule.
            if version != str(project.version) and not confirm:
                # Never silently re-apply an old decision or replace somebody else's newer work.
                return project_page(
                    request, pk, error="项目有新的办理记录，本次未保存。请核对最新内容后再提交。", status=409
                )
            if request.POST.get("assistant_token", "").startswith("dialog."):
                chat.validate_submission(project, user, request.POST)
            else:
                assistant.validate_submission(project, user, request.POST)
            if key == "transfer_project_mentor":
                if not dashboard.may_transfer(project, user):
                    raise PermissionDenied
                form = TransferForm(project, request.POST)
                if not form.is_valid():
                    raise ValidationError("请核对接任导师和更换原因。")
                life.transfer_mentor(project, user, form.cleaned_data)
            elif key == "assign_project_mentor":
                if not may_assign(project, user):
                    raise PermissionDenied
                form = MentorForm(project, request.POST)
                if not form.is_valid():
                    raise ValidationError("请从当前已激活的导师中选择。")
                project.mentor = form.cleaned_data["mentor"]
                project.save(update_fields=["mentor"])
                log(
                    project,
                    user,
                    "指定项目导师：" + (project.mentor.get_full_name() or project.mentor.username),
                )
            elif key.startswith("life_"):
                life.perform(project, user, key, request.POST, request.FILES)
            elif key.startswith("support_"):
                support.perform(project, user, key, request.POST, request.FILES)
            else:
                raise PermissionDenied
            bump_version(project)
        messages.success(
            request,
            {
                "life_save_draft": "申请已保存为草稿。请核对材料，再正式提交给中心。",
                "support_save_draft": "需求草稿已保存。确认内容后，请点击「提交中心办理」。",
                "life_submit": "申请已提交，等待小亚安排 Pitch。",
                "life_submit_signing": "签署材料已提交，等待文慧老师核对。",
                "life_return_signing": "已退回签署材料，等待学生更正。",
                "life_correct_signing": "签署材料已更新，等待文慧老师重新核对。",
                "life_close": "项目已结项。",
                "assign_project_mentor": "项目导师已指定。",
                "transfer_project_mentor": "已更换项目导师，未完成的复核会议需由新导师重新安排。",
                "support_withdraw": "指导指派已撤回，可以重新指派。",
                "support_submit": "需求已提交给文慧老师。",
                "support_month_submit": "月报已提交。",
                "support_month_resubmit": "新版本已提交，等待项目导师审批。",
            }.get(key, "办理结果已保存。"),
        )
    except ValidationError as exc:
        return project_page(request, pk, error=" ".join(exc.messages), status=422)
    return redirect("project", pk=pk)


@login_required
@require_POST
def clock(request, pk):
    with transaction.atomic():
        project = locked_project(request.user, pk)
        if not may_clock(project, request.user):
            raise PermissionDenied
        try:
            day = date.fromisoformat(request.POST.get("date", ""))
        except ValueError:
            messages.error(request, "请选择有效的演示日期。")
            return redirect("project", pk=pk)
        if day < current_day(project):
            messages.error(request, "演示日期只能向前推进。")
            return redirect("project", pk=pk)
        if project.sim_date != day:
            project.sim_date = day
            project.save(update_fields=["sim_date"])
            log(project, request.user, f"调整本项目演示日期至 {day}")
            bump_version(project)
        life.tick(project, day)
        messages.success(request, "已检查此日期到期的会议。")
    return redirect("project", pk=pk)


@login_required
@require_GET
def file_view(request, pk):
    attachment = get_object_or_404(support.visible_attachments(Attachment.objects.all(), request.user), pk=pk)
    try:
        handle = attachment.file.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    return FileResponse(
        handle, as_attachment=True, filename=attachment.original_name, content_type="application/octet-stream"
    )


def materials(filename, name):
    path = settings.BASE_DIR / "resources" / filename
    if not path.is_file():
        raise Http404
    return FileResponse(path.open("rb"), as_attachment=True, filename=name)


@login_required
@require_GET
def kit(request):
    if not settings.PILOT_DEMO or not is_demo(request.user):
        raise Http404
    return materials("trial-kit.zip", "浦创汇-演示材料.zip")


@login_required
@require_GET
def blank_templates(request):
    return materials("application-kit.zip", "浦创汇-申请与签署空白模板.zip")


@require_GET
def asset(request, name):
    types = {
        "app.css": "text/css; charset=utf-8",
        "knowledge.css": "text/css; charset=utf-8",
        "inquiries.css": "text/css; charset=utf-8",
        "chat.css": "text/css; charset=utf-8",
        "chat.js": "application/javascript",
        "app.js": "application/javascript",
        "assistant.js": "application/javascript",
        "assistant.css": "text/css; charset=utf-8",
        "campus.webp": "image/webp",
        "icons.svg": "image/svg+xml",
        "mark.svg": "image/svg+xml",
        "branch.svg": "image/svg+xml",
    }
    if name not in types:
        raise Http404
    path = settings.BASE_DIR / "static" / name
    if not path.is_file():
        raise Http404
    response = FileResponse(path.open("rb"), content_type=types[name])
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    return HttpResponse("ready", content_type="text/plain")


def error_page(request, status, title, body):
    return render(
        request, "error.html", {"status_code": status, "title": title, "description": body}, status=status
    )


def csrf_failure(request, reason=""):
    return error_page(
        request, 403, "页面已过期", "请返回工作台重新打开表单。若仍无法提交，请检查浏览器是否允许 Cookie。"
    )


def bad_request(request, exception):
    return error_page(request, 400, "未能读取这次提交", "请检查字段和文件大小，重新打开表单再试。")


def forbidden(request, exception):
    return error_page(request, 403, "当前无法办理", "请核对登录身份和项目的最新状态，或联系中心老师。")


def not_found(request, exception):
    return error_page(
        request, 404, "没有找到这项内容", "页面或材料不存在，或当前账号没有查看权限。请从工作台重新进入。"
    )


def server_error(request):
    return error_page(request, 500, "暂时无法办理", "请稍后重新打开工作台，先核对办理记录，再决定是否重试。")
