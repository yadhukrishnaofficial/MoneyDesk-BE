from django.conf import settings
from rest_framework.permissions import BasePermission


def can_view_stats(user):
    """Staff users, plus anyone whose email is listed in STATS_ADMIN_EMAILS (no Django admin needed)."""
    if not user or not user.is_authenticated or getattr(user, "is_guest", False):
        return False
    return user.is_staff or user.email.lower() in settings.STATS_ADMIN_EMAILS


class CanViewStats(BasePermission):
    message = "Only the app owner can see usage stats."

    def has_permission(self, request, view):
        return can_view_stats(request.user)
