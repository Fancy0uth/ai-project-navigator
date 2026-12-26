"""Private, bounded, versioned conversation for a single workspace and recipient."""

from django.conf import settings
from django.db import models


class Conversation(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    project = models.ForeignKey("Project", on_delete=models.CASCADE, null=True)
    scope = models.CharField(max_length=160)
    snapshot = models.CharField(max_length=64)
    generation = models.PositiveBigIntegerField(default=0)
    turns = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner", "scope"), name="private_task_chat")
        ]
