"""Usage tracking (active days), in-app feedback and the owner's stats page."""

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Preferences, User

from .models import DailyActivity, Feedback

API = "/api/v1"
PASSWORD = "a-strong-pass-123"
OWNER = "owner@example.com"


def make_user(email, **extra):
    user = User.objects.create_user(email=email, password=PASSWORD, first_name="Test", **extra)
    Preferences.objects.create(user=user)
    return user


@override_settings(STATS_ADMIN_EMAILS=[OWNER])
class UsageTestCase(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters
        self.client = APIClient()
        self.owner = make_user(OWNER)
        self.user = make_user("someone@example.com")

    def sign_in(self, user):
        self.client.force_authenticate(user=None)
        self.client.login(email=user.email, password=PASSWORD)


class ActivityTests(UsageTestCase):
    def test_signed_in_request_records_one_row_per_day(self):
        self.sign_in(self.user)
        self.client.get(f"{API}/me/")
        self.client.get(f"{API}/me/")
        self.assertEqual(DailyActivity.objects.filter(user=self.user, date=timezone.localdate()).count(), 1)

    def test_anonymous_requests_record_nothing(self):
        self.client.get(f"{API}/health/")
        self.client.get(f"{API}/me/")
        self.assertFalse(DailyActivity.objects.exists())

    def test_guest_activity_is_recorded_and_deleted_with_the_guest(self):
        self.client.post(f"{API}/auth/guest/")
        guest = User.objects.get(is_guest=True)
        self.client.get(f"{API}/me/")
        self.assertTrue(DailyActivity.objects.filter(user=guest).exists())
        self.client.post(f"{API}/auth/logout/")  # leaving guest mode erases the guest
        self.assertFalse(DailyActivity.objects.exists())


class FeedbackTests(UsageTestCase):
    def test_send_feedback(self):
        self.sign_in(self.user)
        r = self.client.post(
            f"{API}/feedback/",
            {"kind": "bug", "message": "The chart is empty", "page": "/reports"},
            format="json",
            HTTP_USER_AGENT="TestBrowser/1.0",
        )
        self.assertEqual(r.status_code, 201, r.content)
        item = Feedback.objects.get()
        self.assertEqual((item.user, item.kind, item.page, item.user_agent), (self.user, "bug", "/reports", "TestBrowser/1.0"))

    def test_feedback_needs_sign_in_and_a_message(self):
        self.assertEqual(self.client.post(f"{API}/feedback/", {"message": "hello"}, format="json").status_code, 401)
        self.sign_in(self.user)
        r = self.client.post(f"{API}/feedback/", {"kind": "idea", "message": ""}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("message", r.json())

    def test_feedback_is_deleted_with_the_account(self):
        Feedback.objects.create(user=self.user, message="Nice app")
        self.user.delete()
        self.assertFalse(Feedback.objects.exists())


class StatsTests(UsageTestCase):
    def test_only_the_owner_can_see_stats(self):
        self.assertEqual(self.client.get(f"{API}/stats/").status_code, 401)
        self.sign_in(self.user)
        self.assertEqual(self.client.get(f"{API}/stats/").status_code, 403)
        self.assertFalse(self.client.get(f"{API}/me/").json()["canViewStats"])
        self.sign_in(self.owner)
        self.assertEqual(self.client.get(f"{API}/stats/").status_code, 200)
        self.assertTrue(self.client.get(f"{API}/me/").json()["canViewStats"])

    def test_staff_can_see_stats(self):
        staff = make_user("staff@example.com", is_staff=True)
        self.sign_in(staff)
        self.assertEqual(self.client.get(f"{API}/stats/").status_code, 200)

    def test_stats_numbers(self):
        today = timezone.localdate()
        # Joined 10 days ago and came back today; another joined 10 days ago and never returned.
        old_joiner = make_user("returner@example.com")
        quitter = make_user("quitter@example.com")
        User.objects.filter(pk__in=[old_joiner.pk, quitter.pk]).update(date_joined=timezone.now() - timedelta(days=10))
        DailyActivity.objects.create(user=old_joiner, date=today)
        DailyActivity.objects.create(user=quitter, date=today - timedelta(days=10))
        Preferences.objects.filter(user=self.user).update(feature_budgets=True)
        Feedback.objects.create(user=self.user, kind="idea", message="Dark mode please")

        self.sign_in(self.owner)
        data = self.client.get(f"{API}/stats/").json()

        self.assertEqual(data["users"]["total"], 4)
        self.assertEqual(data["users"]["registered"], 4)
        self.assertEqual(data["users"]["newLast7"], 2)  # owner and user
        self.assertEqual(data["active"]["today"], 1)  # old_joiner (the owner is recorded after this response)
        self.assertEqual(data["active"]["last30"], 2)  # old_joiner and quitter
        self.assertEqual(data["returning"], {"cohort": 2, "returned": 1, "rate": 50})
        self.assertEqual(next(f for f in data["features"] if f["key"] == "budgets")["users"], 1)
        self.assertEqual(len(data["daily"]), 30)
        self.assertEqual(data["daily"][-1]["date"], today.isoformat())
        self.assertEqual(data["feedback"]["open"], 1)
        self.assertEqual(data["feedback"]["recent"][0]["sender"], "someone@example.com")

    def test_owner_resolves_feedback(self):
        item = Feedback.objects.create(user=self.user, message="Typo on the salary page")
        self.sign_in(self.user)
        self.assertEqual(self.client.patch(f"{API}/stats/feedback/{item.pk}/", {"resolved": True}, format="json").status_code, 403)
        self.sign_in(self.owner)
        r = self.client.patch(f"{API}/stats/feedback/{item.pk}/", {"resolved": True}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        item.refresh_from_db()
        self.assertTrue(item.resolved)
        self.assertEqual(item.message, "Typo on the salary page")  # only `resolved` can change
