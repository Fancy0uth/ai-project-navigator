import uuid

from django.conf import settings
from django.db import models


class SupportRequest(models.Model):
    class Category(models.TextChoices):
        MENTOR = "mentor", "导师指导"
        VENUE = "venue", "场地"
        EQUIPMENT = "equipment", "设备"
        TRAINING = "training", "培训"
        OTHER = "other", "其他"

    class Status(models.TextChoices):
        DRAFT = "draft", "草稿"
        SUBMITTED = "submitted", "待文慧办理"
        SUPPLEMENT = "supplement", "待学生补件"
        MENTOR = "mentor", "待导师反馈"
        HANDLING = "handling", "待文慧落实"
        IMPLEMENTED = "implemented", "已落实"
        REJECTED = "rejected", "审批未通过"

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="support_requests")
    draft_token = models.UUIDField(default=uuid.uuid4, editable=False)
    category = models.CharField(max_length=16, choices=Category.choices)
    subject = models.CharField(max_length=100)
    description = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    requires_approval = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("project", "draft_token"), name="unique_support_draft_token")
        ]
        ordering = ("pk",)


class SupportMaterial(models.Model):
    request = models.ForeignKey(SupportRequest, on_delete=models.CASCADE, related_name="materials")
    number = models.PositiveIntegerField()
    note = models.TextField(blank=True)
    attachment = models.OneToOneField(
        "flow.Attachment", on_delete=models.RESTRICT, null=True, blank=True, related_name="support_material"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("request", "number"), name="unique_support_material_version")
        ]
        ordering = ("number",)


class SupportRecord(models.Model):
    class Action(models.TextChoices):
        SUBMIT = "submit", "正式提交"
        RETURN = "return", "要求补件"
        SUPPLEMENT = "supplement", "补交材料"
        REPLY = "reply", "文慧回复"
        ASSIGN = "assign", "指派导师"
        WITHDRAW = "withdraw", "撤回指导指派"
        FEEDBACK = "feedback", "导师提交反馈"
        APPROVE = "approve", "正式批准"
        REQUIRE = "require", "转入正式审批"
        REJECT = "reject", "正式审批未通过"
        IMPLEMENT = "implement", "登记落实"

    request = models.ForeignKey(SupportRequest, on_delete=models.CASCADE, related_name="records")
    material = models.ForeignKey(SupportMaterial, on_delete=models.RESTRICT, related_name="records")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=Action.choices)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("pk",)


class GuidanceAssignment(models.Model):
    request = models.ForeignKey(SupportRequest, on_delete=models.CASCADE, related_name="guidance")
    mentor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="guidance_assignments"
    )
    material = models.ForeignKey(SupportMaterial, on_delete=models.RESTRICT)
    share_attachment = models.BooleanField(default=False)
    brief = models.TextField()
    feedback = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("request",),
                condition=models.Q(submitted_at=None, withdrawn_at=None),
                name="unique_pending_guidance",
            )
        ]
        ordering = ("pk",)


class MonthlyReport(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = "submitted", "已提交"
        PENDING = "pending", "待项目导师审批"
        APPROVED = "approved", "审批通过"
        REJECTED = "rejected", "审批未通过"

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="monthly_reports")
    month = models.DateField()
    version = models.PositiveIntegerField(default=1)
    progress = models.TextField()
    next_steps = models.TextField()
    attachment = models.OneToOneField(
        "flow.Attachment", on_delete=models.RESTRICT, null=True, blank=True, related_name="monthly_report"
    )
    status = models.CharField(max_length=16, choices=Status.choices)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    review_note = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("project", "month", "version"), name="unique_monthly_report_version"
            )
        ]
        ordering = ("-month", "-version")
