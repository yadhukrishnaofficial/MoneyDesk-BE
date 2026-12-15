"""
Shared expenses with people you split costs with (names only; they don't need an account).

Balances are kept from your side: positive = they owe you. Only real money
movements touch your accounts:
  * you paid a shared bill: your share is an expense, the rest is money you fronted (lending out);
  * they pay you back: money in (lending in);
  * you pay them: an expense (your share of what they paid for).
"""

from __future__ import annotations

from datetime import date

from django.db import transaction as db_transaction

from . import ledger
from .models import Category, SharedExpense, SharedPerson, SharedSettlement, SharedShare, Transaction, TransactionLeg


class SharedError(ValueError):
    def __init__(self, message: str, field: str = "non_field_errors"):
        super().__init__(message)
        self.field = field


def person(user, pk) -> SharedPerson:
    try:
        return SharedPerson.objects.get(user=user, pk=pk)
    except (SharedPerson.DoesNotExist, ValueError, TypeError):
        raise SharedError("Choose someone from your list.", "person_id") from None


def _money(user, account, amount: int, signed: int, **fields) -> Transaction:
    txn = Transaction.objects.create(user=user, amount=amount, source=Transaction.Source.SHARED, **fields)
    TransactionLeg.objects.create(transaction=txn, account=account, amount=signed)
    return txn


@db_transaction.atomic
def add_expense(user, profile, data: dict) -> SharedExpense:
    shares = data["shares"]
    if sum(s["amount"] for s in shares) != data["amount"]:
        raise SharedError("The shares must add up to the total.", "shares")
    people = [s.get("person_id") for s in shares]
    if len(set(people)) != len(people):
        raise SharedError("Add each person once.", "shares")
    if not any(p is not None for p in people):
        raise SharedError("Add at least one other person.", "shares")
    payer = person(user, data["paid_by_id"]) if data.get("paid_by_id") else None
    if payer and payer.id not in people:
        raise SharedError("The person who paid must be part of the split.", "paid_by_id")
    if payer and None not in people:
        raise SharedError("Add your own share when someone else paid.", "shares")

    expense = SharedExpense.objects.create(
        user=user,
        description=data["description"],
        amount=data["amount"],
        date=data["date"],
        paid_by=payer,
        category=data.get("category"),
    )
    for s in shares:
        SharedShare.objects.create(
            expense=expense, person=person(user, s["person_id"]) if s.get("person_id") else None, amount=s["amount"]
        )

    if payer is None:  # you paid: money left your account
        account = (
            ledger.owned_account(user, data["account_id"]) if data.get("account_id") else ledger.default_account(user, profile)
        )
        mine = next((s["amount"] for s in shares if s.get("person_id") is None), 0)
        others = data["amount"] - mine
        if mine:
            _money(
                user, account, mine, -mine, type="expense", category=expense.category or Category.objects.get(pk="other"),
                description=expense.description[:80], date=expense.date, shared_expense=expense,
            )
        if others:
            names = ", ".join(sorted({s.person.name for s in expense.shares.all() if s.person}))
            _money(
                user, account, others, -others, type="lending",
                description=f"{expense.description} — paid for {names}"[:80], date=expense.date, shared_expense=expense,
            )
    return expense


@db_transaction.atomic
def settle(user, profile, person_id, direction: str, amount: int, on: date, account_id=None) -> SharedSettlement:
    who = person(user, person_id)
    account = ledger.owned_account(user, account_id) if account_id else ledger.default_account(user, profile)
    if direction == SharedSettlement.Direction.THEY_PAID:
        txn = _money(user, account, amount, amount, type="lending", description=f"{who.name} paid you back (shared)"[:80], date=on)
    else:
        txn = _money(
            user, account, amount, -amount, type="expense", category=Category.objects.get(pk="other"),
            description=f"Paid {who.name} (shared)"[:80], date=on,
        )
    return SharedSettlement.objects.create(user=user, person=who, direction=direction, amount=amount, date=on, transaction=txn)


def delete_settlement(settlement: SharedSettlement) -> None:
    with db_transaction.atomic():
        if settlement.transaction_id:
            Transaction.objects.filter(pk=settlement.transaction_id).delete()
        settlement.delete()


def balances(user) -> dict[int, int]:
    """Per person: positive = they owe you, negative = you owe them."""
    totals = {p.id: 0 for p in SharedPerson.objects.filter(user=user)}
    for share in SharedShare.objects.filter(expense__user=user).select_related("expense"):
        payer = share.expense.paid_by_id
        if payer is None and share.person_id:  # you paid; their share is owed to you
            totals[share.person_id] += share.amount
        elif payer is not None and share.person_id is None:  # they paid; your share is owed to them
            totals[payer] -= share.amount
    for s in SharedSettlement.objects.filter(user=user):
        totals[s.person_id] += -s.amount if s.direction == SharedSettlement.Direction.THEY_PAID else s.amount
    return totals


def overview(user) -> dict:
    owed = balances(user)
    people = [
        {"id": p.id, "name": p.name, "balance": owed.get(p.id, 0)}
        for p in SharedPerson.objects.filter(user=user)
    ]
    expenses = SharedExpense.objects.filter(user=user).select_related("paid_by").prefetch_related("shares__person")[:50]
    settlements = SharedSettlement.objects.filter(user=user).select_related("person")[:50]
    return {
        "people": people,
        "totals": {
            "owed_to_me": sum(p["balance"] for p in people if p["balance"] > 0),
            "i_owe": -sum(p["balance"] for p in people if p["balance"] < 0),
        },
        "expenses": [
            {
                "id": e.id,
                "description": e.description,
                "amount": e.amount,
                "date": e.date,
                "paid_by_id": e.paid_by_id,
                "paid_by_name": e.paid_by.name if e.paid_by else None,
                "category_id": e.category_id,
                "shares": [
                    {"person_id": s.person_id, "name": s.person.name if s.person else None, "amount": s.amount}
                    for s in e.shares.all()
                ],
            }
            for e in expenses
        ],
        "settlements": [
            {"id": s.id, "person_id": s.person_id, "name": s.person.name, "direction": s.direction, "amount": s.amount, "date": s.date}
            for s in settlements
        ],
    }
