from django.contrib import admin

from .models import Category, Commitment, CommitmentSkip, SalaryProfile, Transaction


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["id", "name", "type", "is_user_selectable", "sort_order"]


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ["date", "user", "type", "amount", "category", "description", "source"]
    list_filter = ["type", "source", "category"]
    search_fields = ["description", "user__email"]


@admin.register(Commitment)
class CommitmentAdmin(admin.ModelAdmin):
    list_display = ["name", "user", "kind", "amount", "recurrence", "due_date", "is_active"]
    list_filter = ["kind", "recurrence", "is_active"]


@admin.register(SalaryProfile)
class SalaryProfileAdmin(admin.ModelAdmin):
    list_display = ["user", "monthly_salary", "salary_day", "balance_anchor_date"]


@admin.register(CommitmentSkip)
class CommitmentSkipAdmin(admin.ModelAdmin):
    list_display = ("commitment", "due_date", "created_at")
