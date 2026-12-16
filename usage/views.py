from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import generics
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Preferences, User
from finance.models import SalaryProfile, Transaction

from .models import DailyActivity, Feedback
from .permissions import CanViewStats
from .serializers import FeedbackCreateSerializer, FeedbackItemSerializer

# Preferences field → key used by the app (frontend/src/features/settings/features-list.js).
FEATURE_FIELDS = {
    "saveFirst": "feature_save_first",
    "paydaySplit": "feature_payday_split",
    "insights": "feature_insights",
    "budgets": "feature_budgets",
    "goals": "feature_goals",
    "recurring": "feature_recurring",
    "shared": "feature_shared",
    "netWorth": "feature_net_worth",
    "lending": "feature_lending",
}
CHART_DAYS = 30
# "Came back" = used the app again at least this many days after joining.
RETURN_AFTER_DAYS = 7


class FeedbackCreateView(generics.CreateAPIView):
    """POST /feedback/ {kind, message, page?} — a bug report, idea or comment from the signed-in user."""

    serializer_class = FeedbackCreateSerializer
    throttle_scope = "feedback"

    def perform_create(self, serializer):
        serializer.save(user=self.request.user, user_agent=self.request.headers.get("User-Agent", "")[:300])


class StatsView(APIView):
    """
    GET /stats/ — app-wide usage numbers for the owner. Counts only: no amounts, descriptions or other
    financial details of any user.
    """

    permission_classes = [CanViewStats]

    def get(self, request):
        today = timezone.localdate()
        users = User.objects.all()
        activity = DailyActivity.objects.all()

        def active_since(days):
            return activity.filter(date__gt=today - timedelta(days=days)).values("user").distinct().count()

        # Day-by-day active users and sign-ups (guests included) for the chart.
        start = today - timedelta(days=CHART_DAYS - 1)
        active_by_day = dict(
            activity.filter(date__gte=start).values_list("date").annotate(n=Count("user", distinct=True)).values_list("date", "n")
        )
        joined_by_day = {}
        for joined in users.filter(date_joined__date__gte=start).values_list("date_joined", flat=True):
            day = timezone.localtime(joined).date()
            joined_by_day[day] = joined_by_day.get(day, 0) + 1
        daily = [
            {"date": day.isoformat(), "active": active_by_day.get(day, 0), "new_users": joined_by_day.get(day, 0)}
            for day in (start + timedelta(days=i) for i in range(CHART_DAYS))
        ]

        # Of the people who joined 1–5 weeks ago, how many used the app again a week or more later.
        cohort = users.filter(
            date_joined__date__lte=today - timedelta(days=RETURN_AFTER_DAYS),
            date_joined__date__gt=today - timedelta(days=RETURN_AFTER_DAYS + CHART_DAYS),
        )
        returned = 0
        for user_id, joined in cohort.values_list("id", "date_joined"):
            later = timezone.localtime(joined).date() + timedelta(days=RETURN_AFTER_DAYS)
            if activity.filter(user_id=user_id, date__gte=later).exists():
                returned += 1
        cohort_size = cohort.count()

        prefs = Preferences.objects.aggregate(**{key: Count("id", filter=Q(**{field: True})) for key, field in FEATURE_FIELDS.items()})
        manual = Transaction.objects.filter(source=Transaction.Source.MANUAL)
        feedback = Feedback.objects.select_related("user")

        return Response(
            {
                "generated_at": timezone.now(),
                "users": {
                    "total": users.count(),
                    "registered": users.filter(is_guest=False).count(),
                    "guests": users.filter(is_guest=True).count(),
                    "new_last7": users.filter(date_joined__gte=timezone.now() - timedelta(days=7)).count(),
                    "new_last30": users.filter(date_joined__gte=timezone.now() - timedelta(days=30)).count(),
                    "set_up_salary": SalaryProfile.objects.count(),
                },
                "active": {"today": active_since(1), "last7": active_since(7), "last30": active_since(30)},
                "returning": {
                    "cohort": cohort_size,
                    "returned": returned,
                    "rate": round(returned / cohort_size * 100) if cohort_size else None,
                },
                "entries": {
                    "last7": manual.filter(created_at__gte=timezone.now() - timedelta(days=7)).count(),
                    "last30": manual.filter(created_at__gte=timezone.now() - timedelta(days=30)).count(),
                },
                "features": [{"key": key, "users": prefs[key]} for key in FEATURE_FIELDS],
                "daily": daily,
                "feedback": {
                    "open": feedback.filter(resolved=False).count(),
                    "recent": FeedbackItemSerializer(feedback[:30], many=True).data,
                },
            }
        )


class FeedbackResolveView(generics.UpdateAPIView):
    """PATCH /stats/feedback/:id/ {resolved} — the owner marks feedback as dealt with."""

    permission_classes = [CanViewStats]
    serializer_class = FeedbackItemSerializer
    queryset = Feedback.objects.select_related("user")
    http_method_names = ["patch"]


