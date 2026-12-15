"""Repeating income and expenses, added to the ledger automatically when their date comes round."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

from django.db import IntegrityError, transaction as db_transaction

from . import ledger
from .models import RecurringRule, SalaryProfile, Transaction

MAX_CATCH_UP = 400  # never add more than this many entries for one rule in one go


def on_day(year: int, month: int, day: int) -> date:
    """``day`` of the month, moved to the last day when the month is shorter (31 → 30 Apr, 28/29 Feb)."""
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def following(rule: RecurringRule, current: date) -> date:
    if rule.frequency == RecurringRule.Frequency.WEEKLY:
        return current + timedelta(days=7)
    year, month = (current.year + 1, 1) if current.month == 12 else (current.year, current.month + 1)
    return on_day(year, month, rule.day_of_month)


def run(user, profile: SalaryProfile | None, on: date) -> int:
    """Adds every entry that has come due up to ``on``. Dates before tracking started are skipped. Returns how many were added."""
    if profile is None:
        return 0
    added = 0
    due = RecurringRule.objects.filter(user=user, is_active=True, next_date__lte=on).values_list("pk", flat=True)
    for pk in list(due):
        with db_transaction.atomic():
            rule = RecurringRule.objects.select_for_update().select_related("account").get(pk=pk)
            for _ in range(MAX_CATCH_UP):
                if rule.next_date > on:
                    break
                if rule.next_date >= profile.balance_anchor_date:
                    added += _record(rule, profile)
                rule.next_date = following(rule, rule.next_date)
            rule.save(update_fields=["next_date"])
    return added


def _record(rule: RecurringRule, profile: SalaryProfile) -> int:
    try:
        with db_transaction.atomic():
            txn = Transaction.objects.create(
                user=rule.user,
                type=rule.type,
                amount=rule.amount,
                category=rule.category,
                description=rule.description,
                note=rule.note,
                date=rule.next_date,
                source=Transaction.Source.RECURRING,
                recurring_rule=rule,
            )
            account = rule.account if rule.account and not rule.account.is_archived else None
            ledger.set_single_leg(txn, account or ledger.default_account(rule.user, profile))
            return 1
    except IntegrityError:  # already added (two requests at once)
        return 0
