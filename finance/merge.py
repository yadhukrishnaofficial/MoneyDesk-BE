"""
Moving a guest's data into an existing account when the guest signs in to it.

Guest data usually describes the same real money as the account, so the merge avoids counting
anything twice:

* Accounts are matched by name (case-insensitive, archived included). A matched guest account's
  movements go to the existing account and its opening balance is dropped (the existing account
  already has one), as are balance corrections made against it. Unmatched guest accounts are added
  as new accounts with their opening balance.
* Automatic salary records are dropped when the account already has a salary set-up (it records
  its own salary). Without one, the guest's salary set-up moves over.
* Commitments are matched by name and repeat type. A matched bill keeps the existing one; the
  guest's payments and skips move to it unless that occurrence is already paid or skipped.
* Transactions, lending records, savings goals and net worth items move over. A category budget
  moves only if the account has none for that category. Feature toggles the guest switched on are
  switched on for the account.

Nothing here is sent anywhere: it runs in one database transaction, and the guest user is deleted
at the end.
"""

from django.db import transaction as db_transaction
from django.db.models import Max

from accounts.models import Preferences

from .models import (
    Account,
    CategoryBudget,
    Commitment,
    CommitmentSkip,
    LendingRecord,
    NetWorthItem,
    PaySplitPart,
    RecurringRule,
    SalaryProfile,
    SavingsGoal,
    SharedExpense,
    SharedPerson,
    SharedSettlement,
    SharedShare,
    Transaction,
    TransactionLeg,
    TransactionType,
)

FEATURE_FIELDS = [
    "feature_save_first",
    "feature_budgets",
    "feature_goals",
    "feature_net_worth",
    "feature_lending",
    "feature_insights",
    "feature_payday_split",
    "feature_recurring",
    "feature_shared",
]


def _key(name):
    return name.strip().casefold()


@db_transaction.atomic
def merge_guest_into(guest, user):
    """Moves ``guest``'s data to ``user`` and deletes the guest. Returns counts for a summary message."""
    if not guest.is_guest or guest.pk == user.pk:
        raise ValueError("Only a different guest user can be merged.")

    summary = {"transactions": 0, "accounts_added": 0, "accounts_combined": 0, "commitments": 0, "planner_items": 0}
    target_profile = SalaryProfile.objects.filter(user=user).first()
    guest_profile = SalaryProfile.objects.filter(user=guest).first()

    # --- Accounts -------------------------------------------------------------------------------
    existing = {_key(a.name): a for a in Account.objects.filter(user=user)}
    next_order = (Account.objects.filter(user=user).aggregate(m=Max("sort_order"))["m"] or 0) + 1
    combined = {}  # guest account id -> existing account
    for account in Account.objects.filter(user=guest).order_by("sort_order", "id"):
        match = existing.get(_key(account.name))
        if match:
            combined[account.pk] = match
        else:
            account.user = user
            account.sort_order = next_order
            next_order += 1
            account.save(update_fields=["user", "sort_order"])
            existing[_key(account.name)] = account
            summary["accounts_added"] += 1
    summary["accounts_combined"] = len(combined)

    # --- Transactions ---------------------------------------------------------------------------
    guest_txns = Transaction.objects.filter(user=guest)
    if target_profile:
        # The account records its own salary on its paydays.
        guest_txns.filter(source=Transaction.Source.SALARY).delete()
    if combined:
        # Corrections were relative to the guest's own opening balance, which is dropped.
        guest_txns.filter(type=TransactionType.ADJUSTMENT, legs__account_id__in=combined.keys()).delete()
        for guest_account_id, target_account in combined.items():
            TransactionLeg.objects.filter(account_id=guest_account_id).update(account=target_account)

    # --- Commitments ----------------------------------------------------------------------------
    existing_commitments = {
        (_key(c.name), c.recurrence): c for c in Commitment.objects.filter(user=user, is_active=True)
    }
    for commitment in Commitment.objects.filter(user=guest):
        match = existing_commitments.get((_key(commitment.name), commitment.recurrence))
        if not match:
            commitment.user = user
            commitment.save(update_fields=["user"])
            summary["commitments"] += 1
            continue
        paid = set(match.payments.values_list("commitment_due_date", flat=True))
        skipped = set(match.skips.values_list("due_date", flat=True))
        for payment in commitment.payments.all():
            if payment.commitment_due_date in paid or payment.commitment_due_date in skipped:
                payment.delete()  # already settled in the account
            else:
                payment.commitment = match
                payment.save(update_fields=["commitment"])
        for skip in commitment.skips.all():
            if skip.due_date not in paid and skip.due_date not in skipped:
                CommitmentSkip.objects.create(commitment=match, due_date=skip.due_date)
        commitment.delete()

    summary["transactions"] = Transaction.objects.filter(user=guest).update(user=user)

    # --- Salary set-up --------------------------------------------------------------------------
    if guest_profile and not target_profile:
        guest_profile.user = user
        if guest_profile.salary_account_id in combined:
            guest_profile.salary_account = combined[guest_profile.salary_account_id]
        guest_profile.save(update_fields=["user", "salary_account"])

    # --- Planner tools --------------------------------------------------------------------------
    for model in (LendingRecord, SavingsGoal, NetWorthItem):
        summary["planner_items"] += model.objects.filter(user=guest).update(user=user)
    taken = set(CategoryBudget.objects.filter(user=user).values_list("category_id", flat=True))
    summary["planner_items"] += CategoryBudget.objects.filter(user=guest).exclude(category_id__in=taken).update(user=user)

    # --- Repeating entries, payday split, shared expenses -----------------------------------------
    for rule in RecurringRule.objects.filter(user=guest):
        rule.user = user
        if rule.account_id in combined:
            rule.account = combined[rule.account_id]
        rule.save(update_fields=["user", "account"])
        summary["planner_items"] += 1
    if not PaySplitPart.objects.filter(user=user).exists():
        PaySplitPart.objects.filter(user=guest).update(user=user)
    people = {_key(p.name): p for p in SharedPerson.objects.filter(user=user)}
    for person in SharedPerson.objects.filter(user=guest):
        match = people.get(_key(person.name))
        if match:  # same name: one person
            SharedShare.objects.filter(person=person).update(person=match)
            SharedSettlement.objects.filter(person=person).update(person=match)
            SharedExpense.objects.filter(paid_by=person).update(paid_by=match)
            person.delete()
        else:
            person.user = user
            person.save(update_fields=["user"])
    summary["planner_items"] += SharedExpense.objects.filter(user=guest).update(user=user)
    SharedSettlement.objects.filter(user=guest).update(user=user)

    guest_prefs = Preferences.objects.filter(user=guest).first()
    if guest_prefs:
        prefs, _ = Preferences.objects.get_or_create(user=user)
        turned_on = [f for f in FEATURE_FIELDS if getattr(guest_prefs, f) and not getattr(prefs, f)]
        for field in turned_on:
            setattr(prefs, field, True)
        if turned_on:
            prefs.save(update_fields=turned_on)

    # Whatever is left (combined accounts, the guest's salary set-up, duplicate budgets) goes with the guest.
    guest.delete()
    return summary
