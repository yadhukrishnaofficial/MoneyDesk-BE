from django.contrib import admin

from .models import DailyActivity, Feedback


@admin.register(Feedback)
class FeedbackAdmin(admin.ModelAdmin):
    list_display = ["created_at", "kind", "user", "page", "resolved"]
    list_filter = ["kind", "resolved"]
    search_fields = ["message", "user__email"]
    readonly_fields = ["user", "kind", "message", "page", "user_agent", "created_at"]


@admin.register(DailyActivity)
class DailyActivityAdmin(admin.ModelAdmin):
    list_display = ["date", "user"]
    list_filter = ["date"]
