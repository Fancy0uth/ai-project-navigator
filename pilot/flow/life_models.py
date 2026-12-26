from django.conf import settings
from django.db import models


class Application(models.Model):
    project = models.OneToOneField("flow.Project", on_delete=models.CASCADE, related_name="application")
    support = models.TextField(blank=True)
    ppt = models.ForeignKey("flow.Attachment", on_delete=models.SET_NULL, null=True, related_name="+")
    team = models.ForeignKey("flow.Attachment", on_delete=models.SET_NULL, null=True, related_name="+")
    submitted_at = models.DateTimeField(null=True)


class PitchRound(models.Model):
    class Decision(models.TextChoices):
        PASS = "pass", "通过"
        REVISE = "revise", "补件后再评"
        STOP = "stop", "不再复评"

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="pitch_rounds")
    number = models.PositiveIntegerField()
    materials = models.ManyToManyField("flow.Attachment", blank=True)
    student_note = models.TextField(blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    scheduled_at = models.DateTimeField(null=True)
    location = models.CharField(max_length=240, blank=True)
    scheduled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    decision = models.CharField(max_length=10, choices=Decision.choices, blank=True)
    rationale = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    recorded_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("number",)
        constraints = [
            models.UniqueConstraint(fields=("project", "number"), name="unique_project_pitch_round")
        ]


class Signing(models.Model):
    project = models.OneToOneField("flow.Project", on_delete=models.CASCADE, related_name="signing")
    roadmap = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="+")
    budget = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="+")
    members = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="+")
    submitted_at = models.DateTimeField(auto_now_add=True)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    registered_at = models.DateTimeField(null=True)
    check_note = models.TextField(blank=True)


class SigningCorrection(models.Model):
    """The exact set of documents Wen Hui reviewed before requesting a correction."""

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="signing_corrections")
    number = models.PositiveIntegerField()
    roadmap = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="old_roadmaps")
    budget = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="old_budgets")
    members = models.ForeignKey("flow.Attachment", on_delete=models.RESTRICT, related_name="old_members")
    submitted_at = models.DateTimeField()
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    reason = models.TextField()
    corrected_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("number",)
        constraints = [
            models.UniqueConstraint(fields=("project", "number"), name="unique_signing_return"),
            models.UniqueConstraint(
                fields=("project",),
                condition=models.Q(corrected_at=None),
                name="unique_pending_signing_return",
            ),
        ]


class Review(models.Model):
    class Kind(models.TextChoices):
        THREE_MONTH = "three_month", "三个月复核"
        FOLLOWUP = "followup", "后续阶段复核"
        ANGEL_SIX = "angel_six", "天使轮六个月正式评审"
        ANGEL_TWELVE = "angel_twelve", "天使轮十二个月正式评审"

    class Decision(models.TextChoices):
        GRADUATE = "graduate", "毕业"
        INCUBATE = "incubate", "进入孵化"
        EXTEND = "extend", "延期"
        CONTINUE = "continue", "继续天使轮"

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="reviews")
    number = models.PositiveIntegerField()
    kind = models.CharField(max_length=14, choices=Kind.choices)
    due_on = models.DateField()
    activated_on = models.DateField(null=True)
    proposed_at = models.DateTimeField(null=True)
    location = models.CharField(max_length=240, blank=True)
    proposal_number = models.PositiveIntegerField(default=0)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    student_confirmed_at = models.DateTimeField(null=True)
    director_confirmed_at = models.DateTimeField(null=True)
    director_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    organized_at = models.DateTimeField(null=True)
    organized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    decision = models.CharField(max_length=12, choices=Decision.choices, blank=True)
    rationale = models.TextField(blank=True)
    decided_at = models.DateTimeField(null=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )

    class Meta:
        ordering = ("number",)
        constraints = [
            models.UniqueConstraint(fields=("project", "number"), name="unique_project_review_number")
        ]


class CommitteeDecision(models.Model):
    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="committee_decisions")
    approved = models.BooleanField()
    rationale = models.TextField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    recorded_at = models.DateTimeField(auto_now_add=True)


class Funding(models.Model):
    class Kind(models.TextChoices):
        PRE = "pre", "预孵化"
        INCUBATION = "incubation", "孵化"
        ANGEL = "angel", "天使轮"

    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE, related_name="funding_records")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    amount = models.PositiveIntegerField()
    equity = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(fields=("project", "kind"), name="unique_funding_per_project_stage")
        ]


class Closure(models.Model):
    project = models.OneToOneField("flow.Project", on_delete=models.CASCADE, related_name="closure")
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="+")
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    checked_at = models.DateTimeField(auto_now_add=True)
    check_note = models.TextField()
