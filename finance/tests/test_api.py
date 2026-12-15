"""End-to-end API behaviour, with "today" pinned to 10 Dec 2026."""

from datetime import date
from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from accounts.models import User
from finance.models import Transaction

TODAY = date(2026, 12, 10)
# Set-up on payday with nothing in the account: the whole salary is counted.
CYCLE_START = date(2026, 12, 1)
API = "/api/v1"


def rupees(n):
    return round(n * 100)


class ApiTestCase(TestCase):
    def setUp(self):
        patcher = mock.patch("finance.services.today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = APIClient()
        self.user = User.objects.create_user(email="asha@example.com", password="a-strong-pass-123", first_name="Asha")
        self.client.force_authenticate(self.user)

    def salary_body(self, salary=35000, day=1, components=None, **extra):
        return {
            "salaryDay": day,
            "employer": "Acme",
            "components": components or [{"name": "Basic salary", "kind": "earning", "amount": rupees(salary)}],
            **extra,
        }

    def setup_salary(
        self, salary=35000, day=1, anchor=CYCLE_START, balance=0, includes_payday=False, components=None, accounts=None
    ):
        """First-time set-up, done on ``anchor`` with ``balance`` in the account."""
        body = self.salary_body(
            salary,
            day,
            components,
            accounts=accounts or [{"name": "Main account", "kind": "bank", "balance": balance, "isSalaryAccount": True}],
            includesPayday=includes_payday,
        )
        with mock.patch("finance.services.today", return_value=anchor):
            return self.client.put(f"{API}/salary/", body, format="json")

    def edit_salary(self, salary=35000, day=1, components=None, **extra):
        return self.client.put(f"{API}/salary/", self.salary_body(salary, day, components, **extra), format="json")

    def add_commitment(self, name, amount, due, kind="bill", recurrence="monthly"):
        r = self.client.post(
            f"{API}/commitments/",
            {"name": name, "kind": kind, "amount": amount, "dueDate": due, "recurrence": recurrence},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        return r.json()["id"]

    def add_expense(self, amount, category="dining", day="2026-12-09", description="Dinner"):
        r = self.client.post(
            f"{API}/transactions/",
            {"type": "expense", "amount": amount, "categoryId": category, "description": description, "date": day},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        return r.json()

    def budget(self):
        r = self.client.get(f"{API}/dashboard/summary/")
        self.assertEqual(r.status_code, 200, r.json())
        return r.json()["budget"]


class AuthTests(TestCase):
    def test_register_login_logout_with_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        token = client.get(f"{API}/auth/csrf/").json()["csrfToken"]

        # Missing CSRF token is rejected even for anonymous sign-up.
        r = client.post(f"{API}/auth/register/", {"email": "x@example.com", "password": "pw"}, format="json")
        self.assertEqual(r.status_code, 403)

        r = client.post(
            f"{API}/auth/register/",
            {"firstName": "Ravi", "lastName": "", "email": "Ravi@Example.com", "password": "correct-horse-42"},
            format="json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(r.json()["user"]["email"], "ravi@example.com")
        token = r.json()["csrfToken"]

        self.assertEqual(client.get(f"{API}/me/").json()["firstName"], "Ravi")
        self.assertEqual(client.get(f"{API}/me/preferences/").json()["currency"], "INR")

        self.assertEqual(client.post(f"{API}/auth/logout/", HTTP_X_CSRFTOKEN=token).status_code, 204)
        r = client.get(f"{API}/me/")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["code"], "not_authenticated")

        token = client.get(f"{API}/auth/csrf/").json()["csrfToken"]
        bad = client.post(
            f"{API}/auth/login/", {"email": "ravi@example.com", "password": "nope"}, format="json", HTTP_X_CSRFTOKEN=token
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["code"], "invalid_credentials")
        ok = client.post(
            f"{API}/auth/login/", {"email": "RAVI@example.com", "password": "correct-horse-42"}, format="json", HTTP_X_CSRFTOKEN=token
        )
        self.assertEqual(ok.status_code, 200)

    def test_weak_password_and_duplicate_email(self):
        client = APIClient()
        r = client.post(f"{API}/auth/register/", {"firstName": "A", "email": "a@example.com", "password": "12345678"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("password", r.json())
        User.objects.create_user(email="b@example.com", password="x-strong-pass-1")
        r = client.post(f"{API}/auth/register/", {"firstName": "B", "email": "B@example.com", "password": "another-pass-77"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("email", r.json())

    def test_everything_requires_auth(self):
        client = APIClient()
        for path in ["/me/", "/transactions/", "/commitments/", "/dashboard/summary/", "/salary/", "/reports/overview/", "/categories/"]:
            self.assertEqual(client.get(API + path).status_code, 401, path)


class SalaryTests(ApiTestCase):
    def test_not_configured_until_setup(self):
        self.assertEqual(self.client.get(f"{API}/salary/").json(), {"configured": False})
        r = self.client.get(f"{API}/dashboard/summary/")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "salary_not_configured")

    def test_setup_records_salary_and_reproduces_reference_example(self):
        self.assertEqual(self.setup_salary().status_code, 201)
        for name, amount in [("Rent", 12000), ("EMI", 6000), ("SIP", 5000)]:
            self.add_commitment(name, rupees(amount), "2026-12-20")
        b = self.budget()
        self.assertEqual(b["income"], rupees(35000))
        self.assertEqual(b["totalCommitted"], rupees(23000))
        self.assertEqual(b["availableBalance"], rupees(12000))
        # 22 days left (10–31 Dec) → ₹12,000 / 22, rounded down
        self.assertEqual(b["daysRemaining"], 22)
        self.assertEqual(b["dailyAllowance"], rupees(12000) // 22)

    def test_salary_recorded_once_and_follows_edits(self):
        self.setup_salary()
        self.client.get(f"{API}/dashboard/summary/")
        self.client.get(f"{API}/transactions/")
        salaries = Transaction.objects.filter(user=self.user, source="salary")
        self.assertEqual(salaries.count(), 1)
        self.edit_salary(salary=40000)
        self.assertEqual(salaries.get().amount, rupees(40000))

    def test_changing_salary_day_does_not_double_count(self):
        self.setup_salary()
        self.edit_salary(day=5)
        self.assertEqual(Transaction.objects.filter(user=self.user, source="salary").count(), 1)
        self.assertEqual(self.budget()["income"], rupees(35000))

    def test_salary_category_cannot_be_added_manually(self):
        self.setup_salary()
        r = self.client.post(
            f"{API}/transactions/",
            {"type": "income", "amount": 100, "categoryId": "salary", "description": "x", "date": "2026-12-09"},
            format="json",
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("categoryId", r.json())


class BudgetFlowTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_salary()
        self.rent = self.add_commitment("Rent", rupees(12000), "2026-01-15", kind="rent")

    def test_expense_lowers_available_by_exact_amount(self):
        before = self.budget()
        self.add_expense(rupees(700))
        after = self.budget()
        self.assertEqual(after["availableBalance"], before["availableBalance"] - rupees(700))
        self.assertEqual(after["discretionarySpent"], rupees(700))

    def test_paying_commitment_keeps_available_and_links_payment(self):
        before = self.budget()
        r = self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "paid"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["status"], r.json()["dueDate"]), ("paid", "2026-12-15"))

        after = self.budget()
        self.assertEqual(after["availableBalance"], before["availableBalance"])
        self.assertEqual(after["reserved"], before["reserved"] - rupees(12000))
        self.assertEqual(after["actualBalance"], before["actualBalance"] - rupees(12000))

        payment = Transaction.objects.get(commitment_id=self.rent)
        self.assertEqual((payment.date, payment.source), (TODAY, "commitment"))

        # Paying twice is idempotent; un-paying removes the payment.
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "paid"}, format="json")
        self.assertEqual(Transaction.objects.filter(commitment_id=self.rent).count(), 1)
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "unpaid"}, format="json")
        self.assertFalse(Transaction.objects.filter(commitment_id=self.rent).exists())

    def test_commitment_list_and_upcoming(self):
        self.add_commitment("Insurance", rupees(1200), "2027-03-01", recurrence="once")  # not this cycle
        r = self.client.get(f"{API}/commitments/")
        self.assertEqual([c["name"] for c in r.json()["results"]], ["Rent"])
        bills = self.client.get(f"{API}/dashboard/summary/").json()["upcomingBills"]
        self.assertEqual([b["name"] for b in bills], ["Rent"])  # due in 5 days

    def test_previous_cycle_carries_into_opening_balance(self):
        self.add_expense(rupees(500), day="2026-12-01")
        with mock.patch("finance.services.today", return_value=date(2027, 1, 3)):
            b = self.budget()
        # Dec: 35,000 in − 500 spent (rent unpaid) = 34,500 carried into January.
        self.assertEqual(b["openingBalance"], rupees(34500))
        self.assertEqual(b["income"], rupees(35000))  # January salary recorded

    def test_transactions_filter_search_and_paginate(self):
        self.add_expense(rupees(600), category="transport", description="Petrol")
        self.add_expense(rupees(250), category="transport", description="Cab")
        self.add_expense(rupees(300), category="groceries", description="Veg")
        r = self.client.get(f"{API}/transactions/", {"type": "expense", "categoryId": "transport", "pageSize": 1})
        self.assertEqual((r.json()["count"], len(r.json()["results"]), r.json()["next"]), (2, 1, 2))
        r = self.client.get(f"{API}/transactions/", {"search": "petr"})
        self.assertEqual([t["description"] for t in r.json()["results"]], ["Petrol"])
        r = self.client.get(f"{API}/transactions/", {"ordering": "-amount", "type": "expense"})
        self.assertEqual(r.json()["results"][0]["amount"], rupees(600))

    def test_validation_errors(self):
        r = self.client.post(
            f"{API}/transactions/",
            {"type": "expense", "amount": 0, "categoryId": "freelance", "description": " ", "date": "2026-12-31"},
            format="json",
        )
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "validation_error")
        # (an empty description is fine: it becomes the category name)
        for field in ["amount", "date"]:
            self.assertIn(field, r.json())

    def test_reports(self):
        self.add_expense(rupees(1000), category="groceries")
        r = self.client.get(f"{API}/reports/overview/", {"months": 3})
        self.assertEqual(len(r.json()["monthly"]), 3)
        self.assertTrue(r.json()["monthly"][-1]["isCurrent"])
        self.assertEqual(r.json()["totals"], {"income": rupees(35000), "expenses": rupees(1000), "net": rupees(34000)})
        self.assertEqual(r.json()["categoryBreakdown"][0]["categoryId"], "groceries")


class IsolationTests(ApiTestCase):
    def test_users_cannot_see_or_change_each_others_data(self):
        self.setup_salary()
        rent = self.add_commitment("Rent", rupees(12000), "2026-12-15", kind="rent")
        self.add_expense(rupees(100))

        other = User.objects.create_user(email="other@example.com", password="other-pass-123")
        self.client.force_authenticate(other)
        self.setup_salary(salary=1)
        self.assertEqual(self.client.get(f"{API}/transactions/").json()["count"], 1)  # only own salary
        self.assertEqual(self.client.get(f"{API}/commitments/").json()["count"], 0)
        self.assertEqual(self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid"}, format="json").status_code, 404)
