"""
Accounts and money movements.

Every transaction moves money through one or more *legs*, one per account
(see TransactionLeg). An account's balance is its opening balance plus the
legs of counted transactions (services.counted_q). The sum over all
accounts is the "actual balance" the budget works from.

  expense      legs take money out of one or more accounts (split payment)
  income       one leg puts money in
  transfer     one leg out, one leg in; the total doesn't change
  lending      money lent/borrowed and repayments, linked to LendingRecord
  adjustment   a correction to match the real balance of an account
"""

from __future__ import annotations

from datetime import date

from django.db import transaction as db_transaction
from django.db.models import Max, Sum

from .models import Account, LendingRecord, LendingRepayment, SalaryProfile, Transaction, TransactionLeg

MAX_SPLITS = 5


class LedgerError(ValueError):
    """A money movement that can't be recorded; the message is shown to the user."""

    def __init__(self, message: str, field: str = "non_field_errors"):
        super().__init__(message)
        self.field = field


# --- Accounts -------------------------------------------------------------------


def accounts(user, include_archived: bool = False):
    qs = Account.objects.filter(user=user)
    return qs if include_archived else qs.filter(is_archived=False)


def counted_legs(profile: SalaryProfile | None, user):
    from .services import counted_transactions  # services imports this module

    legs = TransactionLeg.objects.filter(account__user=user)
    if profile is None:
        return legs
    return legs.filter(transaction__in=counted_transactions(profile).values("pk"))


def balances(user, profile: SalaryProfile | None) -> dict[int, int]:
    """Current balance of every account (archived ones included), by account id."""
    moved = dict(
        counted_legs(profile, user).values("account_id").annotate(total=Sum("amount")).values_list("account_id", "total")
    )
    return {a.id: a.opening_balance + moved.get(a.id, 0) for a in accounts(user, include_archived=True)}


def account_rows(user, profile: SalaryProfile | None, include_archived: bool = False) -> list[dict]:
    current = balances(user, profile)
    salary_id = profile.salary_account_id if profile else None
    return [
        {
            "id": a.id,
            "name": a.name,
            "kind": a.kind,
            "balance": current[a.id],
            "opening_balance": a.opening_balance,
            "is_archived": a.is_archived,
            "is_salary_account": a.id == salary_id,
        }
        for a in accounts(user, include_archived)
    ]


def default_account(user, profile: SalaryProfile | None) -> Account:
    """The salary account, else the first active account; created if the user has none."""
    if profile and profile.salary_account_id and not profile.salary_account.is_archived:
        return profile.salary_account
    account = accounts(user).first()
    if account is None:
        account = Account.objects.create(user=user, name="Main account")
    return account


def owned_account(user, account_id) -> Account:
    account = accounts(user).filter(pk=account_id).first()
    if account is None:
        raise LedgerError("Choose one of your accounts.", "account_id")
    return account


def create_account(user, name: str, kind: str, balance: int) -> Account:
    name = name.strip()
    if accounts(user).filter(name__iexact=name).exists():
        raise LedgerError("You already have an account with this name.", "name")
    order = (accounts(user, include_archived=True).aggregate(m=Max("sort_order"))["m"] or 0) + 1
    return Account.objects.create(user=user, name=name, kind=kind, opening_balance=balance, sort_order=order)


def update_account(account: Account, profile: SalaryProfile | None, data: dict) -> Account:
    if "name" in data:
        name = data["name"].strip()
        if accounts(account.user).filter(name__iexact=name).exclude(pk=account.pk).exists():
            raise LedgerError("You already have an account with this name.", "name")
        account.name = name
    if "kind" in data:
        account.kind = data["kind"]
    if data.get("is_archived") and not account.is_archived:
        if profile and profile.salary_account_id == account.id:
            raise LedgerError("Your salary goes into this account. Choose another salary account first.", "is_archived")
        if balances(account.user, profile)[account.id] != 0:
            raise LedgerError("Move or spend the money in this account before archiving it.", "is_archived")
        account.is_archived = True
    elif data.get("is_archived") is False:
        account.is_archived = False
    account.save()
    return account


def delete_account(account: Account) -> None:
    if account.legs.exists():
        raise LedgerError("This account has transactions. Archive it instead.")
    account.delete()


@db_transaction.atomic
def correct_balance(account: Account, profile: SalaryProfile | None, real_balance: int, on: date) -> Transaction | None:
    """Record a correction so the tracked balance matches what the account really holds."""
    difference = real_balance - balances(account.user, profile)[account.id]
    if difference == 0:
        return None
    txn = Transaction.objects.create(
        user=account.user,
        type="adjustment",
        amount=abs(difference),
        description=f"Balance correction — {account.name}"[:80],
        date=on,
    )
    TransactionLeg.objects.create(transaction=txn, account=account, amount=difference)
    return txn


# --- Legs for income, expenses and transfers ------------------------------------


def add_legs(txn: Transaction, payments: list[dict]) -> None:
    """
    Split an income or expense across accounts. ``payments`` is a list of
    {account_id, amount} with positive amounts adding up to the transaction.
    """
    if not payments:
        raise LedgerError("Choose the account this money came from or went to.", "payments")
    if len(payments) > MAX_SPLITS:
        raise LedgerError(f"Split across at most {MAX_SPLITS} accounts.", "payments")
    if len({p["account_id"] for p in payments}) != len(payments):
        raise LedgerError("Use each account once.", "payments")
    if sum(p["amount"] for p in payments) != txn.amount:
        raise LedgerError("The amounts from each account must add up to the total.", "payments")
    sign = 1 if txn.type == "income" else -1
    TransactionLeg.objects.bulk_create(
        TransactionLeg(transaction=txn, account=owned_account(txn.user, p["account_id"]), amount=sign * p["amount"])
        for p in payments
    )


def set_single_leg(txn: Transaction, account: Account) -> None:
    """Replace a transaction's legs with one leg for its full amount (income in, otherwise out)."""
    txn.legs.all().delete()
    sign = 1 if txn.type == "income" else -1
    TransactionLeg.objects.create(transaction=txn, account=account, amount=sign * txn.amount)


@db_transaction.atomic
def record_transfer(user, from_id, to_id, amount: int, on: date, note: str = "") -> Transaction:
    if from_id == to_id:
        raise LedgerError("Choose two different accounts.", "to_account_id")
    source, target = owned_account(user, from_id), owned_account(user, to_id)
    txn = Transaction.objects.create(
        user=user, type="transfer", amount=amount, description=f"{source.name} → {target.name}"[:80], note=note, date=on
    )
    TransactionLeg.objects.bulk_create(
        [
            TransactionLeg(transaction=txn, account=source, amount=-amount),
            TransactionLeg(transaction=txn, account=target, amount=amount),
        ]
    )
    return txn


@db_transaction.atomic
def update_transfer(txn: Transaction, from_id, to_id, amount: int, on: date, note: str = "") -> Transaction:
    if from_id == to_id:
        raise LedgerError("Choose two different accounts.", "to_account_id")
    source, target = owned_account(txn.user, from_id), owned_account(txn.user, to_id)
    txn.amount, txn.date, txn.note = amount, on, note
    txn.description = f"{source.name} → {target.name}"[:80]
    txn.save()
    txn.legs.all().delete()
    TransactionLeg.objects.bulk_create(
        [
            TransactionLeg(transaction=txn, account=source, amount=-amount),
            TransactionLeg(transaction=txn, account=target, amount=amount),
        ]
    )
    return txn


# --- Lending --------------------------------------------------------------------


def _lending_txn(user, account: Account, amount: int, signed: int, description: str, on: date) -> Transaction:
    txn = Transaction.objects.create(user=user, type="lending", amount=amount, description=description[:80], date=on)
    TransactionLeg.objects.create(transaction=txn, account=account, amount=signed)
    return txn


def _lending_description(record: LendingRecord) -> str:
    return f"Lent to {record.person}" if record.direction == "lent" else f"Borrowed from {record.person}"


def repaid(record: LendingRecord) -> int:
    return record.repayments.aggregate(total=Sum("amount"))["total"] or 0


@db_transaction.atomic
def create_lending(user, data: dict, account_id=None) -> LendingRecord:
    """Lending money takes it out of the account; borrowing puts it in. No account = a note only."""
    record = LendingRecord.objects.create(user=user, **data)
    if account_id is not None:
        account = owned_account(user, account_id)
        signed = -record.amount if record.direction == "lent" else record.amount
        record.transaction = _lending_txn(user, account, record.amount, signed, _lending_description(record), record.date)
        record.save(update_fields=["transaction"])
    return record


@db_transaction.atomic
def update_lending(record: LendingRecord, data: dict) -> LendingRecord:
    if "amount" in data and data["amount"] < repaid(record):
        raise LedgerError("The amount can't be less than what has already been paid back.", "amount")
    for key, value in data.items():
        setattr(record, key, value)
    if "amount" in data and "is_settled" not in data:
        record.is_settled = repaid(record) >= record.amount
    record.save()
    if record.transaction_id:
        txn = record.transaction
        txn.amount, txn.date, txn.description = record.amount, record.date, _lending_description(record)[:80]
        txn.save()
        signed = -record.amount if record.direction == "lent" else record.amount
        txn.legs.update(amount=signed)
    return record


@db_transaction.atomic
def delete_lending(record: LendingRecord) -> None:
    """Deleting a record also undoes the money movements it made."""
    txn_ids = [record.transaction_id, *record.repayments.values_list("transaction_id", flat=True)]
    record.delete()
    Transaction.objects.filter(pk__in=[t for t in txn_ids if t]).delete()


@db_transaction.atomic
def add_repayment(record: LendingRecord, amount: int, on: date, account_id=None) -> LendingRepayment:
    """
    Money paid back. For money you lent it comes into the chosen account; for
    money you borrowed it goes out of it. Without an account it's a note only.
    """
    remaining = record.amount - repaid(record)
    if amount > remaining:
        raise LedgerError("That's more than what is still owed.", "amount")
    if on < record.date:
        raise LedgerError("A repayment can't be before the money was lent.", "date")
    txn = None
    if account_id is not None:
        account = owned_account(record.user, account_id)
        if record.direction == "lent":
            txn = _lending_txn(record.user, account, amount, amount, f"{record.person} paid back", on)
        else:
            txn = _lending_txn(record.user, account, amount, -amount, f"Paid back {record.person}", on)
    repayment = LendingRepayment.objects.create(record=record, amount=amount, date=on, transaction=txn)
    if amount == remaining:
        record.is_settled = True
        record.save(update_fields=["is_settled"])
    return repayment


def lending_rows(user) -> list[dict]:
    rows = []
    for record in LendingRecord.objects.filter(user=user).prefetch_related("repayments").select_related(
        "transaction"
    ):
        paid = sum(r.amount for r in record.repayments.all())
        leg = record.transaction.legs.select_related("account").first() if record.transaction_id else None
        rows.append(
            {
                "id": record.id,
                "direction": record.direction,
                "person": record.person,
                "amount": record.amount,
                "repaid": paid,
                "remaining": 0 if record.is_settled else record.amount - paid,
                "date": record.date,
                "note": record.note,
                "is_settled": record.is_settled,
                "account_id": leg.account_id if leg else None,
                "account_name": leg.account.name if leg else None,
            }
        )
    return rows


def lending_reminders(user, available_balance: int, threshold: int, on: date) -> list[dict]:
    """
    People who still owe you, shown when your available balance drops below
    ``threshold`` (0 turns reminders off). Oldest first.
    """
    if threshold <= 0 or available_balance >= threshold:
        return []
    owed = [r for r in lending_rows(user) if r["direction"] == "lent" and not r["is_settled"] and r["remaining"] > 0]
    owed.sort(key=lambda r: (r["date"], r["id"]))
    return [
        {"id": r["id"], "person": r["person"], "remaining": r["remaining"], "date": r["date"], "days_ago": (on - r["date"]).days}
        for r in owed[:5]
    ]
