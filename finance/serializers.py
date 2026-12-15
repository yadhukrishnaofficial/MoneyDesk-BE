from rest_framework import serializers

from .models import (
    MAX_AMOUNT,
    Account,
    Category,
    CategoryBudget,
    Commitment,
    LendingRecord,
    NetWorthItem,
    PaySplitPart,
    RecurringRule,
    SalaryComponent,
    SalaryProfile,
    SavingsGoal,
    SharedSettlement,
    Transaction,
)
from . import services

amount_field = lambda: serializers.IntegerField(min_value=1, max_value=MAX_AMOUNT)  # noqa: E731


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "type", "icon", "color", "is_user_selectable"]


class PaymentSerializer(serializers.Serializer):
    """Part of an income or expense in one account."""

    account_id = serializers.IntegerField()
    amount = amount_field()


class LegSerializer(serializers.Serializer):
    account_id = serializers.IntegerField()
    account_name = serializers.CharField(source="account.name")
    amount = serializers.IntegerField()  # signed: negative = out of the account


class TransactionSerializer(serializers.ModelSerializer):
    """
    Income and expenses. ``payments`` says which account(s) the money came
    from or went to ([{accountId, amount}], adding up to ``amount``); it can be
    left out when the user has a single account. Transfers, lending and
    balance corrections are created through their own endpoints and are
    read-only here.
    """

    type = serializers.ChoiceField(choices=["income", "expense"])
    amount = amount_field()
    category_id = serializers.PrimaryKeyRelatedField(source="category", queryset=Category.objects.all())
    commitment_id = serializers.PrimaryKeyRelatedField(source="commitment", read_only=True)
    payments = PaymentSerializer(many=True, write_only=True, required=False)
    legs = LegSerializer(many=True, read_only=True)

    class Meta:
        model = Transaction
        fields = [
            "id",
            "type",
            "amount",
            "category_id",
            "description",
            "note",
            "date",
            "source",
            "commitment_id",
            "payments",
            "legs",
        ]
        read_only_fields = ["id", "source", "commitment_id"]
        # Optional for quick entry: an empty description becomes the category name.
        extra_kwargs = {"description": {"required": False, "allow_blank": True}}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["type"] = instance.type  # read side includes transfer / lending / adjustment
        # Why it can't be edited or deleted on the Transactions page (None when it can).
        data["locked_reason"] = services.locked_reason(instance)
        return data

    def validate_description(self, value):
        return value.strip()

    def validate_date(self, value):
        if value > services.today():
            raise serializers.ValidationError("Date can't be in the future.")
        profile = self.context.get("profile")
        if profile and value < profile.balance_anchor_date:
            raise serializers.ValidationError(
                f"This is before you started tracking on {profile.balance_anchor_date:%d %b %Y}. "
                "Your starting balance already includes it."
            )
        return value

    def validate(self, attrs):
        category = attrs["category"]
        if category.type != attrs["type"]:
            raise serializers.ValidationError({"category_id": ["Choose a category that matches the transaction type."]})
        if not category.is_user_selectable:
            raise serializers.ValidationError({"category_id": ["Salary is recorded automatically from your salary settings."]})
        if not attrs.get("description"):
            attrs["description"] = category.name
        return attrs


class CommitmentOccurrenceSerializer(serializers.Serializer):
    """A commitment as it applies to the current cycle (see services.cycle_commitments)."""

    id = serializers.IntegerField()
    name = serializers.CharField()
    kind = serializers.CharField()
    amount = serializers.IntegerField()
    due_date = serializers.DateField()
    first_due_date = serializers.DateField()
    status = serializers.CharField()
    paid_on = serializers.DateField(allow_null=True)
    payment_counted = serializers.BooleanField(allow_null=True)
    recurrence = serializers.CharField()
    category_id = serializers.CharField()
    note = serializers.CharField(allow_blank=True)


class CommitmentCreateSerializer(serializers.ModelSerializer):
    amount = amount_field()

    class Meta:
        model = Commitment
        fields = ["name", "kind", "amount", "due_date", "recurrence", "note"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Give this commitment a name.")
        return value


class CommitmentUpdateSerializer(CommitmentCreateSerializer):
    """PATCH: edit any field. is_active=false stops a commitment from repeating."""

    class Meta(CommitmentCreateSerializer.Meta):
        fields = CommitmentCreateSerializer.Meta.fields + ["is_active"]


class CommitmentStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["paid", "unpaid", "skipped"])
    # When it was paid; defaults to today. Earlier than the start of balance
    # tracking means the starting balance already reflects it.
    paid_on = serializers.DateField(required=False)
    # Account it was paid from; defaults to the salary account.
    account_id = serializers.IntegerField(required=False)


class SalaryComponentSerializer(serializers.ModelSerializer):
    amount = amount_field()

    class Meta:
        model = SalaryComponent
        fields = ["name", "kind", "amount"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name this line.")
        return value


def clean_account_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise serializers.ValidationError("Name this account, e.g. SBI or Cash in hand.")
    return value


class StartingAccountSerializer(serializers.Serializer):
    """An account and the money in it right now (salary set-up)."""

    name = serializers.CharField(max_length=40)
    kind = serializers.ChoiceField(choices=Account.Kind.choices, default=Account.Kind.BANK)
    balance = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT)
    is_salary_account = serializers.BooleanField(default=False)

    def validate_name(self, value):
        return clean_account_name(value)


class SalarySettingsSerializer(serializers.ModelSerializer):
    components = SalaryComponentSerializer(many=True)
    save_first_percent = serializers.IntegerField(min_value=0, max_value=90, required=False)
    # Set-up only: every account and what it holds now.
    accounts = StartingAccountSerializer(many=True, write_only=True, required=False)
    # Set-up only, on salary day: today's salary is already in those balances.
    includes_payday = serializers.BooleanField(write_only=True, required=False, default=False)
    salary_account_id = serializers.IntegerField(required=False, allow_null=True)

    class Meta:
        model = SalaryProfile
        fields = [
            "monthly_salary",
            "salary_day",
            "employer",
            "save_first_percent",
            "components",
            "accounts",
            "includes_payday",
            "salary_account_id",
            "balance_anchor_date",
            "anchor_includes_payday",
        ]
        read_only_fields = ["monthly_salary", "balance_anchor_date", "anchor_includes_payday"]
        extra_kwargs = {"salary_day": {"min_value": 1, "max_value": 31}}

    def validate_components(self, value):
        if not any(c["kind"] == SalaryComponent.Kind.EARNING for c in value):
            raise serializers.ValidationError("Add at least one earning, such as basic salary.")
        if len(value) > 20:
            raise serializers.ValidationError("Use at most 20 lines.")
        take_home = services.take_home(value)
        if take_home <= 0:
            raise serializers.ValidationError("Deductions can't be more than earnings.")
        if take_home > MAX_AMOUNT:
            raise serializers.ValidationError("That salary looks too large.")
        return value

    def validate_accounts(self, value):
        if not 1 <= len(value) <= 10:
            raise serializers.ValidationError("Add between 1 and 10 accounts.")
        names = [a["name"].lower() for a in value]
        if len(set(names)) != len(names):
            raise serializers.ValidationError("Give each account a different name.")
        if sum(a["is_salary_account"] for a in value) > 1:
            raise serializers.ValidationError("Choose one account for your salary.")
        return value

    def validate(self, attrs):
        if self.instance is None and not attrs.get("accounts"):
            raise serializers.ValidationError({"accounts": ["Add the accounts you use and how much is in each right now."]})
        return attrs


class CycleSerializer(serializers.Serializer):
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    next_salary_date = serializers.DateField()
    total_days = serializers.IntegerField()
    days_elapsed = serializers.IntegerField()
    days_remaining = serializers.IntegerField()


# --- Planner tools ---------------------------------------------------------------


class CategoryBudgetSerializer(serializers.ModelSerializer):
    category_id = serializers.PrimaryKeyRelatedField(
        source="category", queryset=Category.objects.filter(type="expense", is_user_selectable=True)
    )
    monthly_limit = amount_field()

    class Meta:
        model = CategoryBudget
        fields = ["id", "category_id", "monthly_limit"]

    def validate_category_id(self, category):
        user = self.context["request"].user
        clash = CategoryBudget.objects.filter(user=user, category=category)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError("This category already has a budget.")
        return category


class SavingsGoalSerializer(serializers.ModelSerializer):
    target_amount = amount_field()
    saved_amount = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT, required=False)

    class Meta:
        model = SavingsGoal
        fields = ["id", "name", "target_amount", "saved_amount", "target_date"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name this goal.")
        return value


class NetWorthItemSerializer(serializers.ModelSerializer):
    amount = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT * 100)

    class Meta:
        model = NetWorthItem
        fields = ["id", "kind", "name", "amount", "updated_at"]
        read_only_fields = ["updated_at"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name this item.")
        return value


class LendingRecordSerializer(serializers.ModelSerializer):
    """
    ``account_id`` (create only): the account the money left (lent) or went
    into (borrowed). Leave it out to keep the record as a note only.
    """

    amount = amount_field()
    account_id = serializers.IntegerField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = LendingRecord
        fields = ["id", "direction", "person", "amount", "date", "note", "is_settled", "account_id"]

    def validate_person(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Who is this with?")
        return value

    def validate_date(self, value):
        if value > services.today():
            raise serializers.ValidationError("Date can't be in the future.")
        return value


class RepaymentSerializer(serializers.Serializer):
    amount = amount_field()
    date = serializers.DateField()
    account_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_date(self, value):
        if value > services.today():
            raise serializers.ValidationError("Date can't be in the future.")
        return value


# --- Accounts -------------------------------------------------------------------


class AccountCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    kind = serializers.ChoiceField(choices=Account.Kind.choices, default=Account.Kind.BANK)
    balance = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT)

    def validate_name(self, value):
        return clean_account_name(value)


class AccountUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40, required=False)
    kind = serializers.ChoiceField(choices=Account.Kind.choices, required=False)
    is_archived = serializers.BooleanField(required=False)

    def validate_name(self, value):
        return clean_account_name(value)


class BalanceCorrectionSerializer(serializers.Serializer):
    """What the account really holds right now."""

    balance = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT)


class TransferSerializer(serializers.Serializer):
    from_account_id = serializers.IntegerField()
    to_account_id = serializers.IntegerField()
    amount = amount_field()
    date = serializers.DateField()
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")

    def validate_date(self, value):
        if value > services.today():
            raise serializers.ValidationError("Date can't be in the future.")
        profile = self.context.get("profile")
        if profile and value < profile.balance_anchor_date:
            raise serializers.ValidationError("This is before you started tracking.")
        return value


def _not_future_or_before_tracking(value, context):
    if value > services.today():
        raise serializers.ValidationError("Date can't be in the future.")
    profile = context.get("profile")
    if profile and value < profile.balance_anchor_date:
        raise serializers.ValidationError("This is before you started tracking.")
    return value


class RecurringRuleSerializer(serializers.ModelSerializer):
    """
    Write: type, amount, categoryId, description, note, accountId (null = salary account), frequency,
    startDate (the first date; for monthly rules its day of the month repeats). Read adds nextDate and isActive.
    """

    type = serializers.ChoiceField(choices=["income", "expense"])
    amount = amount_field()
    category_id = serializers.PrimaryKeyRelatedField(source="category", queryset=Category.objects.all())
    account_id = serializers.IntegerField(required=False, allow_null=True)
    account_name = serializers.CharField(source="account.name", read_only=True, default=None)
    start_date = serializers.DateField(write_only=True, required=False)

    class Meta:
        model = RecurringRule
        fields = [
            "id",
            "type",
            "amount",
            "category_id",
            "description",
            "note",
            "account_id",
            "account_name",
            "frequency",
            "day_of_month",
            "start_date",
            "next_date",
            "is_active",
        ]
        read_only_fields = ["id", "day_of_month", "next_date"]
        extra_kwargs = {"description": {"required": False, "allow_blank": True}}

    def validate_start_date(self, value):
        profile = self.context.get("profile")
        if profile and value < profile.balance_anchor_date:
            raise serializers.ValidationError("Choose a date on or after the day you started tracking.")
        return value

    def validate_account_id(self, value):
        if value is not None and not Account.objects.filter(pk=value, user=self.context["user"]).exists():
            raise serializers.ValidationError("Choose one of your accounts.")
        return value

    def validate(self, attrs):
        if self.instance is None and "start_date" not in attrs:
            raise serializers.ValidationError({"start_date": ["Choose the first date."]})
        type_ = attrs.get("type", getattr(self.instance, "type", None))
        category = attrs.get("category", getattr(self.instance, "category", None))
        if "type" in attrs or "category" in attrs:
            if category.type != type_ or not category.is_user_selectable:
                raise serializers.ValidationError({"category_id": ["Choose a category that matches the type."]})
        if ("description" in attrs or self.instance is None) and not attrs.get("description", "").strip():
            attrs["description"] = category.name
        if start := attrs.pop("start_date", None):
            attrs["next_date"] = start
            attrs["day_of_month"] = start.day
        return attrs


class PaySplitPartSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=40)
    percent = serializers.IntegerField(min_value=1, max_value=100)
    kind = serializers.ChoiceField(choices=PaySplitPart.Kind.choices)
    category_ids = serializers.ListField(child=serializers.CharField(), required=False, default=list)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name this part.")
        return value


class PaySplitSerializer(serializers.Serializer):
    parts = PaySplitPartSerializer(many=True)

    def validate_parts(self, parts):
        if not 1 <= len(parts) <= 8:
            raise serializers.ValidationError("Use between 1 and 8 parts.")
        if sum(p["percent"] for p in parts) != 100:
            raise serializers.ValidationError("The parts must add up to 100%.")
        names = [p["name"].casefold() for p in parts]
        if len(set(names)) != len(names):
            raise serializers.ValidationError("Give each part a different name.")
        seen = [c for p in parts if p["kind"] == "spend" for c in p["category_ids"]]
        if len(set(seen)) != len(seen):
            raise serializers.ValidationError("Put each category in one part only.")
        return parts


class SharedPersonSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=60)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter a name.")
        return value


class SharedShareSerializer(serializers.Serializer):
    person_id = serializers.IntegerField(allow_null=True)  # null = your own share
    amount = serializers.IntegerField(min_value=0, max_value=MAX_AMOUNT)


class SharedExpenseSerializer(serializers.Serializer):
    description = serializers.CharField(max_length=80)
    amount = amount_field()
    date = serializers.DateField()
    paid_by_id = serializers.IntegerField(required=False, allow_null=True)  # null = you paid
    category_id = serializers.PrimaryKeyRelatedField(
        source="category", queryset=Category.objects.filter(type="expense"), required=False, allow_null=True
    )
    account_id = serializers.IntegerField(required=False, allow_null=True)
    shares = SharedShareSerializer(many=True)

    def validate_description(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("What was it for?")
        return value

    def validate_date(self, value):
        return _not_future_or_before_tracking(value, self.context)


class SharedSettlementSerializer(serializers.Serializer):
    person_id = serializers.IntegerField()
    direction = serializers.ChoiceField(choices=SharedSettlement.Direction.choices)
    amount = amount_field()
    date = serializers.DateField()
    account_id = serializers.IntegerField(required=False, allow_null=True)

    def validate_date(self, value):
        return _not_future_or_before_tracking(value, self.context)
