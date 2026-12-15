"""
Financial records.

Money is stored as integer MINOR units (paise for INR): ₹35,000.00 → 3500000.
This matches the frontend contract and keeps arithmetic exact.
"""

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

MAX_AMOUNT = 10_000_000 * 100  # ₹1 crore in paise


class TransactionType(models.TextChoices):
    INCOME = "income", "Income"
    EXPENSE = "expense", "Expense"
    # Money moving between the user's own accounts; not spending or income.
    TRANSFER = "transfer", "Transfer"
    # Money lent to or borrowed from someone, and repayments.
    LENDING = "lending", "Lending"
    # Correction when an account's real balance differs from the tracked one.
    ADJUSTMENT = "adjustment", "Balance correction"


class Category(models.Model):
    """
    Shared reference categories (seeded by migration). The primary key is a
    stable slug such as "groceries", used directly as the API id.
    """

    id = models.SlugField(max_length=40, primary_key=True)
    name = models.CharField(max_length=60)
    type = models.CharField(max_length=10, choices=TransactionType.choices)
    icon = models.CharField(max_length=30)
    color = models.CharField(max_length=20, help_text="Design-token name, e.g. chart-1")
    sort_order = models.PositiveSmallIntegerField(default=0)
    # False for categories the system manages (e.g. salary), which users
    # cannot pick when adding a transaction.
    is_user_selectable = models.BooleanField(default=True)

    class Meta:
        ordering = ["type", "sort_order", "name"]
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Account(models.Model):
    """
    A place money is kept: a bank account (Canara, SBI, …), cash in hand or
    a wallet. Its balance is ``opening_balance`` (money in it when tracking
    started, or when the account was added) plus every counted money
    movement on it (see TransactionLeg).
    """

    class Kind(models.TextChoices):
        BANK = "bank", "Bank account"
        CASH = "cash", "Cash"
        WALLET = "wallet", "Wallet / UPI"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="money_accounts")
    name = models.CharField(max_length=40)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.BANK)
    opening_balance = models.BigIntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(MAX_AMOUNT)])
    is_archived = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["is_archived", "sort_order", "id"]

    def __str__(self):
        return self.name


class SalaryProfile(models.Model):
    """
    The user's salary set-up. Required before budgets can be calculated.

    ``monthly_salary`` is the take-home pay credited on each salary day: the
    sum of earning components minus deductions (see SalaryComponent).

    Balance tracking starts on ``balance_anchor_date``: each account's
    ``opening_balance`` is what it held then. Only transactions after that
    point move balances; older ones are history.
    """

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="salary_profile")
    monthly_salary = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    salary_day = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(31)])
    employer = models.CharField(max_length=100, blank=True)
    balance_anchor_date = models.DateField()
    # Moment the balance was entered. Same-day transactions recorded before
    # it are already reflected in the amount. Null means start of the day.
    balance_anchor_at = models.DateTimeField(null=True, blank=True)
    # When the anchor date is a salary day: True if that day's salary was
    # already in the balance the user entered (so it isn't added again).
    anchor_includes_payday = models.BooleanField(default=False)
    # "Save first": share of each salary set aside before the daily limit.
    save_first_percent = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(90)])
    # Where the salary is credited.
    salary_account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Salary profile for {self.user}"


class SalaryComponent(models.Model):
    """One line of the salary: an earning (basic, HRA, allowance) or a deduction (PF, tax)."""

    class Kind(models.TextChoices):
        EARNING = "earning", "Earning"
        DEDUCTION = "deduction", "Deduction"

    profile = models.ForeignKey(SalaryProfile, on_delete=models.CASCADE, related_name="components")
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.EARNING)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self):
        return self.name


class Commitment(models.Model):
    """
    Money that is already spoken for: rent, EMIs, bills, subscriptions, savings.

    A monthly commitment repeats on the day-of-month of ``due_date`` (clamped
    to short months) from ``due_date`` onwards. A one-time commitment occurs
    only on ``due_date``. Paid status is per occurrence — see Transaction.
    """

    class Kind(models.TextChoices):
        RENT = "rent", "Rent"
        EMI = "emi", "EMI / loan"
        BILL = "bill", "Bill"
        SUBSCRIPTION = "subscription", "Subscription"
        SAVINGS = "savings", "Savings"

    class Recurrence(models.TextChoices):
        MONTHLY = "monthly", "Every month"
        ONCE = "once", "One time"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="commitments")
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    recurrence = models.CharField(max_length=10, choices=Recurrence.choices, default=Recurrence.MONTHLY)
    due_date = models.DateField(help_text="First (or only) due date")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="+")
    note = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="commitment_amount_positive")]

    def __str__(self):
        return self.name


class CommitmentSkip(models.Model):
    """
    One occurrence of a commitment the user chose not to pay (e.g. an EMI
    postponed this month). A skipped occurrence isn't reserved; nothing is
    carried over to the next month.
    """

    commitment = models.ForeignKey(Commitment, on_delete=models.CASCADE, related_name="skips")
    due_date = models.DateField(help_text="The occurrence that was skipped")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["commitment", "due_date"], name="one_skip_per_occurrence")]

    def __str__(self):
        return f"{self.commitment} skipped {self.due_date}"


class Transaction(models.Model):
    class Source(models.TextChoices):
        MANUAL = "manual", "Added by user"
        SALARY = "salary", "Salary (automatic)"
        COMMITMENT = "commitment", "Commitment payment"
        RECURRING = "recurring", "Repeating (automatic)"
        SHARED = "shared", "Shared expense"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="transactions")
    type = models.CharField(max_length=10, choices=TransactionType.choices)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    # Required for income and expenses; empty for transfers, lending and corrections.
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=80)
    note = models.CharField(max_length=200, blank=True)
    date = models.DateField()
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.MANUAL)
    # Set when this payment settles one occurrence of a commitment.
    commitment = models.ForeignKey(Commitment, null=True, blank=True, on_delete=models.CASCADE, related_name="payments")
    commitment_due_date = models.DateField(null=True, blank=True)
    # Added automatically by a repeating rule (one per rule per date).
    recurring_rule = models.ForeignKey(
        "RecurringRule", null=True, blank=True, on_delete=models.SET_NULL, related_name="transactions"
    )
    # Your share and the money you fronted for others, when you paid a shared expense.
    shared_expense = models.ForeignKey(
        "SharedExpense", null=True, blank=True, on_delete=models.CASCADE, related_name="transactions"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
        indexes = [models.Index(fields=["user", "date"])]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="transaction_amount_positive"),
            # One payment per commitment occurrence.
            models.UniqueConstraint(
                fields=["commitment", "commitment_due_date"],
                condition=Q(commitment__isnull=False),
                name="one_payment_per_commitment_occurrence",
            ),
            models.UniqueConstraint(
                fields=["recurring_rule", "date"],
                condition=Q(recurring_rule__isnull=False),
                name="one_transaction_per_rule_date",
            ),
            # One automatic salary record per user per payday.
            models.UniqueConstraint(
                fields=["user", "date"],
                condition=Q(source="salary"),
                name="one_salary_record_per_payday",
            ),
        ]

    def __str__(self):
        return f"{self.description} ({self.amount})"


class TransactionLeg(models.Model):
    """
    How a transaction moves money in one account. Signed: negative takes
    money out, positive puts it in. An expense paid partly in cash and partly
    from a bank has two legs; a transfer has one out and one in.
    """

    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name="legs")
    account = models.ForeignKey(Account, on_delete=models.RESTRICT, related_name="legs")
    amount = models.BigIntegerField()

    class Meta:
        ordering = ["id"]
        constraints = [models.CheckConstraint(condition=~Q(amount=0), name="leg_amount_nonzero")]

    def __str__(self):
        return f"{self.account}: {self.amount}"


# --- Optional planner tools (each can be switched on in Settings → Features) ---


class CategoryBudget(models.Model):
    """A monthly spending limit for one expense category."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="category_budgets")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="+")
    monthly_limit = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "category"], name="one_budget_per_category")]


class SavingsGoal(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="savings_goals")
    name = models.CharField(max_length=60)
    target_amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    saved_amount = models.BigIntegerField(default=0, validators=[MinValueValidator(0), MaxValueValidator(MAX_AMOUNT)])
    target_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class NetWorthItem(models.Model):
    """Something the user owns (asset) or owes (liability), for net worth."""

    class Kind(models.TextChoices):
        ASSET = "asset", "Asset"
        LIABILITY = "liability", "Liability"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="net_worth_items")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=60)
    amount = models.BigIntegerField(validators=[MinValueValidator(0), MaxValueValidator(MAX_AMOUNT * 100)])
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind", "-amount", "id"]


class LendingRecord(models.Model):
    """Money lent to someone, or borrowed from someone."""

    class Direction(models.TextChoices):
        LENT = "lent", "I lent"
        BORROWED = "borrowed", "I borrowed"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lending_records")
    direction = models.CharField(max_length=10, choices=Direction.choices)
    person = models.CharField(max_length=60)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    date = models.DateField()
    note = models.CharField(max_length=200, blank=True)
    is_settled = models.BooleanField(default=False)
    # The money movement when the loan was made from (or into) an account.
    # Empty for records kept as a note only.
    transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["is_settled", "-date", "-id"]


class LendingRepayment(models.Model):
    """Part or all of a lending record paid back, optionally into/out of an account."""

    record = models.ForeignKey(LendingRecord, on_delete=models.CASCADE, related_name="repayments")
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    date = models.DateField()
    transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "id"]


class RecurringRule(models.Model):
    """Income or an expense added automatically on a schedule (side income, SIP, auto-debits)."""

    class Frequency(models.TextChoices):
        MONTHLY = "monthly", "Every month"
        WEEKLY = "weekly", "Every week"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="recurring_rules")
    type = models.CharField(max_length=10, choices=[("income", "Income"), ("expense", "Expense")])
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=80)
    note = models.CharField(max_length=200, blank=True)
    # Empty: the salary (default) account.
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    frequency = models.CharField(max_length=10, choices=Frequency.choices, default=Frequency.MONTHLY)
    # Monthly: day of the month (29–31 fall on the last day in shorter months).
    day_of_month = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(31)])
    # The next date a transaction is due to be added.
    next_date = models.DateField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_active", "next_date", "id"]

    def __str__(self):
        return f"{self.description} ({self.frequency})"


class PaySplitPart(models.Model):
    """One part of the payday split, e.g. Needs 50% (spend) or Savings 20% (save)."""

    class Kind(models.TextChoices):
        SAVE = "save", "Save"
        SPEND = "spend", "Spend"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pay_split_parts")
    name = models.CharField(max_length=40)
    percent = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(100)])
    kind = models.CharField(max_length=5, choices=Kind.choices)
    # Spend parts: spending in these categories counts against this part.
    categories = models.ManyToManyField(Category, blank=True, related_name="+")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.name} {self.percent}%"


class SharedPerson(models.Model):
    """Someone you share costs with (a partner, a roommate). A name only; they don't need an account."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_people")
    name = models.CharField(max_length=60)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [models.UniqueConstraint(fields=["user", "name"], name="unique_shared_person_name")]

    def __str__(self):
        return self.name


class SharedExpense(models.Model):
    """A cost split between you and others. paid_by empty = you paid."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_expenses")
    description = models.CharField(max_length=80)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    date = models.DateField()
    paid_by = models.ForeignKey(SharedPerson, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]


class SharedShare(models.Model):
    """One person's part of a shared expense. person empty = your own share."""

    expense = models.ForeignKey(SharedExpense, on_delete=models.CASCADE, related_name="shares")
    person = models.ForeignKey(SharedPerson, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    amount = models.BigIntegerField(validators=[MinValueValidator(0), MaxValueValidator(MAX_AMOUNT)])

    class Meta:
        ordering = ["id"]


class SharedSettlement(models.Model):
    """Settling up: they paid you back, or you paid them."""

    class Direction(models.TextChoices):
        THEY_PAID = "they_paid", "They paid me"
        I_PAID = "i_paid", "I paid them"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shared_settlements")
    person = models.ForeignKey(SharedPerson, on_delete=models.CASCADE, related_name="settlements")
    direction = models.CharField(max_length=10, choices=Direction.choices)
    amount = models.BigIntegerField(validators=[MinValueValidator(1), MaxValueValidator(MAX_AMOUNT)])
    date = models.DateField()
    transaction = models.OneToOneField(Transaction, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]
