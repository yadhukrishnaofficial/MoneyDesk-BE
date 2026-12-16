"""
Usage tracking and feedback.

Only *that* someone used the app on a day is recorded: no pages, amounts or other financial data. Both models
are deleted with the user, so deleting an account (or a stale guest) removes them too.
"""

from django.conf import settings
from django.db import models


class DailyActivity(models.Model):
    """One row per user per day they made at least one signed-in request."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="activity_days")
    date = models.DateField()

    class Meta:
        verbose_name_plural = "daily activity"
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_activity_per_day")]
        indexes = [models.Index(fields=["date"])]

    def __str__(self):
        return f"{self.user} on {self.date}"


class Feedback(models.Model):
    """A bug report, idea or comment sent from inside the app."""

    class Kind(models.TextChoices):
        BUG = "bug", "Bug"
        IDEA = "idea", "Idea"
        OTHER = "other", "Other"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="feedback")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    message = models.TextField(max_length=2000)
    # The app page it was sent from, e.g. "/transactions", to help reproduce bugs.
    page = models.CharField(max_length=200, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "feedback"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} from {self.user} ({self.created_at:%Y-%m-%d})"
