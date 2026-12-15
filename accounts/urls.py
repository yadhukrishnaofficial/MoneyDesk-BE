from django.urls import path

from . import views

urlpatterns = [
    path("auth/csrf/", views.CsrfView.as_view()),
    path("auth/register/", views.RegisterView.as_view()),
    path("auth/login/", views.LoginView.as_view()),
    path("auth/logout/", views.LogoutView.as_view()),
    path("auth/guest/", views.GuestView.as_view()),
    path("auth/delete-account/", views.DeleteAccountView.as_view()),
    path("me/", views.MeView.as_view()),
    path("me/preferences/", views.PreferencesView.as_view()),
]
