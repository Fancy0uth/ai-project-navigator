"""A student-confirmed question and a single reply, isolated from chat history."""

from django.conf import settings
from django.db import models

from .core import ROLES


class Inquiry(models.Model):
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, related_name="inquiries", on_delete=models.PROTECT
    )
    project = models.ForeignKey("flow.Project", null=True, blank=True, on_delete=models.SET_NULL)
    recipient_role = models.CharField(max_length=12, choices=[(r, ROLES[r]) for r in ("xiaoya", "wenhui")])
    nonce = models.CharField(max_length=32)
    question = models.CharField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    answer = models.CharField(max_length=3000, blank=True)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        related_name="inquiry_replies",
        on_delete=models.PROTECT,
    )
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("student", "nonce"), name="unique_student_inquiry_turn")
        ]
        indexes = [models.Index(fields=("recipient_role", "answered_at", "id"), name="inquiry_role_queue")]
