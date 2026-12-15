"""Guest mode: try the app without an account, then keep everything when signing up."""

from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import GUEST_EMAIL_DOMAIN, User
from finance.models import Account, Transaction

API = "/api/v1"
PASSWORD = "a-strong-pass-123"


class GuestTestCase(TestCase):
    def setUp(self):
        cache.clear()  # throttle counters
        self.client = APIClient()

    def start_guest(self):
        r = self.client.post(f"{API}/auth/guest/")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["user"]

    def set_up_salary(self):
        r = self.client.put(
            f"{API}/salary/",
            {
                "salaryDay": 1,
                "components": [{"name": "Basic salary", "kind": "earning", "amount": 3000000}],
                "accounts": [
                    {"name": "SBI", "kind": "bank", "balance": 800000, "isSalaryAccount": True},
                    {"name": "Cash", "kind": "cash", "balance": 50000, "isSalaryAccount": False},
                ],
            },
            format="json",
        )
        self.assertIn(r.status_code, (200, 201), r.content)

    def add_expense(self):
        category = self.client.get(f"{API}/categories/").json()
        category = next(c for c in (category["results"] if isinstance(category, dict) else category) if c["type"] == "expense")
        r = self.client.post(
            f"{API}/transactions/",
            {
                "type": "expense",
                "amount": 100000,
                "categoryId": category["id"],
                "description": "Fuel",
                "date": timezone.localdate().isoformat(),
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)

    def register(self, email="asha@example.com", **extra):
        return self.client.post(
            f"{API}/auth/register/",
            {"firstName": "Asha", "lastName": "", "email": email, "password": PASSWORD, **extra},
            format="json",
        )


class GuestModeTests(GuestTestCase):
    def test_guest_can_use_the_app(self):
        user = self.start_guest()
        self.assertTrue(user["isGuest"])
        self.assertEqual(user["email"], "")  # placeholder address is never shown
        me = self.client.get(f"{API}/me/").json()
        self.assertTrue(me["isGuest"])
        self.set_up_salary()
        self.add_expense()
        self.assertEqual(self.client.get(f"{API}/accounts/").json()["total"], 750000)
        guest = User.objects.get(pk=user["id"])
        self.assertTrue(guest.email.endswith("@" + GUEST_EMAIL_DOMAIN))
        self.assertFalse(guest.has_usable_password())

    def test_starting_again_keeps_the_same_guest(self):
        first = self.start_guest()
        second = self.start_guest()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(User.objects.filter(is_guest=True).count(), 1)

    def test_guest_session_lasts_longer_than_normal(self):
        self.start_guest()
        self.assertGreater(self.client.session.get_expiry_age(), 60 * 60 * 24 * 30)

    def test_guest_cannot_sign_in_with_placeholder_email(self):
        user = self.start_guest()
        email = User.objects.get(pk=user["id"]).email
        other = APIClient()
        r = other.post(f"{API}/auth/login/", {"email": email, "password": ""}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_guest_cannot_set_email_without_an_account(self):
        self.start_guest()
        r = self.client.patch(f"{API}/me/", {"firstName": "Asha", "email": "asha@example.com"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("email", r.json())


class GuestSignUpTests(GuestTestCase):
    def test_sign_up_keeps_all_guest_data(self):
        guest_id = self.start_guest()["id"]
        self.set_up_salary()
        self.add_expense()

        r = self.register()
        self.assertEqual(r.status_code, 201, r.content)
        user = r.json()["user"]
        self.assertEqual(user["id"], guest_id)  # same user: nothing copied, nothing lost
        self.assertFalse(user["isGuest"])
        self.assertEqual(user["email"], "asha@example.com")
        self.assertEqual(Account.objects.filter(user_id=guest_id).count(), 2)
        self.assertTrue(Transaction.objects.filter(user_id=guest_id, description="Fuel").exists())

        # Signs out and back in with the new password: the data is there.
        self.client.post(f"{API}/auth/logout/")
        self.assertTrue(User.objects.filter(pk=guest_id).exists())
        r = self.client.post(f"{API}/auth/login/", {"email": "asha@example.com", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get(f"{API}/accounts/").json()["total"], 750000)

    def test_sign_up_validates_like_normal(self):
        User.objects.create_user(email="taken@example.com", password=PASSWORD)
        self.start_guest()
        r = self.register(email="taken@example.com")
        self.assertEqual(r.status_code, 400)
        self.assertIn("email", r.json())
        r = self.register(password="12345678")
        self.assertEqual(r.status_code, 400)
        self.assertTrue(User.objects.get(is_guest=True))  # still a guest, data untouched

    def test_cannot_register_with_a_guest_address(self):
        r = self.register(email=f"x@{GUEST_EMAIL_DOMAIN}")
        self.assertEqual(r.status_code, 400)


class LeavingGuestModeTests(GuestTestCase):
    def test_sign_out_erases_guest_data(self):
        guest_id = self.start_guest()["id"]
        self.set_up_salary()
        self.add_expense()
        self.assertEqual(self.client.post(f"{API}/auth/logout/").status_code, 204)
        self.assertFalse(User.objects.filter(pk=guest_id).exists())
        self.assertFalse(Account.objects.filter(user_id=guest_id).exists())

    def test_signing_in_to_an_account_discards_the_guest(self):
        real = User.objects.create_user(email="asha@example.com", password=PASSWORD)
        guest_id = self.start_guest()["id"]
        r = self.client.post(f"{API}/auth/login/", {"email": "asha@example.com", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["user"]["id"], real.id)
        self.assertFalse(User.objects.filter(pk=guest_id).exists())

    def test_failed_sign_in_keeps_the_guest(self):
        guest_id = self.start_guest()["id"]
        r = self.client.post(f"{API}/auth/login/", {"email": "nobody@example.com", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertTrue(User.objects.filter(pk=guest_id).exists())
        self.assertTrue(self.client.get(f"{API}/me/").json()["isGuest"])


class StaleGuestCleanupTests(GuestTestCase):
    def test_deletes_only_idle_guests(self):
        old = User.objects.create_guest()
        fresh = User.objects.create_guest()
        real = User.objects.create_user(email="asha@example.com", password=PASSWORD)
        long_ago = timezone.now() - timedelta(days=200)
        User.objects.filter(pk__in=[old.pk, real.pk]).update(last_login=long_ago, date_joined=long_ago)
        User.objects.filter(pk=fresh.pk).update(last_login=timezone.now())

        out = StringIO()
        call_command("delete_stale_guests", "--dry-run", stdout=out)
        self.assertIn("1 guest", out.getvalue())
        self.assertTrue(User.objects.filter(pk=old.pk).exists())

        call_command("delete_stale_guests", stdout=StringIO())
        self.assertFalse(User.objects.filter(pk=old.pk).exists())
        self.assertTrue(User.objects.filter(pk=fresh.pk).exists())
        self.assertTrue(User.objects.filter(pk=real.pk).exists())

    def test_using_the_app_keeps_a_guest_fresh(self):
        guest_id = self.start_guest()["id"]
        User.objects.filter(pk=guest_id).update(last_login=timezone.now() - timedelta(days=200))
        self.client.get(f"{API}/me/")
        self.assertGreater(User.objects.get(pk=guest_id).last_login, timezone.now() - timedelta(minutes=1))


class GuestThrottleTests(GuestTestCase):
    def test_guest_creation_is_rate_limited(self):
        with mock.patch("rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES", {"guest": "2/hour", "auth": "10/min"}):
            codes = [APIClient().post(f"{API}/auth/guest/").status_code for _ in range(3)]
        self.assertEqual(codes, [201, 201, 429])


class GuestMergeTests(GuestTestCase):
    """Signing in to an existing account from guest mode and choosing to add the guest data."""

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate().isoformat()
        self.real = User.objects.create_user(email="asha@example.com", password=PASSWORD, first_name="Asha")
        owner = APIClient()
        owner.force_authenticate(self.real)
        self.put_salary(owner, [("SBI", "bank", 1000000, True), ("Cash", "cash", 100000, False)])
        self.add_bill(owner, "Rent")

    def put_salary(self, client, accounts):
        r = client.put(
            f"{API}/salary/",
            {
                "salaryDay": 1,
                "components": [{"name": "Basic salary", "kind": "earning", "amount": 3000000}],
                "accounts": [{"name": n, "kind": k, "balance": b, "isSalaryAccount": s} for n, k, b, s in accounts],
            },
            format="json",
        )
        self.assertIn(r.status_code, (200, 201), r.content)

    def add_bill(self, client, name):
        r = client.post(
            f"{API}/commitments/",
            {"name": name, "kind": "bill", "amount": 500000, "dueDate": self.today, "recurrence": "monthly"},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]

    def account_id(self, name):
        return next(a["id"] for a in self.client.get(f"{API}/accounts/").json()["results"] if a["name"] == name)

    def sign_in(self, guest_data):
        body = {"email": "asha@example.com", "password": PASSWORD}
        if guest_data:
            body["guestData"] = guest_data
        return self.client.post(f"{API}/auth/login/", body, format="json")

    def balances(self, client):
        return {a["name"]: a["balance"] for a in client.get(f"{API}/accounts/").json()["results"]}

    def build_guest(self):
        guest_id = self.start_guest()["id"]
        self.client.patch(f"{API}/me/preferences/", {"features": {"lending": True}}, format="json")
        self.put_salary(self.client, [("sbi", "bank", 800000, True), ("Paytm", "wallet", 30000, False)])
        self.add_expense()  # ₹1,000 from the salary account ("sbi")
        rent = self.add_bill(self.client, "rent")
        r = self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid", "paidOn": self.today}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.add_bill(self.client, "Netflix")
        r = self.client.post(
            f"{API}/lending/",
            {"direction": "lent", "person": "Ravi", "amount": 20000, "date": self.today, "accountId": self.account_id("Paytm")},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        return guest_id

    def test_merge_adds_guest_data_without_double_counting(self):
        guest_id = self.build_guest()
        r = self.sign_in("merge")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["user"]["id"], self.real.id)
        self.assertEqual(r.json()["merged"]["accountsCombined"], 1)
        self.assertEqual(r.json()["merged"]["accountsAdded"], 1)
        self.assertFalse(User.objects.filter(pk=guest_id).exists())

        # "sbi" joined the existing SBI (its ₹8,000 opening is not added); Paytm is new.
        self.assertEqual(
            self.balances(self.client),
            {"SBI": 1000000 - 100000 - 500000, "Cash": 100000, "Paytm": 30000 - 20000},
        )
        self.assertTrue(Transaction.objects.filter(user=self.real, description="Fuel").exists())

        # Rent was already a bill: no duplicate, and the guest's payment counts for it.
        bills = self.client.get(f"{API}/commitments/").json()
        bills = bills["results"] if isinstance(bills, dict) else bills
        names = sorted(b["name"] for b in bills)
        self.assertEqual(names, ["Netflix", "Rent"])
        self.assertEqual(next(b for b in bills if b["name"] == "Rent")["status"], "paid")

        lending = self.client.get(f"{API}/lending/").json()["results"]
        self.assertEqual([x["person"] for x in lending], ["Ravi"])
        self.assertTrue(self.client.get(f"{API}/me/preferences/").json()["features"]["lending"])

    def test_already_paid_bill_is_not_paid_twice(self):
        owner = APIClient()
        owner.force_authenticate(self.real)
        rent = next(c for c in owner.get(f"{API}/commitments/").json()["results"] if c["name"] == "Rent")
        owner.patch(f"{API}/commitments/{rent['id']}/", {"status": "paid", "paidOn": self.today}, format="json")
        self.build_guest()
        self.sign_in("merge")
        self.assertEqual(Transaction.objects.filter(user=self.real, commitment__name__iexact="rent").count(), 1)
        self.assertEqual(self.balances(self.client)["SBI"], 1000000 - 500000 - 100000)

    def test_discard_choice_erases_guest_data(self):
        guest_id = self.build_guest()
        r = self.sign_in("discard")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["merged"])
        self.assertFalse(User.objects.filter(pk=guest_id).exists())
        self.assertEqual(self.balances(self.client), {"SBI": 1000000, "Cash": 100000})

    def test_salary_records_are_not_duplicated(self):
        guest_id = self.build_guest()
        guest = User.objects.get(pk=guest_id)
        Transaction.objects.create(
            user=guest, type="income", amount=3000000, description="Salary", date=self.today, source=Transaction.Source.SALARY
        )
        self.sign_in("merge")
        self.assertFalse(Transaction.objects.filter(user=self.real, source=Transaction.Source.SALARY, amount=3000000, date=self.today).exists())

    def test_guest_set_up_moves_to_account_without_one(self):
        fresh = User.objects.create_user(email="new@example.com", password=PASSWORD)
        self.build_guest()
        r = self.client.post(f"{API}/auth/login/", {"email": "new@example.com", "password": PASSWORD, "guestData": "merge"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(self.client.get(f"{API}/salary/").json()["configured"])
        self.assertEqual(sorted(self.balances(self.client)), ["Paytm", "sbi"])
        self.assertEqual(Account.objects.get(user=fresh, name="sbi").pk, fresh.salary_profile.salary_account_id)

    def test_wrong_password_merges_nothing(self):
        guest_id = self.build_guest()
        r = self.client.post(f"{API}/auth/login/", {"email": "asha@example.com", "password": "nope", "guestData": "merge"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertTrue(User.objects.filter(pk=guest_id).exists())
        self.assertEqual(Account.objects.filter(user=self.real).count(), 2)


class MergeNewFeaturesTests(TestCase):
    """Repeating rules, the payday split and shared people move with a guest's data."""

    def test_moves_and_combines(self):
        from finance.merge import merge_guest_into
        from finance.models import Category, PaySplitPart, RecurringRule, SharedPerson
        from datetime import date

        user = User.objects.create_user(email="merge-new@example.test", password="x-strong-pass-123")
        guest = User.objects.create_guest()
        SharedPerson.objects.create(user=user, name="Rahul")
        SharedPerson.objects.create(user=guest, name="rahul")
        SharedPerson.objects.create(user=guest, name="Anu")
        PaySplitPart.objects.create(user=guest, name="Needs", percent=100, kind="spend")
        RecurringRule.objects.create(
            user=guest, type="income", amount=100, category=Category.objects.get(pk="bonus"), description="x", next_date=date(2027, 1, 1)
        )
        merge_guest_into(guest, user)
        self.assertEqual(sorted(SharedPerson.objects.filter(user=user).values_list("name", flat=True)), ["Anu", "Rahul"])
        self.assertEqual(PaySplitPart.objects.filter(user=user).count(), 1)
        self.assertEqual(RecurringRule.objects.filter(user=user).count(), 1)
