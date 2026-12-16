from rest_framework import serializers

from accounts.models import GUEST_EMAIL_DOMAIN

from .models import Feedback


class FeedbackCreateSerializer(serializers.ModelSerializer):
    message = serializers.CharField(min_length=3, max_length=2000)
    page = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")

    class Meta:
        model = Feedback
        fields = ["id", "kind", "message", "page", "created_at"]
        read_only_fields = ["id", "created_at"]


class FeedbackItemSerializer(serializers.ModelSerializer):
    """Feedback as the app owner sees it on the stats page."""

    sender = serializers.SerializerMethodField()

    class Meta:
        model = Feedback
        fields = ["id", "kind", "message", "page", "user_agent", "resolved", "created_at", "sender"]
        read_only_fields = ["id", "kind", "message", "page", "user_agent", "created_at", "sender"]

    def get_sender(self, obj):
        # The owner may want to reply to a registered user; guests have no address.
        if obj.user.is_guest or obj.user.email.endswith("@" + GUEST_EMAIL_DOMAIN):
            return "Guest"
        return obj.user.email
