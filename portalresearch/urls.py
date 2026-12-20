from django.urls import path

from kits import resupply_views, shipment_views

from . import report_views, views, withdrawal_views

urlpatterns = [
    path("reports/", report_views.portal, name="portal-reports"),
    path("reports/<int:pk>/", report_views.portal, name="portal-report"),
    path(
        "reports/<int:pk>/download/",
        report_views.portal,
        {"download": True},
        name="portal-report-download",
    ),
    path(
        "visits/<int:pk>/report/",
        report_views.issue,
        {"cumulative": False},
        name="portal-visit-report",
    ),
    path(
        "visits/<int:pk>/cumulative/",
        report_views.issue,
        {"cumulative": True},
        name="portal-cumulative-report",
    ),
    path("resupply/", resupply_views.portal_overview, name="portal-kit-resupply"),
    path(
        "resupply/<int:site>/<int:version>/", resupply_views.portal_detail, name="portal-kit-stock"
    ),
    path(
        "resupply/<int:site>/<int:version>/request/",
        resupply_views.portal_action,
        name="portal-kit-request",
    ),
    path(
        "resupply/<int:site>/<int:version>/discard/",
        resupply_views.portal_action,
        name="portal-kit-discard",
    ),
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
    path("visits/<int:pk>/withdrawal/", withdrawal_views.report, name="portal-withdrawal"),
    path("visits/<int:pk>/dispatch/", views.record_dispatch, name="portal-dispatch"),
    path("visits/<int:pk>/manifest/", views.manifest, name="portal-manifest"),
    path("queries/<int:pk>/answer/", views.answer, name="portal-answer"),
]
