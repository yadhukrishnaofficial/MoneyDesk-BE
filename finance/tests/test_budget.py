"""Port of src/features/budget/budget.test.js — both suites must agree."""

from datetime import date

from django.test import SimpleTestCase

from finance import budget


def rupees(n):
    return round(n * 100)


class SummariseCommitmentsTests(SimpleTestCase):
    def test_splits_paid_and_reserved(self):
        result = budget.summarise_commitments(
            [
                {"amount": rupees(12000), "status": "paid"},
                {"amount": rupees(8000), "status": "unpaid"},
                {"amount": rupees(3000), "status": "unpaid"},
            ]
        )
        self.assertEqual(result, {"total": rupees(23000), "paid": rupees(12000), "reserved": rupees(11000)})

    def test_empty(self):
        self.assertEqual(budget.summarise_commitments([]), {"total": 0, "paid": 0, "reserved": 0})


class DailyAllowanceTests(SimpleTestCase):
    def test_spreads_evenly(self):
        self.assertEqual(budget.calculate_daily_allowance(rupees(12000), 30), rupees(400))

    def test_rounds_down(self):
        daily = budget.calculate_daily_allowance(rupees(1000), 3)
        self.assertEqual(daily, 33333)
        self.assertLessEqual(daily * 3, rupees(1000))

    def test_zero_when_nothing_available(self):
        self.assertEqual(budget.calculate_daily_allowance(0, 10), 0)
        self.assertEqual(budget.calculate_daily_allowance(rupees(-500), 10), 0)

    def test_at_least_one_day(self):
        self.assertEqual(budget.calculate_daily_allowance(rupees(900), 0), rupees(900))
        self.assertEqual(budget.calculate_daily_allowance(rupees(900), 0.5), rupees(900))


COMMITMENTS = [
    {"amount": rupees(12000), "status": "unpaid"},
    {"amount": rupees(6000), "status": "unpaid"},
    {"amount": rupees(5000), "status": "unpaid"},
]


class CalculateBudgetTests(SimpleTestCase):
    def calc(self, **kw):
        base = {"income": rupees(35000), "commitments": COMMITMENTS, "discretionary_spent": 0, "days_remaining": 30}
        return budget.calculate_budget(**{**base, **kw})

    def test_reference_example_400_per_day(self):
        b = self.calc()
        self.assertEqual(b["total_committed"], rupees(23000))
        self.assertEqual(b["discretionary_budget"], rupees(12000))
        self.assertEqual(b["reserved"], rupees(23000))
        self.assertEqual(b["actual_balance"], rupees(35000))
        self.assertEqual(b["available_balance"], rupees(12000))
        self.assertEqual(b["daily_allowance"], rupees(400))

    def test_paying_a_commitment_keeps_available_unchanged(self):
        partly_paid = [{**COMMITMENTS[0], "status": "paid"}, *COMMITMENTS[1:]]
        b = self.calc(commitments=partly_paid)
        self.assertEqual(b["actual_balance"], rupees(23000))
        self.assertEqual(b["reserved"], rupees(11000))
        self.assertEqual(b["available_balance"], rupees(12000))
        self.assertEqual(b["daily_allowance"], rupees(400))

    def test_spending_recalculates_allowance(self):
        b = self.calc(discretionary_spent=rupees(4000), days_remaining=20)
        self.assertEqual(b["actual_balance"], rupees(31000))
        self.assertEqual(b["available_balance"], rupees(8000))
        self.assertEqual(b["daily_allowance"], rupees(400))
        self.assertAlmostEqual(b["budget_used_ratio"], 4000 / 12000)

    def test_overspent(self):
        b = self.calc(discretionary_spent=rupees(13000), days_remaining=5)
        self.assertEqual(b["available_balance"], rupees(-1000))
        self.assertTrue(b["is_overspent"])
        self.assertEqual(b["daily_allowance"], 0)

    def test_over_committed(self):
        b = self.calc(income=rupees(20000))
        self.assertTrue(b["is_over_committed"])
        self.assertEqual(b["discretionary_budget"], rupees(-3000))
        self.assertEqual(b["daily_allowance"], 0)

    def test_opening_balance(self):
        b = self.calc(opening_balance=rupees(3000))
        self.assertEqual(b["actual_balance"], rupees(38000))
        self.assertEqual(b["available_balance"], rupees(15000))
        self.assertEqual(b["daily_allowance"], rupees(500))

    def test_saved_first(self):
        b = self.calc(saved_first=rupees(7000))
        self.assertEqual(b["actual_balance"], rupees(35000))
        self.assertEqual(b["available_balance"], rupees(5000))
        self.assertEqual(b["discretionary_budget"], rupees(5000))
        self.assertEqual(b["daily_allowance"], rupees(5000) // 30)

    def test_other_movements(self):
        b = self.calc(other_movements=-rupees(2000))
        self.assertEqual(b["actual_balance"], rupees(33000))
        self.assertEqual(b["available_balance"], rupees(10000))
        self.assertEqual(b["discretionary_spent"], 0)

    def test_exact_paise(self):
        b = budget.calculate_budget(
            income=3500050, commitments=[{"amount": 1999, "status": "unpaid"}], discretionary_spent=1, days_remaining=1
        )
        self.assertEqual(b["available_balance"], 3500050 - 1999 - 1)


class SalaryCycleTests(SimpleTestCase):
    def test_current_cycle(self):
        c = budget.get_salary_cycle(date(2026, 12, 10), 1)
        self.assertEqual((c.start_date, c.end_date, c.next_salary_date), (date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)))
        self.assertEqual((c.total_days, c.days_elapsed, c.days_remaining), (31, 9, 22))

    def test_previous_month_before_salary_day(self):
        c = budget.get_salary_cycle(date(2026, 12, 3), 25)
        self.assertEqual((c.start_date, c.end_date, c.days_remaining), (date(2026, 11, 25), date(2026, 12, 24), 22))

    def test_salary_day_is_day_one(self):
        c = budget.get_salary_cycle(date(2026, 4, 1), 1)
        self.assertEqual((c.days_elapsed, c.days_remaining, c.total_days), (0, 30, 30))

    def test_last_day(self):
        self.assertEqual(budget.get_salary_cycle(date(2026, 12, 31), 1).days_remaining, 1)

    def test_clamps_day_31(self):
        c = budget.get_salary_cycle(date(2027, 2, 15), 31)
        self.assertEqual((c.start_date, c.next_salary_date, c.end_date), (date(2027, 1, 31), date(2027, 2, 28), date(2027, 2, 27)))

    def test_year_boundary(self):
        c = budget.get_salary_cycle(date(2027, 1, 5), 28)
        self.assertEqual((c.start_date, c.end_date), (date(2026, 12, 28), date(2027, 1, 27)))

    def test_invalid_day(self):
        with self.assertRaises(ValueError):
            budget.get_salary_cycle(date(2026, 1, 1), 0)
        with self.assertRaises(ValueError):
            budget.get_salary_cycle(date(2026, 1, 1), 32)


class CommitmentOccurrenceTests(SimpleTestCase):
    cycle = budget.get_salary_cycle(date(2026, 12, 10), 25)  # 25 Nov – 24 Dec

    def test_monthly_in_second_month_of_cycle(self):
        self.assertEqual(budget.commitment_occurrence(date(2026, 1, 5), "monthly", self.cycle), date(2026, 12, 5))

    def test_monthly_in_first_month_of_cycle(self):
        self.assertEqual(budget.commitment_occurrence(date(2026, 3, 28), "monthly", self.cycle), date(2026, 11, 28))

    def test_monthly_not_before_first_due(self):
        self.assertIsNone(budget.commitment_occurrence(date(2027, 1, 5), "monthly", self.cycle))

    def test_monthly_clamped(self):
        cycle = budget.get_salary_cycle(date(2027, 2, 10), 1)
        self.assertEqual(budget.commitment_occurrence(date(2026, 1, 31), "monthly", cycle), date(2027, 2, 28))

    def test_once(self):
        self.assertEqual(budget.commitment_occurrence(date(2026, 12, 1), "once", self.cycle), date(2026, 12, 1))
        self.assertIsNone(budget.commitment_occurrence(date(2026, 12, 30), "once", self.cycle))


class UpcomingTests(SimpleTestCase):
    def test_window_and_overdue(self):
        today = date(2026, 12, 10)
        items = [
            {"id": "a", "due_date": date(2026, 12, 25), "status": "unpaid"},
            {"id": "b", "due_date": date(2026, 12, 12), "status": "unpaid"},
            {"id": "c", "due_date": date(2026, 12, 11), "status": "paid"},
            {"id": "d", "due_date": date(2026, 12, 8), "status": "unpaid"},
            {"id": "e", "due_date": date(2026, 12, 20), "status": "unpaid"},
        ]
        self.assertEqual([c["id"] for c in budget.upcoming_commitments(items, today, 10)], ["d", "b", "e"])
