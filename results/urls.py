from django.urls import path

from . import instrument_views, views

urlpatterns = [
    path("", views.result_list, name="result-list"),
    path("import/", views.result_import, name="result-import"),
    path("template.csv", views.result_template, name="result-template"),
    path("instruments/", instrument_views.instrument_list, name="instrument-list"),
    path("instruments/check/", instrument_views.check, name="instrument-check"),
    path("instruments/template.csv", instrument_views.template, name="instrument-template"),
    path("instruments/<int:pk>/", instrument_views.receipt, name="instrument-receipt"),
    path("instruments/<int:pk>/receipt.csv", instrument_views.download, name="instrument-download"),
    path("<int:pk>/", views.result_detail, name="result-detail"),
    path("<int:pk>/entry/", views.result_action, name="result-entry"),
    path("<int:pk>/review/", views.result_action, {"review": True}, name="result-review"),
]
