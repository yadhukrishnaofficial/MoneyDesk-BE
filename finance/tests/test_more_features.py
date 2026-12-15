"""Repeating entries, payday split, shared expenses and deleting an account ("today" = Thu 10 Dec 2026)."""

from datetime import date
from unittest import mock

from accounts.models import Preferences, User
from finance import recurring
from finance.models import RecurringRule, Transaction

from .test_accounts import AccountsTestCase
from .test_api import API, ApiTestCase, rupees


def turn_on(user, *features):
    Preferences.objects.get_or_create(user=user)
    Preferences.objects.filter(user=user).update(**{f"feature_{f}": True for f in features})


class RecurringTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_salary()
        turn_on(self.user, "recurring")

    def add_rule(self, **extra):
        body = {"type": "income", "amount": rupees(5000), "categoryId": "freelance", "frequency": "monthly", "startDate": "2026-12-05", **extra}
        r = self.client.post(f"{API}/recurring/", body, format="json")
        self.assertEqual(r.status_code, 201, r.json())
        return r.json()

    def test_past_first_date_is_added_at_once_and_moves_on(self):
        rule = self.add_rule()
        self.assertEqual(rule["nextDate"], "2027-01-05")
        self.assertEqual(rule["description"], "Freelance")
        txn = Transaction.objects.get(recurring_rule_id=rule["id"])
        self.assertEqual((txn.date, txn.source, txn.amount), (date(2026, 12, 5), "recurring", rupees(5000)))
        self.assertEqual(self.budget()["income"], rupees(35000 + 5000))

    def test_catches_up_later_and_never_twice(self):
        rule = self.add_rule(type="expense", categoryId="savings", startDate="2026-12-10", frequency="weekly", amount=rupees(500))
        with mock.patch("finance.services.today", return_value=date(2026, 12, 25)):
            self.client.get(f"{API}/dashboard/summary/")
            self.client.get(f"{API}/transactions/")
        dates = sorted(Transaction.objects.filter(recurring_rule_id=rule["id"]).values_list("date", flat=True))
        self.assertEqual(dates, [date(2026, 12, 10), date(2026, 12, 17), date(2026, 12, 24)])

    def test_month_end_days(self):
        rule = RecurringRule(frequency="monthly", day_of_month=31)
        self.assertEqual(recurring.following(rule, date(2027, 1, 31)), date(2027, 2, 28))
        self.assertEqual(recurring.following(rule, date(2027, 2, 28)), date(2027, 3, 31))

    def test_paused_or_switched_off_rules_add_nothing(self):
        rule = self.add_rule(startDate="2026-12-10")
        self.client.patch(f"{API}/recurring/{rule['id']}/", {"isActive": False}, format="json")
        with mock.patch("finance.services.today", return_value=date(2027, 2, 15)):
            self.client.get(f"{API}/transactions/")
        self.assertEqual(Transaction.objects.filter(recurring_rule_id=rule["id"]).count(), 1)
        self.client.patch(f"{API}/recurring/{rule['id']}/", {"isActive": True}, format="json")
        Preferences.objects.filter(user=self.user).update(feature_recurring=False)
        with mock.patch("finance.services.today", return_value=date(2027, 2, 15)):
            self.client.get(f"{API}/transactions/")
        self.assertEqual(Transaction.objects.filter(recurring_rule_id=rule["id"]).count(), 1)

    def test_validation(self):
        r = self.client.post(f"{API}/recurring/", {"type": "income", "amount": 100, "categoryId": "dining", "startDate": "2026-12-05"}, format="json")
        self.assertIn("categoryId", r.json())
        r = self.client.post(f"{API}/recurring/", {"type": "income", "amount": 100, "categoryId": "bonus", "startDate": "2026-11-01"}, format="json")
        self.assertIn("startDate", r.json())


class PaySplitTests(ApiTestCase):
    PARTS = [
        {"name": "Needs", "percent": 50, "kind": "spend", "categoryIds": ["groceries", "housing"]},
        {"name": "Wants", "percent": 30, "kind": "spend", "categoryIds": ["dining"]},
        {"name": "Savings", "percent": 20, "kind": "save"},
    ]

    def setUp(self):
        super().setUp()
        self.setup_salary(30000)

    def test_split_and_spending_per_part(self):
        r = self.client.put(f"{API}/pay-split/", {"parts": self.PARTS}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.add_expense(rupees(1200), category="dining")
        self.add_expense(rupees(300), category="transport")
        data = self.client.get(f"{API}/pay-split/").json()
        parts = {p["name"]: p for p in data["parts"]}
        self.assertEqual(parts["Needs"]["amount"], rupees(15000))
        self.assertEqual((parts["Wants"]["spent"], parts["Wants"]["left"]), (rupees(1200), rupees(7800)))
        self.assertEqual(parts["Savings"]["amount"], rupees(6000))
        self.assertEqual(data["unassignedSpent"], rupees(300))

    def test_save_parts_set_money_aside_only_when_on(self):
        self.client.put(f"{API}/pay-split/", {"parts": self.PARTS}, format="json")
        self.assertEqual(self.budget()["savedFirst"], 0)
        turn_on(self.user, "payday_split")
        self.assertEqual(self.budget()["savedFirst"], rupees(6000))

    def test_validation(self):
        bad = [{**self.PARTS[0], "percent": 60}, self.PARTS[1], self.PARTS[2]]
        self.assertIn("parts", self.client.put(f"{API}/pay-split/", {"parts": bad}, format="json").json())
        twice = [self.PARTS[0], {**self.PARTS[1], "categoryIds": ["groceries"]}, self.PARTS[2]]
        self.assertIn("parts", self.client.put(f"{API}/pay-split/", {"parts": twice}, format="json").json())


class SharedTests(AccountsTestCase):
    def person(self, name):
        r = self.client.post(f"{API}/shared/people/", {"name": name}, format="json")
        self.assertEqual(r.status_code, 201, r.json())
        return r.json()["id"]

    def overview(self):
        return self.client.get(f"{API}/shared/").json()

    def test_you_paid_dinner_for_three(self):
        rahul, anu = self.person("Rahul"), self.person("Anu")
        before = self.budget()
        r = self.client.post(
            f"{API}/shared/expenses/",
            {
                "description": "Dinner",
                "amount": rupees(900),
                "date": "2026-12-10",
                "categoryId": "dining",
                "accountId": self.cash,
                "shares": [{"personId": None, "amount": rupees(300)}, {"personId": rahul, "amount": rupees(300)}, {"personId": anu, "amount": rupees(300)}],
            },
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(self.balance(self.cash), rupees(500 - 900))
        after = self.budget()
        self.assertEqual(after["discretionarySpent"] - before["discretionarySpent"], rupees(300))  # only my share is spending
        self.assertEqual(self.overview()["totals"], {"owedToMe": rupees(600), "iOwe": 0})
        self.assert_totals_match()

        # Rahul pays back into cash: balance clears and the money comes in.
        self.client.post(f"{API}/shared/settlements/", {"personId": rahul, "direction": "they_paid", "amount": rupees(300), "date": "2026-12-10", "accountId": self.cash}, format="json")
        people = {p["name"]: p["balance"] for p in self.overview()["people"]}
        self.assertEqual(people, {"Anu": rupees(300), "Rahul": 0})
        self.assertEqual(self.balance(self.cash), rupees(500 - 900 + 300))

        # Deleting the expense undoes its money movements; the transactions are locked meanwhile.
        expense = self.overview()["expenses"][0]
        locked = Transaction.objects.filter(shared_expense_id=expense["id"]).first()
        self.assertEqual(self.client.delete(f"{API}/transactions/{locked.id}/").status_code, 400)
        self.client.delete(f"{API}/shared/expenses/{expense['id']}/")
        self.assertEqual(self.balance(self.cash), rupees(500 + 300))

    def test_someone_else_paid(self):
        rahul = self.person("Rahul")
        r = self.client.post(
            f"{API}/shared/expenses/",
            {"description": "Rent", "amount": rupees(10000), "date": "2026-12-05", "paidById": rahul,
             "shares": [{"personId": None, "amount": rupees(5000)}, {"personId": rahul, "amount": rupees(5000)}]},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(self.overview()["totals"]["iOwe"], rupees(5000))
        self.assertFalse(Transaction.objects.filter(source="shared").exists())  # no money moved yet
        self.client.post(f"{API}/shared/settlements/", {"personId": rahul, "direction": "i_paid", "amount": rupees(5000), "date": "2026-12-10"}, format="json")
        self.assertEqual(self.overview()["totals"], {"owedToMe": 0, "iOwe": 0})
        self.assertEqual(Transaction.objects.get(source="shared").type, "expense")
        # Someone with records can't be removed.
        self.assertEqual(self.client.delete(f"{API}/shared/people/{rahul}/").status_code, 400)

    def test_validation(self):
        rahul = self.person("Rahul")
        self.assertEqual(self.client.post(f"{API}/shared/people/", {"name": "rahul"}, format="json").status_code, 400)
        r = self.client.post(
            f"{API}/shared/expenses/",
            {"description": "Taxi", "amount": rupees(300), "date": "2026-12-10", "shares": [{"personId": None, "amount": rupees(100)}, {"personId": rahul, "amount": rupees(100)}]},
            format="json",
        )
        self.assertIn("shares", r.json())
        r = self.client.post(
            f"{API}/shared/expenses/",
            {"description": "Taxi", "amount": rupees(300), "date": "2026-12-10", "shares": [{"personId": None, "amount": rupees(300)}]},
            format="json",
        )
        self.assertIn("shares", r.json())


class DeleteAccountTests(ApiTestCase):
    def test_wrong_password_keeps_everything(self):
        self.setup_salary()
        r = self.client.post(f"{API}/auth/delete-account/", {"password": "nope"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())

    def test_deletes_user_and_data(self):
        self.setup_salary()
        self.add_expense(rupees(100))
        r = self.client.post(f"{API}/auth/delete-account/", {"password": "a-strong-pass-123"}, format="json")
        self.assertEqual(r.status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(Transaction.objects.filter(user_id=self.user.pk).exists())
