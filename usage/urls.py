from django.urls import path

from . import views

urlpatterns = [
    path("feedback/", views.FeedbackCreateView.as_view()),
    path("stats/", views.StatsView.as_view()),
    path("stats/feedback/<int:pk>/", views.FeedbackResolveView.as_view()),
]
