from django.urls import path

from . import views

urlpatterns = [
    path("", views.result_list, name="result-list"),
    path("import/", views.result_import, name="result-import"),
    path("template.csv", views.result_template, name="result-template"),
    path("<int:pk>/", views.result_detail, name="result-detail"),
    path("<int:pk>/entry/", views.result_action, name="result-entry"),
    path("<int:pk>/review/", views.result_action, {"review": True}, name="result-review"),
]
