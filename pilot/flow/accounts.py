"""Invitation-only onboarding for the two center seats, students and mentors."""

import secrets
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .core import (
    CENTER,
    ROLES,
    AccessCode,
    AccountSuspension,
    center_username,
    is_demo,
    role,
)

MEMBER_ROLES = ("student", "mentor")
CODE_LIFETIME = timedelta(days=7)


def role_context(user):
    actor = role(user)
    return {
        "role": actor,
        "role_label": "中心老师" if actor in CENTER else ROLES.get(actor, "访客"),
        "username": user.get_full_name() or user.username,
        "demo": is_demo(user),
        "can_manage": actor in CENTER and not is_demo(user),
    }


def rate_key(request, action, username):
    value = f"{request.META.get('REMOTE_ADDR', '')}|{username.casefold()}"
    return action + "-" + salted_hmac("flow.login", value).hexdigest()


def failed_attempt(key):
    if not cache.add(key, 1, 300):
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, 300)


def make_user(username, name, group):
    user = User.objects.create_user(username=username, first_name=name, password=None, is_active=False)
    user.groups.add(Group.objects.get_or_create(name=group)[0])
    return user


@transaction.atomic
def issue_code(target, actor=None):
    target = User.objects.select_for_update().get(pk=target.pk)
    if is_demo(target) or target.is_staff or target.is_superuser:
        raise PermissionDenied
    groups = set(target.groups.values_list("name", flat=True))
    if actor is not None:
        if role(actor) not in CENTER or is_demo(actor) or groups not in ({"student"}, {"mentor"}):
            raise PermissionDenied
    now = timezone.now()
    target.access_codes.filter(used_at=None, revoked_at=None).update(revoked_at=now)
    raw = secrets.token_urlsafe(18)
    code = AccessCode.objects.create(
        user=target,
        issued_by=actor,
        expires_at=now + CODE_LIFETIME,
        password_hash=make_password(raw),
    )
    return code, raw


class InviteForm(forms.Form):
    role = forms.ChoiceField(label="账号身份", choices=[(value, ROLES[value]) for value in MEMBER_ROLES])
    name = forms.CharField(label="姓名", max_length=50)
    username = forms.RegexField(
        label="登录账号",
        regex=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$",
        max_length=64,
        help_text="请用 3 至 64 个英文字母、数字、点、下划线或短横线，以字母或数字开头。",
        error_messages={"invalid": "请按下方规则填写账号。"},
        widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "none"}),
    )

    def clean_username(self):
        name = self.cleaned_data["username"].lower()
        if name.startswith("demo.") or name in {center_username(g).lower() for g in CENTER}:
            raise ValidationError("该账号名称已保留，请换一个。")
        if User.objects.filter(username__iexact=name).exists():
            raise ValidationError("该账号已存在。如需重设密码，请在成员名单中重新发码。")
        return name


class ActivationForm(SetPasswordForm):
    username = forms.CharField(
        label="登录账号",
        max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autocapitalize": "none"}),
    )
    code = forms.CharField(
        label="一次性激活码",
        max_length=80,
        widget=forms.PasswordInput(attrs={"autocomplete": "one-time-code"}),
    )
    field_order = ("username", "code", "new_password1", "new_password2")

    def __init__(self, user, *args, **kwargs):
        super().__init__(user, *args, **kwargs)
        self.fields[
            "new_password1"
        ].help_text = "至少 10 位，避免使用纯数字、常见密码或与账号过于相似的内容。"
        self.fields["new_password2"].label = "再次输入新密码"


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def activate(request):
    if request.user.is_authenticated:
        return redirect("home")
    status = 200
    form = ActivationForm(User())
    if request.method == "POST":
        username = request.POST.get("username", "").strip()[:150]
        key = rate_key(request, "activate", username)
        if cache.get(key, 0) >= 10:
            return render(
                request,
                "activate.html",
                {"form": form, "error": "尝试次数过多，请在 5 分钟后重试。"},
                status=429,
            )
        with transaction.atomic():
            target = (
                User.objects.select_for_update()
                .filter(username=username, is_superuser=False, is_staff=False)
                .first()
            )
            pending = None
            if target and not is_demo(target):
                pending = target.access_codes.filter(
                    used_at=None,
                    revoked_at=None,
                    expires_at__gt=timezone.now(),
                ).first()
            form = ActivationForm(target or User(), request.POST)
            raw = request.POST.get("code", "").strip()[:80]
            valid = check_password(raw, pending.password_hash if pending else "!")
            if not pending or not valid:
                failed_attempt(key)
                form = ActivationForm(User(), initial={"username": username})
                return render(
                    request,
                    "activate.html",
                    {
                        "form": form,
                        "error": "账号或激活码不正确，或激活码已失效。请向中心老师申请新码。",
                    },
                    status=400,
                )
            target.is_active = True
            if not role(target):
                raise PermissionDenied
            if form.is_valid():
                user = form.save()
                user.suspensions.filter(resumed_at=None).update(resumed_at=timezone.now())
                pending.used_at = timezone.now()
                pending.save(update_fields=["used_at"])
                cache.delete(key)
                cache.delete(rate_key(request, "login", username))
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                messages.success(request, "密码已设置。下次可直接使用账号和密码登录。")
                return redirect("home")
            status = 400
    return render(request, "activate.html", {"form": form}, status=status)


@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def password_change(request):
    if is_demo(request.user):
        raise PermissionDenied
    user = request.user
    if request.method == "POST":
        user = User.objects.select_for_update().get(pk=user.pk)
        if not role(user) or is_demo(user):
            raise PermissionDenied
    form = PasswordChangeForm(user, request.POST if request.method == "POST" else None)
    form.fields["new_password1"].help_text = "至少 10 位，避免纯数字、常见密码或与账号过于相似的内容。"
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        user.access_codes.filter(used_at=None, revoked_at=None).update(revoked_at=timezone.now())
        messages.success(request, "登录密码已更新。")
        return redirect("home")
    return render(request, "password.html", {"form": form, **role_context(request.user)})


def members():
    return (
        User.objects.filter(
            demo_account__isnull=True,
            groups__name__in=MEMBER_ROLES,
            is_superuser=False,
            is_staff=False,
        )
        .exclude(groups__name__in=CENTER)
        .distinct()
    )


@login_required
@require_http_methods(["GET", "POST"])
def manage(request):
    if role(request.user) not in CENTER or is_demo(request.user):
        raise PermissionDenied
    form = InviteForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "invite":
            form = InviteForm(request.POST)
            if form.is_valid():
                try:
                    with transaction.atomic():
                        data = form.cleaned_data
                        target = make_user(data["username"], data["name"], data["role"])
                        code, raw = issue_code(target, request.user)
                except IntegrityError:
                    form.add_error("username", "账号已被使用，请换一个。")
                else:
                    return code_page(request, code, raw)
        elif action in ("reissue", "revoke", "pause"):
            target = get_object_or_404(members(), username=request.POST.get("username", ""))
            if action == "reissue":
                code, raw = issue_code(target, request.user)
                return code_page(request, code, raw)
            with transaction.atomic():
                target = User.objects.select_for_update().get(pk=target.pk)
                if action == "pause":
                    reason = request.POST.get("reason", "").strip()
                    if not reason or len(reason) > 300:
                        messages.error(request, "请提供 1 至 300 字的停用原因。账号未变更。")
                        return redirect("accounts")
                    if not target.is_active or role(target) not in MEMBER_ROLES or is_demo(target):
                        raise PermissionDenied
                    AccountSuspension.objects.create(user=target, paused_by=request.user, reason=reason)
                    target.is_active = False
                    target.set_unusable_password()
                    target.save(update_fields=("is_active", "password"))
                target.access_codes.filter(used_at=None, revoked_at=None).update(revoked_at=timezone.now())
            if action == "pause":
                messages.success(request, f"已停用 {target.username}，原密码和激活码已失效。项目记录已保留。")
                return redirect("accounts")
            messages.success(request, "未使用的激活码已撤销。原密码不受影响。")
            return redirect("accounts")
        else:
            raise PermissionDenied
    q = request.GET.get("q", "").strip()[:100]
    people = members().filter(Q(username__icontains=q) | Q(first_name__icontains=q)).order_by("-pk")
    people = people.prefetch_related(
        "groups",
        Prefetch(
            "access_codes",
            queryset=AccessCode.objects.filter(
                used_at=None,
                revoked_at=None,
                expires_at__gt=timezone.now(),
            ).only("id", "user_id", "expires_at"),
            to_attr="pending_codes",
        ),
        Prefetch("suspensions", queryset=AccountSuspension.objects.filter(resumed_at=None), to_attr="pauses"),
    )
    page = Paginator(people, 20).get_page(request.GET.get("page"))
    for person in page:
        person.role_label = next((ROLES[g.name] for g in person.groups.all() if g.name in MEMBER_ROLES), "")
    return render(
        request,
        "accounts.html",
        {
            "form": form,
            "page": page,
            "q": q,
            "center_people": settings.CENTER_PEOPLE,
            **role_context(request.user),
        },
    )


def code_page(request, code, raw):
    # Show the code once. Never put it in a URL, logs, session, or message cookie.
    return render(request, "issued.html", {"code": code, "raw": raw, **role_context(request.user)})
