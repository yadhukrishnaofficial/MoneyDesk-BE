"""Payday split: income divided into parts such as Needs / Wants / Savings."""

from __future__ import annotations

from django.db import transaction as db_transaction
from django.db.models import Sum

from .models import Category, PaySplitPart


SAVINGS_CATEGORY = "savings"


def parts(user):
    return PaySplitPart.objects.filter(user=user).prefetch_related("categories")


def save_percent(user) -> int:
    """The share of each salary the split sets aside (its Save parts)."""
    return parts(user).filter(kind=PaySplitPart.Kind.SAVE).aggregate(t=Sum("percent"))["t"] or 0


@db_transaction.atomic
def replace_parts(user, rows: list[dict]) -> None:
    """Replaces the whole split. Each category can belong to one spend part only."""
    PaySplitPart.objects.filter(user=user).delete()
    for position, row in enumerate(rows):
        part = PaySplitPart.objects.create(
            user=user, name=row["name"], percent=row["percent"], kind=row["kind"], position=position
        )
        if row["kind"] == PaySplitPart.Kind.SPEND and row.get("category_ids"):
            part.categories.set(Category.objects.filter(id__in=row["category_ids"], type="expense"))


def overview(user, snap: dict) -> dict:
    """This cycle's split: what each part gets from the income so far and what has been spent from it."""
    income = snap["budget"]["income"]
    expenses = snap["in_cycle"].filter(type="expense")
    by_category = dict(expenses.order_by().values("category_id").annotate(t=Sum("amount")).values_list("category_id", "t"))
    rows, assigned = [], set()
    for part in parts(user):
        ids = [c.id for c in part.categories.all()]
        assigned.update(ids)
        share = income * part.percent // 100
        spent = sum(by_category.get(i, 0) for i in ids) if part.kind == PaySplitPart.Kind.SPEND else 0
        rows.append(
            {
                "id": part.id,
                "name": part.name,
                "percent": part.percent,
                "kind": part.kind,
                "category_ids": ids,
                "amount": share,
                "spent": spent,
                "left": share - spent,
            }
        )
    return {
        "income": income,
        "parts": rows,
        "total_percent": sum(r["percent"] for r in rows),
        # Spending in categories that no part covers. Money moved into savings or
        # investments is not spending, so it never counts here unless a part claims it.
        "unassigned_spent": sum(
            t for c, t in by_category.items() if c not in assigned and c != SAVINGS_CATEGORY
        ),
    }
