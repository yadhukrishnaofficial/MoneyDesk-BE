from django.contrib.auth import password_validation
from rest_framework import serializers

from usage.permissions import can_view_stats

from .models import GUEST_EMAIL_DOMAIN, Preferences, User

SUPPORTED_CURRENCIES = ["INR", "USD", "EUR", "GBP", "AED"]


class UserSerializer(serializers.ModelSerializer):
    # True for the app owner: shows the usage stats page.
    can_view_stats = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "first_name", "last_name", "email", "is_guest", "can_view_stats"]
        read_only_fields = ["id", "is_guest", "can_view_stats"]

    def get_can_view_stats(self, obj):
        return can_view_stats(obj)
        extra_kwargs = {"first_name": {"required": True, "allow_blank": False, "max_length": 40}}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.is_guest:
            data["email"] = ""  # the placeholder address is internal
        return data

    def validate_email(self, value):
        value = value.strip().lower()
        if value.endswith("@" + GUEST_EMAIL_DOMAIN):
            raise serializers.ValidationError("Enter your own email address.")
        if getattr(self.instance, "is_guest", False) and not isinstance(self, RegisterSerializer):
            raise serializers.ValidationError("Create an account to add your email.")
        if User.objects.exclude(pk=getattr(self.instance, "pk", None)).filter(email__iexact=value).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value


class RegisterSerializer(UserSerializer):
    password = serializers.CharField(write_only=True, min_length=8, max_length=128, style={"input_type": "password"})

    class Meta(UserSerializer.Meta):
        fields = UserSerializer.Meta.fields + ["password"]

    def validate(self, attrs):
        candidate = User(email=attrs.get("email"), first_name=attrs.get("first_name", ""), last_name=attrs.get("last_name", ""))
        try:
            password_validation.validate_password(attrs["password"], user=candidate)
        except Exception as exc:  # django.core.exceptions.ValidationError
            raise serializers.ValidationError({"password": list(getattr(exc, "messages", [str(exc)]))})
        return attrs

    def create(self, validated_data):
        user = User.objects.create_user(**validated_data)
        Preferences.objects.create(user=user)
        return user


class ClaimGuestSerializer(RegisterSerializer):
    """Turns the signed-in guest into a normal account, keeping everything they entered."""

    def update(self, user, validated_data):
        password = validated_data.pop("password")
        for field, value in validated_data.items():
            setattr(user, field, value)
        user.is_guest = False
        user.set_password(password)
        user.save()
        return user


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(style={"input_type": "password"}, trim_whitespace=False)
    # Only used when signing in from guest mode: add the guest's data to the account, or discard it.
    guest_data = serializers.ChoiceField(choices=["merge", "discard"], required=False, default="discard")


class NotificationPreferencesSerializer(serializers.Serializer):
    bill_reminders = serializers.BooleanField(required=False)
    reminder_days_before = serializers.IntegerField(min_value=1, max_value=14, required=False)
    weekly_summary = serializers.BooleanField(required=False)
    overspend_alerts = serializers.BooleanField(required=False)


class FeaturePreferencesSerializer(serializers.Serializer):
    """Optional features the user can switch on or off."""

    save_first = serializers.BooleanField(source="feature_save_first", required=False)
    budgets = serializers.BooleanField(source="feature_budgets", required=False)
    goals = serializers.BooleanField(source="feature_goals", required=False)
    net_worth = serializers.BooleanField(source="feature_net_worth", required=False)
    lending = serializers.BooleanField(source="feature_lending", required=False)
    insights = serializers.BooleanField(source="feature_insights", required=False)
    payday_split = serializers.BooleanField(source="feature_payday_split", required=False)
    recurring = serializers.BooleanField(source="feature_recurring", required=False)
    shared = serializers.BooleanField(source="feature_shared", required=False)


class PreferencesSerializer(serializers.ModelSerializer):
    """Shape: {currency, theme, notifications: {billReminders, ...}, features: {saveFirst, budgets, ...}}"""

    currency = serializers.ChoiceField(choices=SUPPORTED_CURRENCIES, required=False)
    notifications = NotificationPreferencesSerializer(source="*", required=False)
    features = FeaturePreferencesSerializer(source="*", required=False)
    # Lent & owed: show who owes you when available money drops below this (minor units; 0 = never).
    lending_reminder_below = serializers.IntegerField(min_value=0, max_value=100_000_000_00, required=False)
    # Spends below this count as small leaks (minor units; 0 = off).
    small_leak_below = serializers.IntegerField(min_value=0, max_value=1_000_000, required=False)

    class Meta:
        model = Preferences
        fields = [
            "currency",
            "theme",
            "notifications",
            "features",
            "lending_reminder_below",
            "small_leak_below",
            "tools_card_dismissed",
        ]
