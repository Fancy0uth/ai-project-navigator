"""Private teacher notes and operational metadata. No model conversations are kept."""

from django.conf import settings
from django.db import models

from .support_models import MonthlyReport


class MentorQuestion(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    report = models.ForeignKey(MonthlyReport, on_delete=models.CASCADE)
    question = models.CharField(max_length=300)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "report"], name="mentor_question_per_report")]


class AssistantEvent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    project = models.ForeignKey("flow.Project", on_delete=models.CASCADE)
    project_version = models.PositiveIntegerField()
    kind = models.CharField(max_length=16)
    target_id = models.PositiveBigIntegerField()
    operation = models.CharField(max_length=16)
    engine = models.CharField(max_length=16)
    model = models.CharField(max_length=140, blank=True)
    elapsed_ms = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
