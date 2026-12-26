"""Immutable, reviewed source editions for the student assistant."""

from django.conf import settings
from django.db import models

from .core import STAGES


class KnowledgeDocument(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "待发布"
        PUBLISHED = "published", "已发布"
        WITHDRAWN = "withdrawn", "已撤下"

    title = models.CharField(max_length=120)
    stage = models.CharField(max_length=22, blank=True, choices=[("", "全部阶段"), *STAGES.items()])
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    source_name = models.CharField(max_length=180, blank=True)
    warning = models.CharField(max_length=150, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    published_at = models.DateTimeField(null=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    withdrawn_at = models.DateTimeField(null=True)

    class Meta:
        ordering = ("-pk",)
        constraints = [
            models.UniqueConstraint(fields=("title", "stage", "version"), name="knowledge_unique_version"),
            models.UniqueConstraint(
                fields=("title", "stage"),
                condition=models.Q(status="published"),
                name="knowledge_single_published",
            ),
        ]
        indexes = [models.Index(fields=("status", "stage"), name="knowledge_status_stage")]


class KnowledgeChunk(models.Model):
    document = models.ForeignKey(KnowledgeDocument, on_delete=models.CASCADE, related_name="chunks")
    number = models.PositiveIntegerField()
    location = models.CharField(max_length=80)
    text = models.TextField()

    class Meta:
        ordering = ("number",)
        constraints = [models.UniqueConstraint(fields=("document", "number"), name="knowledge_chunk_order")]
