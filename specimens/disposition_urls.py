from django.urls import path

from portalresearch import withdrawal_views

from . import disposition_views as views

urlpatterns = [
    path("", views.overview, name="disposition"),
    path("rule/", views.action, name="retention-record"),
    path("new/", views.action, name="instruction-record"),
    path("notices/<int:notice_id>/record/", views.action, name="instruct-withdrawal"),
    path("notices/<int:notice_id>/decline/", withdrawal_views.decline, name="decline-withdrawal"),
    path("<int:pk>/", views.detail, name="disposition-detail"),
    path("<int:pk>/approve/", views.approve, name="instruction-approve"),
    path("items/<int:item_id>/", views.action, name="disposition-execute"),
]
