from django.db import IntegrityError
from django.utils import timezone

from .models import DailyActivity

SESSION_KEY = "_active_on"


class ActivityMiddleware:
    """
    Marks the signed-in user as active today (once per day per session, so it costs one session lookup on
    other requests). Must come after AuthenticationMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        # request.user is re-read after the view: sign-out and account deletion leave it anonymous.
        if user is not None and user.is_authenticated and request.path.startswith("/api/") and response.status_code < 500:
            today = timezone.localdate().isoformat()
            if request.session.get(SESSION_KEY) != today:
                try:
                    DailyActivity.objects.get_or_create(user_id=user.pk, date=today)
                except IntegrityError:
                    pass  # a parallel request recorded it first
                request.session[SESSION_KEY] = today
        return response
