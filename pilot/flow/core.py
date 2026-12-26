from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

STAGES = {
    "draft": "申请草稿",
    "submitted": "待中心受理",
    "pitch": "待 Pitch 评审",
    "revision": "待补件复评",
    "passed": "待签署",
    "pre": "预孵化",
    "incubation": "孵化中",
    "extended": "延期跟进",
    "angel": "天使投资阶段",
    "graduating": "已决定毕业，待文慧核对",
    "closed": "已结项",
    "archived": "申请结束归档",
}
ROLES = {"student": "学生负责人", "xiaoya": "小亚老师", "wenhui": "文慧老师", "mentor": "项目导师"}
CENTER = ("xiaoya", "wenhui")
# These keys identify dedicated demo seats. A username alone never grants access.
ACCOUNTS = [
    ("student", "student", "林同学"),
    ("xiaoya", "xiaoya", "小亚老师"),
    ("wenhui", "wenhui", "文慧老师"),
    ("mentor", "mentor", "陈导师"),
]
DEMO_ROLES = {key: group for key, group, _ in ACCOUNTS} | {"student2": "student", "mentor2": "mentor"}
ALLOWED_EXTENSIONS = (
    ".pdf",
    ".ppt",
    ".pptx",
    ".doc",
    ".docx",
    ".xlsx",
    ".txt",
    ".md",
    ".jpg",
    ".jpeg",
    ".png",
    ".csv",
)


class DemoAccount(models.Model):
    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name="demo_account")
    key = models.CharField(max_length=16, unique=True)


class AccessCode(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="access_codes")
    issued_by = models.ForeignKey(User, null=True, on_delete=models.PROTECT, related_name="+")
    issued_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)
    password_hash = models.CharField(max_length=128)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user",),
                condition=models.Q(used_at=None, revoked_at=None),
                name="unique_pending_access_code",
            )
        ]


class AccountSuspension(models.Model):
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="suspensions")
    paused_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    paused_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=300)
    resumed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("user",), condition=models.Q(resumed_at=None), name="one_current_suspension"
            )
        ]


class Project(models.Model):
    title = models.CharField(max_length=160)
    student = models.ForeignKey(User, on_delete=models.PROTECT, related_name="pilot_projects")
    mentor = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True, related_name="mentored_pilot_projects"
    )
    stage = models.CharField(max_length=22, default="draft", choices=list(STAGES.items()), db_index=True)
    contract_date = models.DateField(null=True, blank=True)
    sim_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    creation_token = models.UUIDField(null=True, editable=False)
    version = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("student", "creation_token"), name="unique_new_project_token")
        ]

    @property
    def stage_label(self):
        return STAGES.get(self.stage, self.stage)

    @property
    def display_title(self):
        # Old seeded titles described their initial state. That label gets stale as a case advances.
        if self.is_demo and self.title.startswith("试用样例 · "):
            return self.title.removeprefix("试用样例 · ").split("｜", 1)[0]
        return self.title

    @property
    def is_demo(self):
        return is_demo(self.student)

    def __str__(self):
        return self.title


class Event(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    actor = models.ForeignKey(User, on_delete=models.PROTECT, null=True)
    note = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


def upload_key(obj, name):
    return f"project/{obj.project_id}/{uuid4().hex}"


class Attachment(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    label = models.CharField(max_length=150)
    original_name = models.CharField(max_length=180)
    file = models.FileField(upload_to=upload_key)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.original_name


def center_username(group):
    return {"xiaoya": settings.PILOT_XIAOYA_USERNAME, "wenhui": settings.PILOT_WENHUI_USERNAME}[group]


def is_demo(user):
    return getattr(user, "demo_account", None) is not None


def role(user):
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return ""
    seat = getattr(user, "demo_account", None)
    if seat and not settings.PILOT_DEMO:
        return ""
    if not hasattr(user, "_pilot_groups"):
        user._pilot_groups = set(user.groups.values_list("name", flat=True)).intersection(ROLES)
    if len(user._pilot_groups) != 1:
        return ""
    group = next(iter(user._pilot_groups))
    if seat:
        return group if DEMO_ROLES.get(seat.key) == group else ""
    if group in CENTER and user.username != center_username(group):
        return ""
    return group


def same_space(project, user):
    return bool(role(user)) and is_demo(user) == project.is_demo


def is_project_mentor(project, user):
    return role(user) == "mentor" and project.mentor_id == user.pk and same_space(project, user)


def mentor_choices(project):
    return (
        User.objects.filter(
            is_active=True,
            groups__name="mentor",
            demo_account__isnull=not project.is_demo,
        )
        .select_related("demo_account")
        .order_by("first_name", "username")
    )


def visible_projects(user):
    actor = role(user)
    projects = Project.objects.filter(student__demo_account__isnull=not is_demo(user))
    if actor == "student":
        return projects.filter(student=user)
    projects = projects.exclude(stage="draft")
    if actor in CENTER:
        return projects
    if actor == "mentor":
        from .support_models import GuidanceAssignment

        shared = GuidanceAssignment.objects.filter(mentor=user, withdrawn_at=None).values(
            "request__project_id"
        )
        return projects.filter(models.Q(mentor=user) | models.Q(pk__in=shared))
    return projects.none()


def current_day(project):
    if project.sim_date and project.is_demo:
        return project.sim_date
    return timezone.localdate()


def log(project, user, note):
    return Event.objects.create(project=project, actor=user, note=note)


def validate_file(uploaded):
    if not uploaded or not getattr(uploaded, "size", 0):
        raise ValidationError("请选择非空附件。")
    if uploaded.size > 12 * 1024 * 1024:
        raise ValidationError("每个附件最多 12 MB。")
    name = Path(uploaded.name).name
    if len(name) > 180 or any(ord(ch) < 32 for ch in name):
        raise ValidationError("请缩短文件名至 180 个字符以内，并移除特殊控制字符。")
    if Path(name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ValidationError("请上传 PDF、Office 文档、文本、CSV、JPG 或 PNG 文件。")
    return name


def save_file(project, user, uploaded, label):
    name = validate_file(uploaded)
    return Attachment.objects.create(
        project=project, actor=user, file=uploaded, label=label, original_name=name
    )
