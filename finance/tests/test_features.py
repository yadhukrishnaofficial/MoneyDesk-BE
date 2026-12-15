"""Salary breakdown, starting balance, bill editing, save-first, insights and planner tools."""

from datetime import date
from unittest import mock

from accounts.models import User
from finance.models import Transaction

from .test_api import API, TODAY, ApiTestCase, rupees


def earning(name, amount):
    return {"name": name, "kind": "earning", "amount": rupees(amount)}


def deduction(name, amount):
    return {"name": name, "kind": "deduction", "amount": rupees(amount)}


class SalaryBreakdownTests(ApiTestCase):
    def test_take_home_is_earnings_minus_deductions(self):
        r = self.setup_salary(components=[earning("Basic", 25000), earning("HRA", 3500), deduction("PF", 1800)])
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(r.json()["monthlySalary"], rupees(26700))
        self.assertEqual(self.budget()["income"], rupees(26700))
        salary = self.client.get(f"{API}/salary/").json()
        self.assertEqual([c["name"] for c in salary["components"]], ["Basic", "HRA", "PF"])

    def test_invalid_breakdowns(self):
        r = self.setup_salary(components=[deduction("PF", 100)])
        self.assertIn("components", r.json())
        r = self.setup_salary(components=[earning("Basic", 1000), deduction("PF", 1000)])
        self.assertIn("components", r.json())

    def test_editing_breakdown_updates_this_months_salary(self):
        self.setup_salary()
        self.edit_salary(components=[earning("Basic", 35000), earning("HRA", 5000)])
        self.assertEqual(self.budget()["income"], rupees(40000))

    def test_balance_required_on_first_setup(self):
        r = self.client.put(f"{API}/salary/", self.salary_body(), format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("accounts", r.json())


class StartingBalanceTests(ApiTestCase):
    def test_mid_month_start_uses_current_balance_not_salary(self):
        self.setup_salary(anchor=TODAY, balance=rupees(8000))
        b = self.budget()
        self.assertEqual((b["income"], b["actualBalance"], b["availableBalance"]), (0, rupees(8000), rupees(8000)))
        self.assertEqual(b["dailyAllowance"], rupees(8000) // 22)
        self.assertFalse(Transaction.objects.filter(source="salary").exists())

        # Next salary day is recorded and counted on top of what was left.
        with mock.patch("finance.services.today", return_value=date(2027, 1, 3)):
            b = self.budget()
        self.assertEqual((b["openingBalance"], b["income"]), (rupees(8000), rupees(35000)))

    def test_salary_day_start_with_or_without_todays_salary(self):
        self.setup_salary(anchor=date(2026, 12, 1), balance=rupees(40000), includes_payday=True)
        self.assertEqual(self.budget()["actualBalance"], rupees(40000))

        other = User.objects.create_user(email="b@example.com", password="x-strong-pass-1")
        self.client.force_authenticate(other)
        self.setup_salary(anchor=date(2026, 12, 1), balance=rupees(40000), includes_payday=False)
        self.assertEqual(self.budget()["actualBalance"], rupees(75000))

    def test_transactions_before_start_are_rejected(self):
        self.setup_salary(anchor=TODAY, balance=rupees(8000))
        r = self.client.post(
            f"{API}/transactions/",
            {"type": "expense", "amount": 100, "categoryId": "dining", "description": "Old", "date": "2026-12-05"},
            format="json",
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("before you started tracking", r.json()["date"][0])

    def test_bill_paid_before_joining_does_not_reduce_balance_again(self):
        self.setup_salary(anchor=TODAY, balance=rupees(20000))
        rent = self.add_commitment("Rent", rupees(12000), "2026-12-05", kind="rent")
        self.assertEqual(self.budget()["availableBalance"], rupees(8000))  # reserved until marked
        occurrence = self.client.get(f"{API}/commitments/").json()["results"][0]
        self.assertEqual((occurrence["dueDate"], occurrence["status"]), ("2026-12-05", "unpaid"))

        r = self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid", "paidOn": "2026-12-05"}, format="json")
        self.assertEqual((r.json()["status"], r.json()["paymentCounted"]), ("paid", False))
        b = self.budget()
        self.assertEqual((b["actualBalance"], b["reserved"], b["availableBalance"]), (rupees(20000), 0, rupees(20000)))

        # Paid today instead: it comes out of the balance.
        self.client.patch(f"{API}/commitments/{rent}/", {"status": "unpaid"}, format="json")
        self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid"}, format="json")
        b = self.budget()
        self.assertEqual((b["actualBalance"], b["availableBalance"]), (rupees(8000), rupees(8000)))

    def test_future_payment_date_rejected(self):
        self.setup_salary()
        rent = self.add_commitment("Rent", rupees(100), "2026-12-15", kind="rent")
        r = self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid", "paidOn": "2026-12-20"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_resetting_balance_later(self):
        self.setup_salary()
        self.add_expense(rupees(1000), day="2026-12-10")
        account = self.client.get(f"{API}/accounts/").json()["results"][0]["id"]
        r = self.client.put(f"{API}/accounts/{account}/balance/", {"balance": rupees(5000)}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(self.budget()["actualBalance"], rupees(5000))  # a correction makes it match
        self.add_expense(rupees(200), day="2026-12-10")
        self.assertEqual(self.budget()["actualBalance"], rupees(4800))


class CommitmentEditTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_salary()
        self.rent = self.add_commitment("Rent", rupees(12000), "2026-01-15", kind="rent")

    def test_edit_fields(self):
        r = self.client.patch(
            f"{API}/commitments/{self.rent}/", {"name": "House rent", "amount": rupees(13000), "kind": "bill"}, format="json"
        )
        self.assertEqual(r.status_code, 200, r.json())
        body = r.json()
        self.assertEqual((body["name"], body["amount"], body["categoryId"]), ("House rent", rupees(13000), "utilities"))
        self.assertEqual(self.budget()["reserved"], rupees(13000))

    def test_paid_amount_kept_after_edit(self):
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "paid"}, format="json")
        r = self.client.patch(f"{API}/commitments/{self.rent}/", {"amount": rupees(15000)}, format="json")
        self.assertEqual(r.json()["amount"], rupees(12000))

    def test_validation(self):
        r = self.client.patch(f"{API}/commitments/{self.rent}/", {"amount": 0, "name": " "}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("amount", r.json())
        self.assertIn("name", r.json())

    def test_stop(self):
        self.assertEqual(self.client.delete(f"{API}/commitments/{self.rent}/").status_code, 204)
        self.assertEqual(self.client.get(f"{API}/commitments/").json()["count"], 0)
        self.assertEqual(self.budget()["reserved"], 0)

    def status_of(self, commitment_id):
        items = self.client.get(f"{API}/commitments/").json()["results"]
        return next(i["status"] for i in items if i["id"] == commitment_id)

    def test_skip_this_month(self):
        before = self.budget()
        r = self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "skipped"}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertEqual(r.json()["status"], "skipped")
        after = self.budget()
        self.assertEqual(after["reserved"], 0)
        self.assertEqual(after["totalCommitted"], 0)
        self.assertEqual(after["availableBalance"], before["availableBalance"] + rupees(12000))
        self.assertEqual(after["actualBalance"], before["actualBalance"])  # no money moved
        self.assertFalse(Transaction.objects.filter(commitment_id=self.rent).exists())
        self.assertEqual(self.client.get(f"{API}/dashboard/summary/").json()["upcomingBills"], [])

    def test_undo_skip_and_pay_after_skip(self):
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "skipped"}, format="json")
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "unpaid"}, format="json")
        self.assertEqual(self.status_of(self.rent), "unpaid")
        self.assertEqual(self.budget()["reserved"], rupees(12000))

        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "skipped"}, format="json")
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "paid"}, format="json")
        self.assertEqual(self.status_of(self.rent), "paid")
        self.assertEqual(self.budget()["paidCommitments"], rupees(12000))

    def test_cannot_skip_a_paid_bill(self):
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "paid"}, format="json")
        r = self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "skipped"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.status_of(self.rent), "paid")

    def test_skip_applies_to_one_month_only(self):
        self.client.patch(f"{API}/commitments/{self.rent}/", {"status": "skipped"}, format="json")
        with mock.patch("finance.services.today", return_value=date(2027, 1, 5)):
            self.assertEqual(self.status_of(self.rent), "unpaid")
            self.assertEqual(self.budget()["reserved"], rupees(12000))  # not doubled


class SaveFirstAndInsightsTests(ApiTestCase):
    def test_save_first_only_when_enabled(self):
        self.setup_salary()
        self.edit_salary(saveFirstPercent=20)
        self.assertEqual(self.budget()["savedFirst"], 0)

        self.client.patch(f"{API}/me/preferences/", {"features": {"saveFirst": True}}, format="json")
        b = self.budget()
        self.assertEqual((b["savedFirst"], b["availableBalance"]), (rupees(7000), rupees(28000)))
        self.assertEqual(b["actualBalance"], rupees(35000))  # still in the account

    def test_insights(self):
        self.setup_salary()
        self.add_expense(rupees(900), day="2026-12-04")
        insights = self.client.get(f"{API}/dashboard/summary/").json()["insights"]
        self.assertEqual(insights["spentToday"], 0)
        self.assertEqual(insights["noSpendStreak"], 6)  # 5–10 Dec
        # ₹900 over 10 days → ₹90/day for the 21 days after today.
        self.assertEqual(insights["paydayForecast"], rupees(35000 - 900) - rupees(90) * 21)

        self.add_expense(rupees(50), day="2026-12-10")
        insights = self.client.get(f"{API}/dashboard/summary/").json()["insights"]
        self.assertEqual((insights["spentToday"], insights["noSpendStreak"]), (rupees(50), 0))


class FeaturePreferencesTests(ApiTestCase):
    def test_features_default_off_and_toggle(self):
        prefs = self.client.get(f"{API}/me/preferences/").json()
        self.assertEqual(
            set(prefs["features"]),
            {"saveFirst", "budgets", "goals", "netWorth", "lending", "insights", "paydaySplit", "recurring", "shared"},
        )
        self.assertFalse(any(prefs["features"].values()))
        r = self.client.patch(f"{API}/me/preferences/", {"features": {"goals": True, "netWorth": True}}, format="json")
        self.assertEqual(r.status_code, 200, r.json())
        self.assertTrue(r.json()["features"]["goals"])
        self.assertFalse(r.json()["features"]["budgets"])


class PlannerToolTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        self.setup_salary()

    def test_category_budgets(self):
        r = self.client.post(f"{API}/budgets/", {"categoryId": "dining", "monthlyLimit": rupees(1000)}, format="json")
        self.assertEqual(r.status_code, 201, r.json())
        bid = r.json()["id"]
        self.add_expense(rupees(850))
        row = self.client.get(f"{API}/budgets/").json()[0]
        self.assertEqual((row["spent"], row["status"], row["name"]), (rupees(850), "warning", "Food & dining"))
        self.add_expense(rupees(300))
        self.assertEqual(self.client.get(f"{API}/budgets/").json()[0]["status"], "over")

        dup = self.client.post(f"{API}/budgets/", {"categoryId": "dining", "monthlyLimit": 100}, format="json")
        self.assertEqual(dup.status_code, 400)
        bad = self.client.post(f"{API}/budgets/", {"categoryId": "salary", "monthlyLimit": 100}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.patch(f"{API}/budgets/{bid}/", {"monthlyLimit": rupees(2000)}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(f"{API}/budgets/{bid}/").status_code, 204)

    def test_goals(self):
        r = self.client.post(f"{API}/goals/", {"name": "Bike", "targetAmount": rupees(80000)}, format="json")
        gid = r.json()["id"]
        r = self.client.patch(f"{API}/goals/{gid}/", {"savedAmount": rupees(5000)}, format="json")
        self.assertEqual(r.json()["savedAmount"], rupees(5000))
        self.assertEqual(len(self.client.get(f"{API}/goals/").json()), 1)

    def test_net_worth_includes_tracked_balance(self):
        self.client.post(f"{API}/net-worth/", {"kind": "asset", "name": "FD", "amount": rupees(50000)}, format="json")
        self.client.post(f"{API}/net-worth/", {"kind": "liability", "name": "Loan", "amount": rupees(20000)}, format="json")
        body = self.client.get(f"{API}/net-worth/").json()
        self.assertEqual(body["trackedBalance"], rupees(35000))
        self.assertEqual(body["totals"], {"assets": rupees(85000), "liabilities": rupees(20000), "netWorth": rupees(65000)})

    def test_lending(self):
        self.client.post(f"{API}/lending/", {"direction": "lent", "person": "Ravi", "amount": rupees(500), "date": "2026-12-08"}, format="json")
        r = self.client.post(
            f"{API}/lending/", {"direction": "borrowed", "person": "Anu", "amount": rupees(200), "date": "2026-12-09"}, format="json"
        )
        self.client.patch(f"{API}/lending/{r.json()['id']}/", {"isSettled": True}, format="json")
        totals = self.client.get(f"{API}/lending/").json()["totals"]
        self.assertEqual(totals, {"owedToMe": rupees(500), "iOwe": 0})

    def test_planner_data_is_private(self):
        gid = self.client.post(f"{API}/goals/", {"name": "Trip", "targetAmount": 100}, format="json").json()["id"]
        other = User.objects.create_user(email="c@example.com", password="x-strong-pass-1")
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get(f"{API}/goals/").json(), [])
        self.assertEqual(self.client.patch(f"{API}/goals/{gid}/", {"name": "x"}, format="json").status_code, 404)
