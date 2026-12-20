from django.urls import path

from . import alert_views, instrument_views, views

urlpatterns = [
    path("", views.result_list, name="result-list"),
    path("alerts/", alert_views.alert_list, name="alert-list"),
    path("alerts/<int:pk>/", alert_views.alert_detail, name="alert-detail"),
    path("alerts/<int:pk>/record/", alert_views.alert_record, name="alert-record"),
    path("import/", views.result_import, name="result-import"),
    path("template.csv", views.result_template, name="result-template"),
    path("instruments/", instrument_views.instrument_list, name="instrument-list"),
    path("instruments/check/", instrument_views.check, name="instrument-check"),
    path("instruments/template.csv", instrument_views.template, name="instrument-template"),
    path("instruments/<int:pk>/", instrument_views.receipt, name="instrument-receipt"),
    path("instruments/<int:pk>/receipt.csv", instrument_views.download, name="instrument-download"),
    path("requests/<int:pk>/", views.result_detail, name="result-request-detail"),
    path(
        "requests/<int:pk>/entry/",
        views.result_action,
        {"intent": "entry"},
        name="result-request-entry",
    ),
    path(
        "requests/<int:pk>/repeat/",
        views.result_action,
        {"intent": "repeat"},
        name="result-request-repeat",
    ),
    path(
        "requests/<int:pk>/review/",
        views.result_action,
        {"intent": "review"},
        name="result-request-review",
    ),
    path(
        "requests/<int:pk>/close/",
        views.result_action,
        {"intent": "close"},
        name="result-request-close",
    ),
    path(
        "requests/<int:pk>/reopen/",
        views.result_action,
        {"intent": "reopen"},
        name="result-request-reopen",
    ),
    path("<int:pk>/", views.result_detail, {"legacy": True}, name="result-detail"),
    path(
        "<int:pk>/entry/",
        views.result_action,
        {"intent": "entry", "legacy": True},
        name="result-entry",
    ),
    path(
        "<int:pk>/review/",
        views.result_action,
        {"intent": "review", "legacy": True},
        name="result-review",
    ),
]
