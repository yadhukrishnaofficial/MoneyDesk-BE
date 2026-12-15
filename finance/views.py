import csv
import io
from contextlib import contextmanager
from datetime import date

from django.http import HttpResponse
from django.db import transaction as db_transaction
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import ledger, recurring, services, shared, split
from accounts.models import Preferences

from .models import (
    Account,
    Category,
    CategoryBudget,
    Commitment,
    LendingRecord,
    NetWorthItem,
    RecurringRule,
    SavingsGoal,
    SharedExpense,
    SharedPerson,
    SharedSettlement,
    Transaction,
)
from .serializers import (
    AccountCreateSerializer,
    AccountUpdateSerializer,
    BalanceCorrectionSerializer,
    CategoryBudgetSerializer,
    CategorySerializer,
    CommitmentCreateSerializer,
    CommitmentOccurrenceSerializer,
    CommitmentStatusSerializer,
    CommitmentUpdateSerializer,
    CycleSerializer,
    LendingRecordSerializer,
    NetWorthItemSerializer,
    RepaymentSerializer,
    SalarySettingsSerializer,
    SavingsGoalSerializer,
    TransactionSerializer,
    TransferSerializer,
    RecurringRuleSerializer,
    PaySplitSerializer,
    SharedPersonSerializer,
    SharedExpenseSerializer,
    SharedSettlementSerializer,
)


@contextmanager
def ledger_errors():
    """Turns ledger.LedgerError into a 400 with the message on its field."""
    try:
        yield
    except ledger.LedgerError as exc:
        raise ValidationError({exc.field: [str(exc)]}) from exc


class SalaryNotConfigured(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "Set up your salary first."
    default_code = "salary_not_configured"


def require_profile(user):
    profile = services.get_salary_profile(user)
    if profile is None:
        raise SalaryNotConfigured()
    return profile


def preferences(user) -> Preferences:
    return Preferences.objects.get_or_create(user=user)[0]


def save_percent(user, profile, prefs=None) -> int:
    """The payday split's Save parts when that feature is on; otherwise save first's %, when on."""
    prefs = prefs or preferences(user)
    if prefs.feature_payday_split and (percent := split.save_percent(user)):
        return percent
    return profile.save_first_percent if prefs.feature_save_first else 0


def catch_up(user, profile, on=None):
    """Records due salary and repeating entries before anything is read."""
    if profile is None:
        return
    on = on or services.today()
    services.ensure_salary_recorded(profile, on)
    if preferences(user).feature_recurring:
        recurring.run(user, profile, on)


def snapshot(user, profile, on=None):
    catch_up(user, profile, on)
    return services.cycle_snapshot(user, profile, on, save_percent=save_percent(user, profile))


def current_cycle(profile, on=None):
    return services.budget.get_salary_cycle(on or services.today(), profile.salary_day)


def paginated(results):
    """Unpaginated collections in the same envelope as paginated ones."""
    return {"count": len(results), "next": None, "previous": None, "results": results}


class CategoryListView(generics.ListAPIView):
    """GET /categories/ — shared reference data."""

    serializer_class = CategorySerializer
    queryset = Category.objects.all()
    pagination_class = None


class TransactionListCreateView(generics.ListCreateAPIView):
    """
    GET  /transactions/?search=&type=&categoryId=&dateFrom=&dateTo=&ordering=&page=&pageSize=
    POST /transactions/
    """

    serializer_class = TransactionSerializer
    ORDERINGS = {"-date": ["-date", "-id"], "date": ["date", "id"], "-amount": ["-amount", "-id"], "amount": ["amount", "id"]}

    def get_queryset(self):
        params = self.request.query_params
        qs = Transaction.objects.filter(user=self.request.user).prefetch_related("legs__account")
        if search := params.get("search", "").strip():
            qs = qs.filter(services.search_filter(search))
        if params.get("type") in {"income", "expense", "transfer", "lending", "adjustment"}:
            qs = qs.filter(type=params["type"])
        if account := params.get("account_id"):
            qs = qs.filter(legs__account_id=account).distinct()
        if category := params.get("category_id"):
            qs = qs.filter(category_id=category)
        if date_from := params.get("date_from"):
            qs = qs.filter(date__gte=date_from)
        if date_to := params.get("date_to"):
            qs = qs.filter(date__lte=date_to)
        return qs.order_by(*self.ORDERINGS.get(params.get("ordering", "-date"), self.ORDERINGS["-date"]))

    def list(self, request, *args, **kwargs):
        catch_up(request.user, services.get_salary_profile(request.user))
        return super().list(request, *args, **kwargs)

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "profile": services.get_salary_profile(self.request.user)}

    @db_transaction.atomic
    def perform_create(self, serializer):
        payments = serializer.validated_data.pop("payments", None)
        txn = serializer.save(user=self.request.user, source=Transaction.Source.MANUAL)
        with ledger_errors():
            if payments is None:
                profile = services.get_salary_profile(self.request.user)
                ledger.set_single_leg(txn, ledger.default_account(self.request.user, profile))
            else:
                ledger.add_legs(txn, payments)


class TransactionDetailView(APIView):
    """
    GET    /transactions/:id/
    PATCH  /transactions/:id/  — income/expense: same fields as POST; transfer: {fromAccountId, toAccountId, amount, date, note}
    DELETE /transactions/:id/  — manual income, expenses, transfers and balance corrections
    """

    def get_object(self, request, pk):
        return get_object_or_404(Transaction.objects.prefetch_related("legs__account"), pk=pk, user=request.user)

    def get(self, request, pk):
        return Response(TransactionSerializer(self.get_object(request, pk)).data)

    def patch(self, request, pk):
        txn = self.get_object(request, pk)
        if reason := services.locked_reason(txn):
            raise ValidationError({"detail": reason})
        profile = services.get_salary_profile(request.user)
        if txn.type == "transfer":
            serializer = TransferSerializer(data=request.data, context={"profile": profile})
            serializer.is_valid(raise_exception=True)
            d = serializer.validated_data
            with ledger_errors():
                txn = ledger.update_transfer(txn, d["from_account_id"], d["to_account_id"], d["amount"], d["date"], d["note"])
        elif txn.type in ("income", "expense"):
            serializer = TransactionSerializer(txn, data={**request.data, "type": txn.type}, context={"profile": profile})
            serializer.is_valid(raise_exception=True)
            payments = serializer.validated_data.pop("payments", None)
            with db_transaction.atomic(), ledger_errors():
                txn = serializer.save()
                if payments is None:
                    current = txn.legs.first()
                    ledger.set_single_leg(txn, current.account if current else ledger.default_account(request.user, profile))
                else:
                    txn.legs.all().delete()
                    ledger.add_legs(txn, payments)
        else:
            raise ValidationError({"detail": "Balance corrections can't be edited. Delete it and correct the balance again."})
        return Response(TransactionSerializer(self.get_object(request, pk)).data)

    def delete(self, request, pk):
        txn = self.get_object(request, pk)
        if reason := services.locked_reason(txn):
            raise ValidationError({"detail": reason})
        txn.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CommitmentListCreateView(APIView):
    """
    GET  /commitments/?status=&kind=  — occurrences in the current salary cycle
    POST /commitments/
    """

    def get(self, request):
        profile = require_profile(request.user)
        items = services.cycle_commitments(request.user, current_cycle(profile), profile)
        if request.query_params.get("status") in {"paid", "unpaid", "skipped"}:
            items = [i for i in items if i["status"] == request.query_params["status"]]
        if kind := request.query_params.get("kind"):
            items = [i for i in items if i["kind"] == kind]
        return Response(paginated(CommitmentOccurrenceSerializer(items, many=True).data))

    def post(self, request):
        profile = require_profile(request.user)
        serializer = CommitmentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        commitment = services.create_commitment(request.user, serializer.validated_data)
        # This cycle's occurrence (if any), so the app can ask about bills already due.
        occurrence = next(
            (i for i in services.cycle_commitments(request.user, current_cycle(profile), profile) if i["id"] == commitment.id),
            None,
        )
        return Response(
            {
                "id": commitment.id,
                **CommitmentCreateSerializer(commitment).data,
                "occurrence": CommitmentOccurrenceSerializer(occurrence).data if occurrence else None,
            },
            status=status.HTTP_201_CREATED,
        )


class CommitmentDetailView(APIView):
    """
    PATCH  /commitments/:id/ {status: 'paid'|'unpaid', paidOn?}  — this cycle's occurrence
    PATCH  /commitments/:id/ {name, kind, amount, dueDate, recurrence, note}  — edit
    DELETE /commitments/:id/  — stop it (hidden from now on; past payments are kept)
    """

    def get_object(self, request, pk):
        return get_object_or_404(Commitment, pk=pk, user=request.user, is_active=True)

    def patch(self, request, pk):
        profile = require_profile(request.user)
        commitment = self.get_object(request, pk)
        on = services.today()
        cycle = current_cycle(profile, on)

        if "status" in request.data:
            serializer = CommitmentStatusSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                services.set_commitment_status(
                    commitment,
                    serializer.validated_data["status"],
                    cycle,
                    on,
                    serializer.validated_data.get("paid_on"),
                    serializer.validated_data.get("account_id"),
                )
            except ValueError as exc:
                raise ValidationError({"status": [str(exc)]}) from exc
        else:
            serializer = CommitmentUpdateSerializer(commitment, data=request.data, partial=True)
            serializer.is_valid(raise_exception=True)
            services.update_commitment(commitment, serializer.validated_data)

        item = next((i for i in services.cycle_commitments(request.user, cycle, profile) if i["id"] == commitment.id), None)
        if item is None:  # no longer due this cycle (edited or stopped)
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(CommitmentOccurrenceSerializer(item).data)

    def delete(self, request, pk):
        commitment = self.get_object(request, pk)
        services.update_commitment(commitment, {"is_active": False})
        return Response(status=status.HTTP_204_NO_CONTENT)


class DashboardSummaryView(APIView):
    """GET /dashboard/summary/"""

    def get(self, request):
        profile = require_profile(request.user)
        on = services.today()
        snap = snapshot(request.user, profile, on)
        recent = Transaction.objects.filter(user=request.user).prefetch_related("legs__account").order_by("-date", "-id")[:6]
        prefs = preferences(request.user)
        reminders = (
            ledger.lending_reminders(request.user, snap["budget"]["available_balance"], prefs.lending_reminder_below, on)
            if prefs.feature_lending
            else []
        )
        return Response(
            {
                "cycle": CycleSerializer(snap["cycle"]).data,
                "budget": snap["budget"],
                "upcoming_bills": CommitmentOccurrenceSerializer(services.upcoming(snap["commitments"], on), many=True).data,
                "recent_transactions": TransactionSerializer(recent, many=True).data,
                "spending_by_category": services.spending_by_category(snap["discretionary"]),
                "insights": services.insights(snap, on, prefs.small_leak_below),
                "tracking_start": snap["tracking_start"],
                "accounts": ledger.account_rows(request.user, profile),
                "lending_reminders": reminders,
            }
        )


class SalaryView(APIView):
    """
    GET   /salary/  — overview, or {"configured": false} before set-up
    PUT   /salary/  — create or replace salary settings (onboarding / edit)
    """

    def get(self, request):
        profile = services.get_salary_profile(request.user)
        if profile is None:
            return Response({"configured": False})
        snap = snapshot(request.user, profile)
        additional = snap["in_cycle"].filter(type="income").exclude(source=Transaction.Source.SALARY)
        return Response(
            {
                "configured": True,
                **SalarySettingsSerializer(profile).data,
                "cycle": CycleSerializer(snap["cycle"]).data,
                "cycle_income": snap["budget"]["income"],
                "saved_first": snap["budget"]["saved_first"],
                "actual_balance": snap["budget"]["actual_balance"],
                "additional_income": TransactionSerializer(additional, many=True).data,
                # Past paydays recorded automatically (most recent first).
                "history": TransactionSerializer(
                    Transaction.objects.filter(user=request.user, source=Transaction.Source.SALARY).order_by("-date")[:12],
                    many=True,
                ).data,
            }
        )

    def put(self, request):
        existing = services.get_salary_profile(request.user)
        serializer = SalarySettingsSerializer(existing, data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        components = data.pop("components")
        accounts = data.pop("accounts", None)
        includes_payday = data.pop("includes_payday", False)
        salary_account_id = data.pop("salary_account_id", None)
        with ledger_errors():
            profile = services.save_salary_profile(
                request.user, data, components, accounts, includes_payday, salary_account_id
            )
        return Response(
            SalarySettingsSerializer(profile).data, status=status.HTTP_200_OK if existing else status.HTTP_201_CREATED
        )


class ActivityView(APIView):
    """GET /reports/activity/?period=day|week|month&date=YYYY-MM-DD — one period's money, day by day."""

    def get(self, request):
        profile = require_profile(request.user)
        on = services.today()
        period = request.query_params.get("period", "week")
        if period not in ("day", "week", "month"):
            period = "week"
        try:
            anchor = date.fromisoformat(request.query_params.get("date", ""))
        except ValueError:
            anchor = on
        anchor = min(anchor, on)
        snap = snapshot(request.user, profile, on)
        data = services.activity(request.user, profile, snap, period, anchor, on)
        if period == "day":
            txns = Transaction.objects.filter(user=request.user, date=anchor).prefetch_related("legs__account")
            data["transactions"] = TransactionSerializer(txns, many=True).data
        return Response(data)


class TransactionExportView(APIView):
    """GET /transactions/export/ — every transaction as a CSV file (opens in Excel / Google Sheets)."""

    COLUMNS = ["Date", "Type", "Description", "Category", "Amount", "Accounts", "Note"]

    def get(self, request):
        txns = (
            Transaction.objects.filter(user=request.user)
            .select_related("category")
            .prefetch_related("legs__account")
            .order_by("date", "id")
        )
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(self.COLUMNS)
        for t in txns:
            net = sum(leg.amount for leg in t.legs.all())
            sign = 1 if t.type == "income" else -1 if t.type == "expense" else (1 if net > 0 else -1 if net < 0 else 0)
            writer.writerow(
                [
                    t.date.isoformat(),
                    t.get_type_display(),
                    _safe_cell(t.description),
                    t.category.name if t.category else "",
                    f"{sign * t.amount / 100:.2f}",
                    _safe_cell(" + ".join(f"{leg.account.name} {leg.amount / 100:.2f}" for leg in t.legs.all())),
                    _safe_cell(t.note),
                ]
            )
        response = HttpResponse("\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="moneydesk-transactions-{services.today():%Y-%m-%d}.csv"'
        response["Cache-Control"] = "no-store"
        return response


def _safe_cell(value: str) -> str:
    """Stops spreadsheet apps from running text that starts like a formula (CSV injection)."""
    return "'" + value if value and value[0] in "=+-@\t\r" else value


class ReportsOverviewView(APIView):
    """GET /reports/overview/?months=6"""

    def get(self, request):
        profile = require_profile(request.user)
        try:
            months = min(max(int(request.query_params.get("months", 6)), 1), 12)
        except ValueError:
            months = 6
        snap = snapshot(request.user, profile)
        in_cycle = snap["in_cycle"]
        expenses = in_cycle.filter(type="expense")
        income = snap["budget"]["income"]
        spent = services.sum_amounts(expenses)
        return Response(
            {
                "monthly": services.monthly_history(request.user, profile, snap["cycle"], months),
                "category_breakdown": services.spending_by_category(expenses),
                "totals": {"income": income, "expenses": spent, "net": income - spent},
            }
        )


# --- Planner tools ---------------------------------------------------------------


class OwnedMixin:
    """Restricts a generic view to the signed-in user's own rows."""

    model = None
    pagination_class = None

    def get_queryset(self):
        return self.model.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class CategoryBudgetListView(OwnedMixin, generics.ListCreateAPIView):
    """GET/POST /budgets/ — monthly category limits, with this cycle's spending."""

    model = CategoryBudget
    serializer_class = CategoryBudgetSerializer

    def list(self, request, *args, **kwargs):
        budgets = list(self.get_queryset().select_related("category"))
        profile = services.get_salary_profile(request.user)
        spent = {}
        if profile:
            snap = snapshot(request.user, profile)
            rows = snap["in_cycle"].filter(type="expense").values("category_id").annotate(total=services.Sum("amount"))
            spent = {r["category_id"]: r["total"] for r in rows}
        results = []
        for b in budgets:
            used = spent.get(b.category_id, 0)
            ratio = used / b.monthly_limit
            results.append(
                {
                    **CategoryBudgetSerializer(b).data,
                    "name": b.category.name,
                    "icon": b.category.icon,
                    "spent": used,
                    "remaining": b.monthly_limit - used,
                    "ratio": ratio,
                    "status": "over" if ratio > 1 else "warning" if ratio >= 0.8 else "ok",
                }
            )
        return Response(results)


class CategoryBudgetDetailView(OwnedMixin, generics.RetrieveUpdateDestroyAPIView):
    model = CategoryBudget
    serializer_class = CategoryBudgetSerializer


class SavingsGoalListView(OwnedMixin, generics.ListCreateAPIView):
    """GET/POST /goals/"""

    model = SavingsGoal
    serializer_class = SavingsGoalSerializer


class SavingsGoalDetailView(OwnedMixin, generics.RetrieveUpdateDestroyAPIView):
    model = SavingsGoal
    serializer_class = SavingsGoalSerializer


class NetWorthListView(OwnedMixin, generics.ListCreateAPIView):
    """
    GET/POST /net-worth/
    The list also returns the balance MoneyDesk tracks for your account, so it
    can be counted as an asset without entering it twice.
    """

    model = NetWorthItem
    serializer_class = NetWorthItemSerializer

    def list(self, request, *args, **kwargs):
        items = self.get_queryset()
        assets = services.sum_amounts(items.filter(kind="asset"))
        liabilities = services.sum_amounts(items.filter(kind="liability"))
        profile = services.get_salary_profile(request.user)
        tracked = snapshot(request.user, profile)["budget"]["actual_balance"] if profile else 0
        return Response(
            {
                "results": NetWorthItemSerializer(items, many=True).data,
                "tracked_balance": tracked,
                "totals": {"assets": assets + tracked, "liabilities": liabilities, "net_worth": assets + tracked - liabilities},
            }
        )


class NetWorthDetailView(OwnedMixin, generics.RetrieveUpdateDestroyAPIView):
    model = NetWorthItem
    serializer_class = NetWorthItemSerializer


class LendingListView(APIView):
    """GET/POST /lending/ — with totals still outstanding."""

    def get(self, request):
        rows = ledger.lending_rows(request.user)
        open_rows = [r for r in rows if not r["is_settled"]]
        return Response(
            {
                "results": rows,
                "totals": {
                    "owed_to_me": sum(r["remaining"] for r in open_rows if r["direction"] == "lent"),
                    "i_owe": sum(r["remaining"] for r in open_rows if r["direction"] == "borrowed"),
                },
                "reminder_below": preferences(request.user).lending_reminder_below,
            }
        )

    def post(self, request):
        serializer = LendingRecordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        account_id = data.pop("account_id", None)
        with ledger_errors(), db_transaction.atomic():
            record = ledger.create_lending(request.user, data, account_id)
        return Response(lending_row(request.user, record.id), status=status.HTTP_201_CREATED)


def lending_row(user, pk):
    return next(r for r in ledger.lending_rows(user) if r["id"] == pk)


class LendingDetailView(APIView):
    """PATCH/DELETE /lending/:id/ — deleting also undoes its money movements."""

    def get_object(self, request, pk):
        return get_object_or_404(LendingRecord, pk=pk, user=request.user)

    def patch(self, request, pk):
        record = self.get_object(request, pk)
        serializer = LendingRecordSerializer(record, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data.pop("account_id", None)  # the account can't change once money has moved
        with ledger_errors():
            ledger.update_lending(record, data)
        return Response(lending_row(request.user, record.id))

    def delete(self, request, pk):
        ledger.delete_lending(self.get_object(request, pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


class LendingRepaymentView(APIView):
    """POST /lending/:id/repayments/ {amount, date, accountId?} — part or all paid back."""

    def post(self, request, pk):
        record = get_object_or_404(LendingRecord, pk=pk, user=request.user)
        serializer = RepaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        with ledger_errors():
            ledger.add_repayment(record, d["amount"], d["date"], d.get("account_id"))
        return Response(lending_row(request.user, record.id), status=status.HTTP_201_CREATED)


# --- Accounts --------------------------------------------------------------------


class AccountListView(APIView):
    """
    GET  /accounts/?archived=true  — balances of every account, and the total
    POST /accounts/ {name, kind, balance}  — balance = what it holds right now
    """

    def get(self, request):
        profile = services.get_salary_profile(request.user)
        catch_up(request.user, profile)
        rows = ledger.account_rows(request.user, profile, include_archived=request.query_params.get("archived") == "true")
        return Response({"results": rows, "total": sum(r["balance"] for r in rows if not r["is_archived"])})

    def post(self, request):
        serializer = AccountCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with ledger_errors():
            account = ledger.create_account(request.user, **serializer.validated_data)
        return Response(account_row(request.user, account.id), status=status.HTTP_201_CREATED)


def account_row(user, pk):
    rows = ledger.account_rows(user, services.get_salary_profile(user), include_archived=True)
    return next(r for r in rows if r["id"] == pk)


class AccountDetailView(APIView):
    """PATCH /accounts/:id/ {name, kind, isArchived} · DELETE (only without transactions)"""

    def get_object(self, request, pk):
        return get_object_or_404(Account, pk=pk, user=request.user)

    def patch(self, request, pk):
        account = self.get_object(request, pk)
        serializer = AccountUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with ledger_errors():
            ledger.update_account(account, services.get_salary_profile(request.user), serializer.validated_data)
        return Response(account_row(request.user, account.id))

    def delete(self, request, pk):
        with ledger_errors():
            ledger.delete_account(self.get_object(request, pk))
        return Response(status=status.HTTP_204_NO_CONTENT)


class AccountBalanceView(APIView):
    """PUT /accounts/:id/balance/ {balance} — record a correction to match the real balance."""

    def put(self, request, pk):
        account = get_object_or_404(Account, pk=pk, user=request.user, is_archived=False)
        serializer = BalanceCorrectionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ledger.correct_balance(
            account, services.get_salary_profile(request.user), serializer.validated_data["balance"], services.today()
        )
        return Response(account_row(request.user, account.id))


class TransferView(APIView):
    """POST /transfers/ {fromAccountId, toAccountId, amount, date, note} — between your own accounts."""

    def post(self, request):
        profile = services.get_salary_profile(request.user)
        serializer = TransferSerializer(data=request.data, context={"profile": profile})
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        with ledger_errors():
            txn = ledger.record_transfer(
                request.user, d["from_account_id"], d["to_account_id"], d["amount"], d["date"], d["note"]
            )
        return Response(TransactionSerializer(txn).data, status=status.HTTP_201_CREATED)


# --- Repeating income and expenses ---------------------------------------------


class RecurringListView(APIView):
    """GET/POST /recurring/ — rules that add income or an expense on a schedule."""

    def get(self, request):
        catch_up(request.user, services.get_salary_profile(request.user))
        rules = RecurringRule.objects.filter(user=request.user).select_related("account")
        return Response(RecurringRuleSerializer(rules, many=True).data)

    def post(self, request):
        profile = require_profile(request.user)
        serializer = RecurringRuleSerializer(data=request.data, context={"profile": profile, "user": request.user})
        serializer.is_valid(raise_exception=True)
        rule = serializer.save(user=request.user)
        # A first date today or earlier is added straight away.
        recurring.run(request.user, profile, services.today())
        rule.refresh_from_db()
        return Response(RecurringRuleSerializer(rule).data, status=status.HTTP_201_CREATED)


class RecurringDetailView(APIView):
    """PATCH/DELETE /recurring/:id/ — changes apply to future entries; deleting keeps entries already added."""

    def get_object(self, request, pk):
        return get_object_or_404(RecurringRule, pk=pk, user=request.user)

    def patch(self, request, pk):
        rule = self.get_object(request, pk)
        profile = require_profile(request.user)
        serializer = RecurringRuleSerializer(
            rule, data=request.data, partial=True, context={"profile": profile, "user": request.user}
        )
        serializer.is_valid(raise_exception=True)
        rule = serializer.save()
        recurring.run(request.user, profile, services.today())
        rule.refresh_from_db()
        return Response(RecurringRuleSerializer(rule).data)

    def delete(self, request, pk):
        self.get_object(request, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- Payday split ---------------------------------------------------------------


class PaySplitView(APIView):
    """
    GET /pay-split/ — this cycle's income split into parts, with spending per part
    PUT /pay-split/ {parts: [{name, percent, kind: save|spend, categoryIds}]} — replaces the split (must total 100%)
    """

    def get(self, request):
        profile = require_profile(request.user)
        return Response(split.overview(request.user, snapshot(request.user, profile)))

    def put(self, request):
        profile = require_profile(request.user)
        serializer = PaySplitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        split.replace_parts(request.user, serializer.validated_data["parts"])
        return Response(split.overview(request.user, snapshot(request.user, profile)))


# --- Shared expenses ------------------------------------------------------------


@contextmanager
def shared_errors():
    try:
        with ledger_errors():
            yield
    except shared.SharedError as exc:
        raise ValidationError({exc.field: [str(exc)]}) from exc


class SharedOverviewView(APIView):
    """GET /shared/ — people with what they owe you (or you owe them), recent shared expenses and settle-ups."""

    def get(self, request):
        return Response(shared.overview(request.user))


class SharedPeopleView(APIView):
    """POST /shared/people/ {name}"""

    def post(self, request):
        serializer = SharedPersonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"]
        if SharedPerson.objects.filter(user=request.user, name__iexact=name).exists():
            raise ValidationError({"name": ["You already added someone with this name."]})
        person = SharedPerson.objects.create(user=request.user, name=name)
        return Response({"id": person.id, "name": person.name, "balance": 0}, status=status.HTTP_201_CREATED)


class SharedPersonDetailView(APIView):
    """PATCH /shared/people/:id/ {name} · DELETE (only someone with nothing recorded)"""

    def get_object(self, request, pk):
        return get_object_or_404(SharedPerson, pk=pk, user=request.user)

    def patch(self, request, pk):
        person = self.get_object(request, pk)
        serializer = SharedPersonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"]
        if SharedPerson.objects.filter(user=request.user, name__iexact=name).exclude(pk=pk).exists():
            raise ValidationError({"name": ["You already added someone with this name."]})
        person.name = name
        person.save(update_fields=["name"])
        return Response({"id": person.id, "name": person.name})

    def delete(self, request, pk):
        person = self.get_object(request, pk)
        used = (
            person.shares.exists()
            or person.settlements.exists()
            or SharedExpense.objects.filter(user=request.user, paid_by=person).exists()
        )
        if used:
            raise ValidationError(
                {"detail": f"{person.name} is part of shared expenses. Delete those first, or keep them on the list."}
            )
        person.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SharedExpenseListView(APIView):
    """POST /shared/expenses/ {description, amount, date, paidById (null = you), categoryId, accountId, shares: [{personId|null, amount}]}"""

    def post(self, request):
        profile = services.get_salary_profile(request.user)
        serializer = SharedExpenseSerializer(data=request.data, context={"profile": profile})
        serializer.is_valid(raise_exception=True)
        with shared_errors():
            expense = shared.add_expense(request.user, profile, serializer.validated_data)
        return Response({"id": expense.id}, status=status.HTTP_201_CREATED)


class SharedExpenseDetailView(APIView):
    """DELETE /shared/expenses/:id/ — also removes the money movements it recorded."""

    def delete(self, request, pk):
        get_object_or_404(SharedExpense, pk=pk, user=request.user).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SharedSettlementListView(APIView):
    """POST /shared/settlements/ {personId, direction: they_paid|i_paid, amount, date, accountId?}"""

    def post(self, request):
        profile = services.get_salary_profile(request.user)
        serializer = SharedSettlementSerializer(data=request.data, context={"profile": profile})
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        with shared_errors():
            settlement = shared.settle(
                request.user, profile, d["person_id"], d["direction"], d["amount"], d["date"], d.get("account_id")
            )
        return Response({"id": settlement.id}, status=status.HTTP_201_CREATED)


class SharedSettlementDetailView(APIView):
    """DELETE /shared/settlements/:id/"""

    def delete(self, request, pk):
        shared.delete_settlement(get_object_or_404(SharedSettlement, pk=pk, user=request.user))
        return Response(status=status.HTTP_204_NO_CONTENT)
