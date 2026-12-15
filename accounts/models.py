import uuid

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models


# Reserved domain (RFC 2606): guest addresses can never receive mail or clash with a real one.
GUEST_EMAIL_DOMAIN = "guest.moneydesk.invalid"


class UserManager(BaseUserManager):
    """Users sign in with their email address; there is no username."""

    use_in_migrations = True

    def _create_user(self, email, password, **extra):
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra):
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_guest(self):
        """A visitor trying the app without an account. Signs in only through its session."""
        user = self.model(email=f"guest-{uuid.uuid4().hex}@{GUEST_EMAIL_DOMAIN}", is_guest=True)
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    username = None
    email = models.EmailField("email address", unique=True)
    # Guests use the app without signing up. Their data lives on the server like anyone's, tied to their
    # session; creating an account turns the same user into a normal one, so nothing has to be copied.
    is_guest = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    def __str__(self):
        return self.email


class Preferences(models.Model):
    """Per-user display and notification preferences."""

    class Theme(models.TextChoices):
        LIGHT = "light", "Light"
        DARK = "dark", "Dark"
        SYSTEM = "system", "System"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="preferences")
    currency = models.CharField(max_length=3, default="INR")
    theme = models.CharField(max_length=10, choices=Theme.choices, default=Theme.LIGHT)
    bill_reminders = models.BooleanField(default=True)
    reminder_days_before = models.PositiveSmallIntegerField(default=2)
    weekly_summary = models.BooleanField(default=True)
    overspend_alerts = models.BooleanField(default=True)
    # Optional features, off until the user switches them on.
    feature_save_first = models.BooleanField(default=False)
    feature_budgets = models.BooleanField(default=False)
    feature_goals = models.BooleanField(default=False)
    feature_net_worth = models.BooleanField(default=False)
    feature_lending = models.BooleanField(default=False)
    feature_insights = models.BooleanField(default=False)
    feature_payday_split = models.BooleanField(default=False)
    feature_recurring = models.BooleanField(default=False)
    feature_shared = models.BooleanField(default=False)
    # The dashboard's "Tools you can turn on" card, once the user closes it.
    tools_card_dismissed = models.BooleanField(default=False)
    # Lent & owed: remind me who owes me when my available balance drops below this (minor units; 0 = never).
    lending_reminder_below = models.BigIntegerField(default=200000)
    # "Small leaks": day-to-day spends below this add up unnoticed (minor units; 0 = don't track).
    small_leak_below = models.BigIntegerField(default=10000)

    class Meta:
        verbose_name_plural = "preferences"

    def __str__(self):
        return f"Preferences for {self.user}"
