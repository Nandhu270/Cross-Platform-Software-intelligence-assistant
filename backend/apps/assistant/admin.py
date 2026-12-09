"""Admin registration for assistant conversations and messages."""

from django.contrib import admin

from apps.assistant.models import ChatMessage, Conversation


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "project", "user", "updated_at")
    search_fields = ("title", "user__email", "project__name")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("id", "conversation", "role", "evidence_status", "model_used", "created_at")
    list_filter = ("role", "evidence_status", "provider")
    readonly_fields = ("id", "created_at")
