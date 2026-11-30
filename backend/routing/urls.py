from django.urls import path

from . import views

urlpatterns = [
    path("health", views.health),
    path("rules", views.rules),
    path("plan", views.plan),
]
