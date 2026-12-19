from django.urls import path

from kits import shipment_views

from . import views

urlpatterns = [
    path("kits/", shipment_views.incoming, name="portal-kits"),
    path("kits/<int:pk>/", shipment_views.portal_detail, name="portal-kit-shipment"),
    path("kits/<int:pk>/confirm/", shipment_views.confirm, name="portal-kit-confirm"),
    path("", views.visit_list, name="research-portal"),
    path("results/", views.result_list, name="portal-results"),
    path("results/<int:pk>/", views.result_detail, name="portal-result"),
    path(
        "results/<int:pk>/seen/<int:release_id>/", views.acknowledge, name="portal-correction-seen"
    ),
    path("visits/<int:pk>/", views.visit_detail, name="portal-visit"),
    path("visits/<int:pk>/dispatch/", views.record_dispatch, name="portal-dispatch"),
    path("visits/<int:pk>/manifest/", views.manifest, name="portal-manifest"),
    path("queries/<int:pk>/answer/", views.answer, name="portal-answer"),
]
