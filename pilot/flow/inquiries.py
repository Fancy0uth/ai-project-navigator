"""Human handoff is a separate, explicit action. Never forward a chat transcript."""

import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, F, When
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .core import CENTER, ROLES, is_demo, role, visible_projects
from .inquiry_models import Inquiry


def _route(project):
    if project is None or project.stage in ("draft", "submitted", "pitch", "revision", "archived"):
        return "xiaoya"
    return "wenhui"


def recipient(project):
    return ROLES[_route(project)]


def _actor(user):
    if not getattr(user, "is_authenticated", False):
        raise PermissionDenied
    try:
        return User.objects.select_related("demo_account").get(pk=user.pk, is_active=True)
    except User.DoesNotExist:
        raise PermissionDenied from None


@transaction.atomic
def submit(user, project, question, nonce):
    student = _actor(user)
    if role(student) != "student":
        raise PermissionDenied
    if not isinstance(nonce, str) or not re.fullmatch("[a-fA-F0-9]{32}", nonce):
        raise ValidationError("这条问题的转交凭据无效，请重新选择问题。")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000 or "\0" in question:
        raise ValidationError("请填写 1 至 2000 字的问题。")
    if project is not None:
        latest = visible_projects(student).select_for_update(of=("self",)).filter(pk=project.pk).first()
        if latest is None or latest.stage == "closed":
            raise PermissionDenied
        if recipient(latest) != recipient(project) or (project.stage == "draft") != (
            latest.stage == "draft"
        ):
            raise ValidationError("项目进度已变化，请重新确认转交对象。")
        # A draft remains private even if it is submitted after this question.
        project = None if latest.stage == "draft" else latest
    values = {"project": project, "question": question.strip(), "recipient_role": _route(project)}
    inquiry, created = Inquiry.objects.get_or_create(student=student, nonce=nonce.lower(), defaults=values)
    if not created and (
        inquiry.question != values["question"] or inquiry.project_id != getattr(project, "pk", None)
    ):
        raise ValidationError("本条问题已经转交，请勿重复提交另一份内容。")
    return inquiry


def _assigned(user):
    who = role(user)
    if who not in CENTER:
        raise PermissionDenied
    return Inquiry.objects.filter(
        recipient_role=who,
        student__demo_account__isnull=not is_demo(user),
    )


def pending_count(user):
    """Management summaries receive a count, never the questions or answers."""
    return _assigned(user).filter(answered_at=None).count()


def board(user, params=None):
    """Dashboard pagination is independent of the project list and its filters."""
    who = role(user)
    if who in CENTER:
        items = _assigned(user)
    elif who == "student":
        items = Inquiry.objects.filter(student=user)
    else:
        return {}
    visible = visible_projects(user).exclude(stage="draft").values("pk")
    rows = items.annotate(
        visible_project=Case(
            When(project_id__in=visible, project__student_id=F("student_id"), then=F("project_id"))
        )
    ).values("id", "question", "created_at", "answered_at", "answer", "visible_project", "recipient_role")
    params = params or {}
    pending = rows.filter(answered_at=None).order_by("pk")
    answered = rows.exclude(answered_at=None).order_by("-answered_at", "-pk")
    return {
        "inquiry_staff": who in CENTER,
        "inquiry_pending": Paginator(pending, 8).get_page(params.get("waiting")),
        "inquiry_answered": Paginator(answered, 8).get_page(params.get("replied")),
    }


@login_required
@require_POST
@transaction.atomic
def reply(request, pk):
    teacher = _actor(request.user)
    item = get_object_or_404(_assigned(teacher).select_for_update(of=("self",)), pk=pk)
    answer = request.POST.get("answer", "").strip()
    if item.answered_at:
        messages.info(request, "这条问题已答复，原回复已保留。")
    elif not 1 <= len(answer) <= 3000 or "\0" in answer:
        messages.error(request, "答复未发送，请填写 1 至 3000 字后重试。")
    else:
        item.answer = answer
        item.answered_by = teacher
        item.answered_at = timezone.now()
        item.save(update_fields=["answer", "answered_by", "answered_at"])
        messages.success(request, "答复已送达学生工作台。")
    return redirect(reverse("home") + "#inquiries")
