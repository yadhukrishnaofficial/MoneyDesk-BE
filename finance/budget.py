"""
MoneyDesk budget rules — pure functions, no database access.

This is a direct port of the frontend's src/features/budget/budget.js; both
are covered by equivalent unit tests and must stay in step.

All money is integer MINOR units.

Vocabulary
  income             Salary + additional income for the current cycle.
  commitments        Planned outflows: rent, EMI, bills, subscriptions, savings.
  reserved           Commitments not yet paid (still in the account, spoken for).
  other movements    Net money in (+) or out (−) that is neither income nor spending:
                     lending, repayments and balance corrections.
  actual balance     opening + income − paid commitments − day-to-day spending
                     + other movements.
  saved first        Share of salary set aside as savings on payday ("save first").
  available balance  actual balance − reserved − saved first.
  daily allowance    available balance ÷ days left in the cycle (incl. today).
"""

from __future__ import annotations

import calendar
from dataclasses import asdict, dataclass
from datetime import date, timedelta


def clamp_day(year: int, month: int, day: int) -> date:
    """The given day in a month, clamped to the month's last day (31 → 30/28/29)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + delta
    return index // 12, index % 12 + 1


@dataclass(frozen=True)
class SalaryCycle:
    start_date: date
    end_date: date
    next_salary_date: date
    total_days: int
    days_elapsed: int
    days_remaining: int  # includes today, always >= 1

    def contains(self, d: date) -> bool:
        return self.start_date <= d <= self.end_date

    def as_dict(self) -> dict:
        data = asdict(self)
        for key in ("start_date", "end_date", "next_salary_date"):
            data[key] = data[key].isoformat()
        return data


def get_salary_cycle(today: date, salary_day: int) -> SalaryCycle:
    """The salary cycle containing ``today``."""
    if not isinstance(salary_day, int) or not 1 <= salary_day <= 31:
        raise ValueError("salary_day must be an integer between 1 and 31")

    start = clamp_day(today.year, today.month, salary_day)
    if start > today:
        y, m = add_months(today.year, today.month, -1)
        start = clamp_day(y, m, salary_day)
    ny, nm = add_months(start.year, start.month, 1)
    next_salary = clamp_day(ny, nm, salary_day)

    return SalaryCycle(
        start_date=start,
        end_date=next_salary - timedelta(days=1),
        next_salary_date=next_salary,
        total_days=(next_salary - start).days,
        days_elapsed=(today - start).days,
        days_remaining=(next_salary - today).days,
    )


def previous_cycle(cycle: SalaryCycle, salary_day: int) -> SalaryCycle:
    """The cycle immediately before ``cycle`` (seen from its first day)."""
    return get_salary_cycle(cycle.start_date - timedelta(days=1), salary_day)


def summarise_commitments(commitments) -> dict:
    """Split commitments (dicts with ``amount`` and ``status``) into paid / reserved."""
    paid = sum(c["amount"] for c in commitments if c["status"] == "paid")
    reserved = sum(c["amount"] for c in commitments if c["status"] == "unpaid")
    return {"total": paid + reserved, "paid": paid, "reserved": reserved}


def calculate_daily_allowance(available_balance: int, days_remaining: float) -> int:
    """Available money spread over remaining days, rounded DOWN. Never negative."""
    if available_balance <= 0:
        return 0
    days = max(1, int(days_remaining))
    return available_balance // days


def calculate_budget(
    *,
    income: int,
    commitments,
    discretionary_spent: int,
    days_remaining: int,
    opening_balance: int = 0,
    saved_first: int = 0,
    other_movements: int = 0,
) -> dict:
    totals = summarise_commitments(commitments)
    actual = opening_balance + income - totals["paid"] - discretionary_spent + other_movements
    available = actual - totals["reserved"] - saved_first
    discretionary_budget = opening_balance + income + other_movements - totals["total"] - saved_first

    if discretionary_budget > 0:
        used_ratio = discretionary_spent / discretionary_budget
    else:
        used_ratio = 1 if discretionary_spent > 0 else 0

    return {
        "income": income,
        "total_committed": totals["total"],
        "paid_commitments": totals["paid"],
        "reserved": totals["reserved"],
        "saved_first": saved_first,
        "other_movements": other_movements,
        "discretionary_budget": discretionary_budget,
        "discretionary_spent": discretionary_spent,
        "actual_balance": actual,
        "available_balance": available,
        "daily_allowance": calculate_daily_allowance(available, days_remaining),
        "days_remaining": days_remaining,
        "budget_used_ratio": used_ratio,
        "is_over_committed": discretionary_budget < 0,
        "is_overspent": available < 0,
    }


def commitment_occurrence(first_due: date, recurrence: str, cycle: SalaryCycle) -> date | None:
    """
    The date a commitment falls due within ``cycle``, or None.
    Monthly commitments repeat on the day-of-month of ``first_due`` (clamped)
    and never before ``first_due``; one-time commitments only on ``first_due``.
    """
    if recurrence == "once":
        return first_due if cycle.contains(first_due) else None

    # A cycle spans at most two calendar months: check both.
    for year, month in (
        (cycle.start_date.year, cycle.start_date.month),
        add_months(cycle.start_date.year, cycle.start_date.month, 1),
    ):
        candidate = clamp_day(year, month, first_due.day)
        if cycle.contains(candidate) and candidate >= first_due:
            return candidate
    return None


def upcoming_commitments(commitments, today: date, window_days: int):
    """Unpaid commitments due within ``window_days`` (and overdue ones), soonest first."""
    return sorted(
        (c for c in commitments if c["status"] == "unpaid" and (c["due_date"] - today).days <= window_days),
        key=lambda c: c["due_date"],
    )
