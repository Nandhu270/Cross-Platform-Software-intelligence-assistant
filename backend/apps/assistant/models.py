"""Persistent conversation and grounded message models for the AI assistant."""

import uuid

from django.conf import settings
from django.db import models

from apps.projects.models import Project


class MessageRole(models.TextChoices):
    """Supported conversation participant roles."""

    USER = "user", "User"
    ASSISTANT = "assistant", "Assistant"


class EvidenceStatus(models.TextChoices):
    """Grounding classification for assistant responses."""

    USER_QUERY = "user_query", "User Query"
    GROUNDED = "grounded", "Grounded"
    INSUFFICIENT_CONTEXT = "insufficient_context", "Insufficient Context"


class Conversation(models.Model):
    """Project-scoped AI assistant conversation owned by an authenticated user."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="assistant_conversations",
    )
    title = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "assistant_conversation"
        ordering = ["-updated_at", "-created_at"]
        indexes = [
            models.Index(fields=["project", "user", "-updated_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.title} ({self.project_id})"


class ChatMessage(models.Model):
    """Single user prompt or grounded assistant answer within a conversation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=20, choices=MessageRole.choices)
    content = models.TextField()
    citations = models.JSONField(default=list, blank=True)
    code_snippets = models.JSONField(default=list, blank=True)
    evidence_status = models.CharField(
        max_length=32,
        choices=EvidenceStatus.choices,
        default=EvidenceStatus.GROUNDED,
    )
    model_used = models.CharField(max_length=150, blank=True, default="")
    provider = models.CharField(max_length=50, blank=True, default="")
    token_usage = models.JSONField(default=dict, blank=True)
    retrieved_chunk_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "assistant_chat_message"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["conversation", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.role} message in {self.conversation_id}"
