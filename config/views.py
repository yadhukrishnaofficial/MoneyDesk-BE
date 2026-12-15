from django.http import JsonResponse


def csrf_failure(request, reason=""):
    """JSON body for CSRF rejections so the SPA can show a useful message."""
    return JsonResponse(
        {"detail": "Your session security check failed. Refresh the page and try again.", "code": "csrf_failed"},
        status=403,
    )
