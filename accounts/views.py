from datetime import timedelta

from django.contrib.auth import authenticate, login, logout
from django.utils import timezone
from django.middleware.csrf import get_token
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from finance.merge import merge_guest_into

from .models import Preferences, User
from .serializers import ClaimGuestSerializer, LoginSerializer, PreferencesSerializer, RegisterSerializer, UserSerializer

# A guest's data is kept while they keep using the app; after this long without a visit it is removed
# (session expiry here, and `manage.py delete_stale_guests` for the database rows).
GUEST_IDLE_DAYS = 180


def keep_guest_session(request):
    """Guests can't sign back in, so their session must outlive the normal 14 days and slide with use."""
    request.session.set_expiry(timedelta(days=GUEST_IDLE_DAYS))
    User.objects.filter(pk=request.user.pk).update(last_login=timezone.now())


def discard_guest(user):
    """Deletes a guest and everything they entered (used when they leave guest mode without saving)."""
    if user.is_authenticated and user.is_guest:
        user.delete()


@method_decorator(ensure_csrf_cookie, name="get")
class CsrfView(APIView):
    """GET /auth/csrf/ — sets the CSRF cookie and returns the token for the X-CSRFToken header."""

    permission_classes = [AllowAny]

    def get(self, request):
        return Response({"csrf_token": get_token(request)})


# DRF skips CSRF checks for anonymous requests; enforce them on sign-in/up
# to prevent login-CSRF.
@method_decorator(csrf_protect, name="post")
class RegisterView(APIView):
    """
    POST /auth/register/ — creates the account and signs in.

    From guest mode it upgrades the guest instead: the same user gets an email and password, so
    every account, transaction and bill they entered is kept.
    """

    permission_classes = [AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        guest = request.user if request.user.is_authenticated and request.user.is_guest else None
        if guest:
            serializer = ClaimGuestSerializer(guest, data=request.data)
        else:
            serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        if guest:
            request.session.set_expiry(None)  # back to the normal session length
        return Response(
            {"user": UserSerializer(user).data, "csrf_token": get_token(request)}, status=status.HTTP_201_CREATED
        )


@method_decorator(csrf_protect, name="post")
class GuestView(APIView):
    """POST /auth/guest/ — start using the app without an account (data is stored on the server)."""

    permission_classes = [AllowAny]
    throttle_scope = "guest"

    def post(self, request):
        if request.user.is_authenticated:
            user = request.user
        else:
            user = User.objects.create_guest()
            Preferences.objects.create(user=user)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        if user.is_guest:
            keep_guest_session(request)
        return Response({"user": UserSerializer(user).data, "csrf_token": get_token(request)}, status=status.HTTP_201_CREATED)


@method_decorator(csrf_protect, name="post")
class LoginView(APIView):
    """POST /auth/login/ — email + password session sign-in."""

    permission_classes = [AllowAny]
    throttle_scope = "auth"

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request, email=serializer.validated_data["email"].strip().lower(), password=serializer.validated_data["password"]
        )
        if user is None:
            # Same message for unknown email and wrong password.
            return Response(
                {"detail": "Incorrect email or password.", "code": "invalid_credentials"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Signing in to a real account from guest mode leaves guest mode. The guest chooses whether their
        # data is added to the account ("merge") or erased ("discard").
        previous = request.user
        merged = None
        if previous.is_authenticated and previous.is_guest and previous.pk != user.pk:
            if serializer.validated_data["guest_data"] == "merge":
                merged = merge_guest_into(previous, user)
            else:
                discard_guest(previous)
        login(request, user)
        # Django rotates the CSRF token on login; hand the new one back.
        return Response({"user": UserSerializer(user).data, "csrf_token": get_token(request), "merged": merged})


class LogoutView(APIView):
    """POST /auth/logout/"""

    permission_classes = [AllowAny]

    def post(self, request):
        user = request.user
        logout(request)
        # A guest can never sign back in, so leaving guest mode erases their data (the app confirms first).
        discard_guest(user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeleteAccountView(APIView):
    """
    POST /auth/delete-account/ {password} — permanently deletes the signed-in user and all their data,
    then signs out. The password is required (guests have none and leave through sign-out instead).
    """

    throttle_scope = "auth"

    def post(self, request):
        user = request.user
        if user.is_guest:
            return Response(
                {"detail": "Guests leave with “Leave guest mode”, which erases the data."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not user.check_password(request.data.get("password") or ""):
            return Response({"password": ["That password isn't right."]}, status=status.HTTP_400_BAD_REQUEST)
        logout(request)
        user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    """GET/PATCH /me/"""

    def get(self, request):
        if request.user.is_guest:
            keep_guest_session(request)
        return Response(UserSerializer(request.user).data)

    def patch(self, request):
        serializer = UserSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class PreferencesView(APIView):
    """GET/PATCH /me/preferences/"""

    def get_object(self, request):
        return Preferences.objects.get_or_create(user=request.user)[0]

    def get(self, request):
        return Response(PreferencesSerializer(self.get_object(request)).data)

    def patch(self, request):
        serializer = PreferencesSerializer(self.get_object(request), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
