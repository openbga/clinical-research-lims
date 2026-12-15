from django.urls import path

from . import views

urlpatterns = [
    path("", views.transfer_list, name="transfer-list"),
    path("study/<int:pk>/", views.study_detail, name="transfer-study"),
    path("study/<int:pk>/specification/", views.specification, name="transfer-specification"),
    path("study/<int:pk>/prepare/", views.prepare, name="transfer-prepare"),
    path("<int:pk>/", views.detail, name="transfer-detail"),
    path("<int:pk>/file/", views.download, name="transfer-download"),
    path("<int:pk>/edc/", views.download, {"edc": True}, name="transfer-edc-download"),
    path("<int:pk>/handoff/", views.transition, {"step": "handoff"}, name="transfer-handoff"),
    path(
        "<int:pk>/prior-delivery/",
        views.transition,
        {"step": "prior-delivery"},
        name="transfer-prior-delivery",
    ),
    path("<int:pk>/response/", views.transition, {"step": "response"}, name="transfer-response"),
    path("<int:pk>/compare/", views.compare, name="transfer-compare"),
    path("<int:pk>/edc/compare/", views.compare, {"edc": True}, name="transfer-edc-compare"),
    path(
        "<int:pk>/acknowledgements/<int:ack_pk>/",
        views.acknowledgement,
        name="transfer-acknowledgement",
    ),
    path(
        "<int:pk>/acknowledgements/<int:ack_pk>/review/",
        views.review,
        name="transfer-review",
    ),
    path("<int:pk>/void/", views.transition, {"step": "void"}, name="transfer-void"),
]
