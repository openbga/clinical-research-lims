from django.urls import path

from . import views

urlpatterns = [
    path("", views.visit_list, name="research-portal"),
    path("visits/<int:pk>/", views.visit_detail, name="portal-visit"),
    path("visits/<int:pk>/dispatch/", views.record_dispatch, name="portal-dispatch"),
    path("visits/<int:pk>/manifest/", views.manifest, name="portal-manifest"),
    path("queries/<int:pk>/answer/", views.answer, name="portal-answer"),
]
