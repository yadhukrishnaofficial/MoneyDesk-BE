"""
Database-backed finance operations. Views stay thin and call these.

Balance model
-------------
The user tells us how much is in each account at one moment (the "balance
anchor"; see Account.opening_balance). From then on each account's balance is
its opening balance plus its counted money movements (see ledger.py), and the
actual balance is the sum over all accounts.

A transaction is *counted* when it happened after the anchor: dated after the
anchor date, or on the anchor date and recorded after the balance was
entered. Older transactions are history only — the anchor already includes
them. On the anchor date itself, that day's automatic salary record counts
unless the user said the salary was already in the balance they entered.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db import IntegrityError, transaction as db_transaction
from django.db.models import Q, Sum
from django.utils import timezone

from . import budget, ledger
from .models import Category, Commitment, CommitmentSkip, SalaryComponent, SalaryProfile, Transaction, TransactionLeg

UPCOMING_WINDOW_DAYS = 10
SALARY_CATEGORY_ID = "salary"

KIND_CATEGORY = {
    Commitment.Kind.RENT: "housing",
    Commitment.Kind.EMI: "emi",
    Commitment.Kind.BILL: "utilities",
    Commitment.Kind.SUBSCRIPTION: "subscriptions",
    Commitment.Kind.SAVINGS: "savings",
}


def today() -> date:
    """Today's calendar date in the app's time zone (settings.TIME_ZONE)."""
    return timezone.localdate()


def get_salary_profile(user) -> SalaryProfile | None:
    return SalaryProfile.objects.filter(user=user).first()


def sum_amounts(qs) -> int:
    return qs.aggregate(total=Sum("amount"))["total"] or 0


# --- Balance anchor -------------------------------------------------------------


def counted_q(profile: SalaryProfile) -> Q:
    """Q matching transactions that move the balance (happened after the anchor)."""
    d = profile.balance_anchor_date
    same_day_other = ~Q(source=Transaction.Source.SALARY)
    if profile.balance_anchor_at is not None:
        same_day_other &= Q(created_at__gte=profile.balance_anchor_at)
    same_day = Q(date=d) & (same_day_other | (Q(source=Transaction.Source.SALARY) if not profile.anchor_includes_payday else Q(pk__in=[])))
    return Q(date__gt=d) | same_day


def is_counted(profile: SalaryProfile, txn: Transaction) -> bool:
    return Transaction.objects.filter(counted_q(profile), pk=txn.pk).exists()


def counted_transactions(profile: SalaryProfile):
    return Transaction.objects.filter(counted_q(profile), user=profile.user)


def is_payday(profile: SalaryProfile, d: date) -> bool:
    return budget.get_salary_cycle(d, profile.salary_day).start_date == d


# --- Salary ---------------------------------------------------------------------


def take_home(components: list[dict]) -> int:
    earnings = sum(c["amount"] for c in components if c["kind"] == SalaryComponent.Kind.EARNING)
    deductions = sum(c["amount"] for c in components if c["kind"] == SalaryComponent.Kind.DEDUCTION)
    return earnings - deductions


def salary_description(profile: SalaryProfile) -> str:
    return f"Salary{f' — {profile.employer}' if profile.employer else ''}"


def ensure_salary_recorded(profile: SalaryProfile, on: date) -> None:
    """
    Records the take-home salary as income on each payday since balance
    tracking started, up to ``on`` (idempotent; a unique constraint prevents
    duplicates). Paydays missed while the user was away are filled in.
    A payday on the anchor date is skipped when the anchor already included it.
    """
    salaries = Transaction.objects.filter(user=profile.user, source=Transaction.Source.SALARY)
    last = salaries.filter(date__lte=on).order_by("-date").values_list("date", flat=True).first()
    floor = profile.balance_anchor_date

    cycle = budget.get_salary_cycle(on, profile.salary_day)
    paydays = []
    while cycle.start_date >= floor and len(paydays) < 24:
        payday = cycle.start_date
        if (last is None or payday > last) and not (payday == floor and profile.anchor_includes_payday):
            paydays.append(payday)
        cycle = budget.previous_cycle(cycle, profile.salary_day)

    if not paydays:
        return
    account = ledger.default_account(profile.user, profile)
    for payday in paydays:
        try:
            with db_transaction.atomic():
                txn = Transaction.objects.create(
                    user=profile.user,
                    type="income",
                    amount=profile.monthly_salary,
                    category_id=SALARY_CATEGORY_ID,
                    description=salary_description(profile),
                    date=payday,
                    source=Transaction.Source.SALARY,
                )
                ledger.set_single_leg(txn, account)
        except IntegrityError:
            pass  # recorded concurrently by another request


@db_transaction.atomic
def save_salary_profile(
    user,
    data: dict,
    components: list[dict],
    accounts: list[dict] | None = None,
    includes_payday: bool = False,
    salary_account_id=None,
) -> SalaryProfile:
    """
    Create or update the salary set-up.

    ``components`` replaces the salary breakdown; take-home pay is derived from
    it. ``accounts`` ([{name, kind, balance, is_salary_account}]) is required
    when creating: the money in each account right now. ``salary_account_id``
    changes where later salaries are credited.
    """
    current = today()
    data = {**data, "monthly_salary": take_home(components)}
    profile = get_salary_profile(user)

    if profile is None:
        profile = SalaryProfile(user=user, balance_anchor_date=current, balance_anchor_at=timezone.now(), **data)
        profile.anchor_includes_payday = includes_payday and is_payday(profile, current)
        profile.save()
        created = [ledger.create_account(user, a["name"], a["kind"], a["balance"]) for a in accounts]
        salary_index = next((i for i, a in enumerate(accounts) if a.get("is_salary_account")), 0)
        profile.salary_account = created[salary_index]
        profile.save(update_fields=["salary_account"])
    else:
        if salary_account_id is not None:
            profile.salary_account = ledger.owned_account(user, salary_account_id)
        old_cycle_start = budget.get_salary_cycle(current, profile.salary_day).start_date
        day_changed = data.get("salary_day", profile.salary_day) != profile.salary_day
        for key, value in data.items():
            setattr(profile, key, value)
        profile.save()
        if day_changed:
            # The current cycle's salary moves to the new payday: drop the old
            # automatic record so one salary isn't counted twice.
            Transaction.objects.filter(
                user=user, source=Transaction.Source.SALARY, date__gte=old_cycle_start
            ).delete()

    profile.components.all().delete()
    SalaryComponent.objects.bulk_create(
        SalaryComponent(profile=profile, sort_order=i, **c) for i, c in enumerate(components)
    )

    # The current cycle's salary record follows the new take-home amount and account.
    cycle = budget.get_salary_cycle(current, profile.salary_day)
    for txn in Transaction.objects.filter(user=user, source=Transaction.Source.SALARY, date=cycle.start_date):
        txn.amount, txn.description = profile.monthly_salary, salary_description(profile)
        txn.save(update_fields=["amount", "description"])
        ledger.set_single_leg(txn, ledger.default_account(user, profile))
    ensure_salary_recorded(profile, current)
    return profile


# --- Commitments ----------------------------------------------------------------


def cycle_commitments(user, cycle: budget.SalaryCycle, profile: SalaryProfile | None = None) -> list[dict]:
    """
    Occurrences of the user's active commitments within ``cycle``, with paid
    status. ``payment_counted`` is False when the payment happened before
    balance tracking started (the starting balance already reflects it).
    """
    commitments = list(Commitment.objects.filter(user=user, is_active=True, due_date__lte=cycle.end_date))
    payments = {
        (t.commitment_id, t.commitment_due_date): t
        for t in Transaction.objects.filter(
            user=user, commitment__in=commitments, commitment_due_date__range=(cycle.start_date, cycle.end_date)
        )
    }
    skipped = set(
        CommitmentSkip.objects.filter(
            commitment__in=commitments, due_date__range=(cycle.start_date, cycle.end_date)
        ).values_list("commitment_id", "due_date")
    )
    counted_ids = (
        set(counted_transactions(profile).filter(pk__in=[t.pk for t in payments.values()]).values_list("pk", flat=True))
        if profile
        else {t.pk for t in payments.values()}
    )
    items = []
    for c in commitments:
        due = budget.commitment_occurrence(c.due_date, c.recurrence, cycle)
        if due is None:
            continue
        payment = payments.get((c.id, due))
        status = "paid" if payment else "skipped" if (c.id, due) in skipped else "unpaid"
        items.append(
            {
                "id": c.id,
                "name": c.name,
                "kind": c.kind,
                "amount": payment.amount if payment else c.amount,
                "due_date": due,
                "first_due_date": c.due_date,
                "status": status,
                "paid_on": payment.date if payment else None,
                "payment_counted": payment.pk in counted_ids if payment else None,
                "recurrence": c.recurrence,
                "category_id": c.category_id,
                "note": c.note,
            }
        )
    return sorted(items, key=lambda i: (i["due_date"], i["id"]))


def create_commitment(user, data: dict) -> Commitment:
    return Commitment.objects.create(user=user, category_id=KIND_CATEGORY[data["kind"]], **data)


@db_transaction.atomic
def update_commitment(commitment: Commitment, data: dict) -> Commitment:
    """Edit a commitment. Recorded payments keep their amount; the change applies from now on."""
    for key, value in data.items():
        setattr(commitment, key, value)
    if "kind" in data:
        commitment.category_id = KIND_CATEGORY[commitment.kind]
    commitment.save()
    return commitment


@db_transaction.atomic
def set_commitment_status(
    commitment: Commitment,
    status: str,
    cycle: budget.SalaryCycle,
    on: date,
    paid_on: date | None = None,
    account_id=None,
) -> None:
    """
    Paying a commitment occurrence records a linked expense dated ``paid_on``
    (default ``on``); marking it unpaid removes that expense. A payment dated
    before balance tracking started doesn't move the balance. Skipping marks
    the occurrence as not being paid this cycle, so it isn't reserved.
    """
    due = budget.commitment_occurrence(commitment.due_date, commitment.recurrence, cycle)
    if due is None:
        raise ValueError("This commitment is not due in the current cycle.")
    paid_on = paid_on or on
    if paid_on > on:
        raise ValueError("The payment date can't be in the future.")

    payments = Transaction.objects.filter(commitment=commitment, commitment_due_date=due)
    skips = CommitmentSkip.objects.filter(commitment=commitment, due_date=due)
    if status == "skipped":
        if payments.exists():
            raise ValueError("This commitment is already paid. Mark it unpaid first.")
        CommitmentSkip.objects.get_or_create(commitment=commitment, due_date=due)
        return
    skips.delete()
    if status == "paid" and not payments.exists():
        account = (
            ledger.owned_account(commitment.user, account_id)
            if account_id is not None
            else ledger.default_account(commitment.user, get_salary_profile(commitment.user))
        )
        txn = Transaction.objects.create(
            user=commitment.user,
            type="expense",
            amount=commitment.amount,
            category_id=commitment.category_id,
            description=commitment.name,
            date=paid_on,
            source=Transaction.Source.COMMITMENT,
            commitment=commitment,
            commitment_due_date=due,
        )
        ledger.set_single_leg(txn, account)
    elif status == "unpaid":
        payments.delete()


# --- Cycle snapshot -------------------------------------------------------------


def cycle_snapshot(user, profile: SalaryProfile, on: date | None = None, save_percent: int = 0) -> dict:
    """
    Everything the dashboard, salary and reports views need for the current cycle.
    ``save_percent``: share of this cycle's salary set aside before the daily limit (save first or the payday split).
    """
    on = on or today()
    ensure_salary_recorded(profile, on)
    cycle = budget.get_salary_cycle(on, profile.salary_day)

    counted = counted_transactions(profile)
    before = counted.filter(date__lt=cycle.start_date)
    in_cycle = counted.filter(date__range=(cycle.start_date, cycle.end_date))

    # Balance carried into this cycle = every account's opening balance + the
    # money movements counted before this cycle.
    legs = TransactionLeg.objects.filter(account__user=user)
    opening = sum(ledger.accounts(user, include_archived=True).values_list("opening_balance", flat=True)) + (
        legs.filter(transaction__in=before.values("pk")).aggregate(t=Sum("amount"))["t"] or 0
    )
    # Lending, repayments and corrections this cycle: money in/out that isn't income or spending.
    other_movements = (
        legs.filter(transaction__in=in_cycle.filter(type__in=["lending", "adjustment"]).values("pk")).aggregate(
            t=Sum("amount")
        )["t"]
        or 0
    )
    income = sum_amounts(in_cycle.filter(type="income"))
    discretionary = in_cycle.filter(type="expense", commitment__isnull=True)
    commitments = cycle_commitments(user, cycle, profile)
    # Commitments paid before tracking started are already out of the starting balance.
    # Skipped occurrences aren't paid or reserved this cycle.
    budget_commitments = [c for c in commitments if c["payment_counted"] is not False and c["status"] != "skipped"]

    salary_income = sum_amounts(in_cycle.filter(source=Transaction.Source.SALARY))
    saved_first = salary_income * save_percent // 100

    summary = budget.calculate_budget(
        income=income,
        commitments=budget_commitments,
        discretionary_spent=sum_amounts(discretionary),
        days_remaining=cycle.days_remaining,
        opening_balance=opening,
        saved_first=saved_first,
        other_movements=other_movements,
    )
    return {
        "cycle": cycle,
        "budget": {**summary, "opening_balance": opening},
        "commitments": commitments,
        "in_cycle": in_cycle,
        "discretionary": discretionary,
        "tracking_start": max(cycle.start_date, profile.balance_anchor_date),
    }


def insights(snap: dict, on: date, small_leak_below: int = 0) -> dict:
    """Spent today, payday forecast at the current pace, the no-spend streak and small leaks."""
    discretionary = snap["discretionary"]
    b = snap["budget"]
    spent_today = sum_amounts(discretionary.filter(date=on))

    days_tracked = (on - snap["tracking_start"]).days + 1
    daily_pace = b["discretionary_spent"] / days_tracked if days_tracked > 0 else 0
    forecast = b["available_balance"] - round(daily_pace * (b["days_remaining"] - 1))

    spend_days = set(discretionary.values_list("date", flat=True))
    streak, d = 0, on
    while d >= snap["tracking_start"] and d not in spend_days:
        streak += 1
        d -= timedelta(days=1)

    leaks = discretionary.filter(amount__lt=small_leak_below) if small_leak_below > 0 else discretionary.none()
    return {
        "spent_today": spent_today,
        "daily_pace": round(daily_pace),
        "payday_forecast": forecast,
        "no_spend_streak": streak,
        # Small spends this cycle (snacks, deliveries, top-ups) that add up unnoticed.
        "small_leaks": {"below": small_leak_below, "count": leaks.count(), "total": sum_amounts(leaks)},
    }


def activity(user, profile: SalaryProfile, snap: dict, period: str, anchor: date, on: date) -> dict:
    """
    Income, spending and each day's day-to-day spending for one day, week (Mon–Sun) or calendar month.
    Days that went over today's daily allowance are flagged. Bills (commitment payments) are counted
    in expenses but left out of the daily bars, so a rent day doesn't look like overspending.
    """
    if period == "day":
        start = end = anchor
        prev_date, next_date = anchor - timedelta(days=1), anchor + timedelta(days=1)
    elif period == "month":
        start = anchor.replace(day=1)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        prev_date = (start - timedelta(days=1)).replace(day=1)
        next_date = end + timedelta(days=1)
    else:
        start = anchor - timedelta(days=anchor.weekday())
        end = start + timedelta(days=6)
        prev_date, next_date = start - timedelta(days=7), start + timedelta(days=7)

    window = Transaction.objects.filter(user=user, date__range=(start, end))
    income = sum_amounts(window.filter(type="income"))
    expenses = sum_amounts(window.filter(type="expense"))
    day_to_day = window.filter(type="expense", commitment__isnull=True)
    per_day = dict(day_to_day.order_by().values("date").annotate(t=Sum("amount")).values_list("date", "t"))
    limit = snap["budget"]["daily_allowance"]

    days, d = [], start
    while d <= end:
        spent = per_day.get(d, 0)
        days.append({"date": d, "spent": spent, "over_limit": limit > 0 and spent > limit, "is_future": d > on})
        d += timedelta(days=1)

    bills_due = [
        c
        for c in snap["commitments"]
        if c["status"] == "unpaid" and start <= c["due_date"] <= end
    ]
    return {
        "period": period,
        "start": start,
        "end": end,
        "previous": prev_date,
        "next": next_date if next_date <= on else None,
        "income": income,
        "expenses": expenses,
        "net": income - expenses,
        "daily_limit": limit,
        "days": days,
        "bills_due": {"count": len(bills_due), "amount": sum(c["amount"] for c in bills_due)},
    }


def spending_by_category(expenses_qs) -> list[dict]:
    rows = expenses_qs.values("category_id").annotate(amount=Sum("amount")).order_by("-amount")
    categories = {c.id: c for c in Category.objects.filter(id__in=[r["category_id"] for r in rows])}
    return [
        {
            "category_id": r["category_id"],
            "name": categories[r["category_id"]].name,
            "color": categories[r["category_id"]].color,
            "amount": r["amount"],
        }
        for r in rows
    ]


def monthly_history(user, profile: SalaryProfile, cycle: budget.SalaryCycle, months: int) -> list[dict]:
    """Income and expenses per salary cycle, oldest first, current cycle last."""
    cycles = [cycle]
    while len(cycles) < months:
        cycles.append(budget.previous_cycle(cycles[-1], profile.salary_day))
    cycles.reverse()

    txns = Transaction.objects.filter(user=user, date__range=(cycles[0].start_date, cycle.end_date))
    history = []
    for c in cycles:
        window = txns.filter(date__range=(c.start_date, c.end_date))
        history.append(
            {
                "month": c.start_date,
                "income": sum_amounts(window.filter(type="income")),
                "expenses": sum_amounts(window.filter(type="expense")),
                "is_current": c == cycle,
            }
        )
    return history


def locked_reason(txn: Transaction) -> str | None:
    """Why a transaction can't be changed here, or None when it can."""
    if txn.source == Transaction.Source.SALARY:
        return "Salary is recorded automatically. Change it on the Salary page."
    if txn.source == Transaction.Source.COMMITMENT or txn.commitment_id:
        return "This is a bill payment. Mark the bill as unpaid on the Commitments page instead."
    if txn.source == Transaction.Source.SHARED:
        return "This comes from Shared expenses. Change or delete it there."
    if txn.type == "lending":
        return "This belongs to Lent & owed. Change it there."
    return None


def search_filter(search: str) -> Q:
    return Q(description__icontains=search) | Q(note__icontains=search)


def upcoming(commitments: list[dict], on: date) -> list[dict]:
    return budget.upcoming_commitments(commitments, on, UPCOMING_WINDOW_DAYS)[:5]
