from django.contrib import admin

from .models import Conversation, ConversationMessage


class ConversationMessageInline(admin.TabularInline):
    model = ConversationMessage
    extra = 0
    fields = ["id", "role", "content", "token_count", "created_at"]
    readonly_fields = ["id", "token_count", "created_at"]
    ordering = ["id"]


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    list_display = ["id", "agent", "title", "status", "context_percent", "updated_at"]
    list_filter = ["status", "agent"]
    search_fields = ["title", "summary_text"]
    readonly_fields = ["context_percent", "created_at", "updated_at"]
    inlines = [ConversationMessageInline]


@admin.register(ConversationMessage)
class ConversationMessageAdmin(admin.ModelAdmin):
    list_display = ["id", "conversation", "role", "token_count", "created_at"]
    list_filter = ["role"]
    search_fields = ["content"]
    readonly_fields = ["id", "token_count", "created_at"]
