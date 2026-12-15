"""Consistent JSON error bodies for the frontend's ApiError."""

from rest_framework import exceptions, status
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    """
    Wraps DRF's handler so every error body has a machine-readable ``code``:

        {"detail": "...", "code": "not_authenticated"}
        {"amount": ["..."], "code": "validation_error"}

    Unauthenticated requests return 401 (SessionAuthentication would
    otherwise answer 403), so the frontend can tell "signed out" apart from
    "forbidden".
    """
    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, exceptions.NotAuthenticated):
        response.status_code = status.HTTP_401_UNAUTHORIZED

    if isinstance(response.data, dict):
        if isinstance(exc, exceptions.ValidationError):
            response.data["code"] = "validation_error"
        else:
            codes = exc.get_codes() if isinstance(exc, exceptions.APIException) else None
            response.data.setdefault("code", codes if isinstance(codes, str) else "error")
    return response
