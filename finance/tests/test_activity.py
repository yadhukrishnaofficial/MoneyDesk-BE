"""Quick entry, small leaks, the day/week/month activity view and CSV export ("today" = Thu 10 Dec 2026)."""

import csv
import io

from accounts.models import Preferences
from finance.models import Transaction

from .test_api import API, ApiTestCase, rupees


class QuickEntryTests(ApiTestCase):
    def test_description_is_optional(self):
        self.setup_salary()
        r = self.client.post(
            f"{API}/transactions/",
            {"type": "expense", "amount": rupees(80), "categoryId": "transport", "date": "2026-12-09"},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.json())
        self.assertEqual(r.json()["description"], "Transport")
        r = self.add_expense(rupees(90), description="  ")
        self.assertEqual(r["description"], "Food & dining")


class SmallLeakTests(ApiTestCase):
    def leaks(self):
        return self.client.get(f"{API}/dashboard/summary/").json()["insights"]["smallLeaks"]

    def test_counts_small_spends_this_cycle(self):
        self.setup_salary()
        self.add_expense(rupees(40))
        self.add_expense(rupees(99.5))
        self.add_expense(rupees(100))  # not below ₹100
        self.add_expense(rupees(2500))
        self.assertEqual(self.leaks(), {"below": rupees(100), "count": 2, "total": rupees(139.5)})

    def test_threshold_follows_preferences(self):
        self.setup_salary()
        self.add_expense(rupees(150))
        r = self.client.patch(f"{API}/me/preferences/", {"smallLeakBelow": rupees(200)}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.leaks()["count"], 1)
        Preferences.objects.filter(user=self.user).update(small_leak_below=0)
        self.assertEqual(self.leaks(), {"below": 0, "count": 0, "total": 0})

    def test_bills_are_not_leaks(self):
        self.setup_salary()
        bill = self.add_commitment("Netflix", rupees(50), "2026-12-05")
        self.client.patch(f"{API}/commitments/{bill}/", {"status": "paid", "paidOn": "2026-12-05"}, format="json")
        self.assertEqual(self.leaks()["count"], 0)


class ActivityTests(ApiTestCase):
    def activity(self, **params):
        r = self.client.get(f"{API}/reports/activity/", params)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def setUp(self):
        super().setUp()
        self.setup_salary(35000)
        self.add_expense(rupees(200), day="2026-12-08")
        self.add_expense(rupees(5000), day="2026-12-09", category="shopping")
        rent = self.add_commitment("Rent", rupees(9000), "2026-12-07")
        self.client.patch(f"{API}/commitments/{rent}/", {"status": "paid", "paidOn": "2026-12-07"}, format="json")

    def test_week(self):
        week = self.activity(period="week", date="2026-12-10")
        self.assertEqual((week["start"], week["end"]), ("2026-12-07", "2026-12-13"))
        self.assertEqual(week["previous"], "2026-11-30")
        self.assertIsNone(week["next"])  # can't go into the future
        self.assertEqual(week["income"], 0)
        self.assertEqual(week["expenses"], rupees(14200))  # bills count in expenses...
        days = {d["date"]: d for d in week["days"]}
        self.assertEqual(days["2026-12-07"]["spent"], 0)  # ...but not in the daily bars
        self.assertEqual(days["2026-12-08"]["spent"], rupees(200))
        self.assertFalse(days["2026-12-08"]["overLimit"])
        self.assertTrue(days["2026-12-09"]["overLimit"])
        self.assertTrue(days["2026-12-11"]["isFuture"])
        self.assertGreater(week["dailyLimit"], rupees(200))

    def test_month(self):
        month = self.activity(period="month", date="2026-12-03")
        self.assertEqual((month["start"], month["end"], len(month["days"])), ("2026-12-01", "2026-12-31", 31))
        self.assertEqual(month["income"], rupees(35000))
        self.assertEqual(month["net"], rupees(35000 - 14200))
        self.assertEqual(month["previous"], "2026-11-01")

    def test_day_lists_transactions(self):
        day = self.activity(period="day", date="2026-12-09")
        self.assertEqual([t["description"] for t in day["transactions"]], ["Dinner"])
        self.assertEqual(day["next"], "2026-12-10")

    def test_bills_due(self):
        self.add_commitment("Phone", rupees(500), "2026-12-12")
        week = self.activity(period="week", date="2026-12-10")
        self.assertEqual(week["billsDue"], {"count": 1, "amount": rupees(500)})

    def test_bad_input_falls_back(self):
        week = self.activity(period="year", date="not-a-date")
        self.assertEqual(week["period"], "week")
        self.assertEqual(week["start"], "2026-12-07")


class ExportTests(ApiTestCase):
    def test_csv_has_every_transaction(self):
        self.setup_salary(35000)
        self.add_expense(rupees(120.5), description="=HYPERLINK(1)")
        r = self.client.get(f"{API}/transactions/export/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment;", r["Content-Disposition"])
        self.assertEqual(r["Cache-Control"], "no-store")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0], ["Date", "Type", "Description", "Category", "Amount", "Accounts", "Note"])
        self.assertEqual(len(rows), 1 + Transaction.objects.filter(user=self.user).count())
        dinner = next(row for row in rows if "HYPERLINK" in row[2])
        self.assertEqual(dinner[2], "'=HYPERLINK(1)")  # can't run as a formula
        self.assertEqual(dinner[4], "-120.50")
        self.assertEqual(dinner[5], "Main account -120.50")

    def test_requires_sign_in(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"{API}/transactions/export/").status_code, 401)
