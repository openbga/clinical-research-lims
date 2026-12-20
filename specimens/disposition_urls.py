from django.urls import path

from portalresearch import withdrawal_views

from . import disposition_views as views
from . import outbound_views

urlpatterns = [
    path("<int:pk>/pack/", outbound_views.action, name="retained-pack"),
    path("shipments/<int:pk>/", outbound_views.detail, name="retained-shipment"),
    path("shipments/<int:pk>/cancel/", outbound_views.action, name="retained-cancel"),
    path("shipments/<int:pk>/dispatch/", outbound_views.action, name="retained-dispatch"),
    path("shipments/<int:pk>/manifest.csv", outbound_views.download, name="retained-manifest"),
    path("shipments/<int:pk>/receipt/", outbound_views.action, name="retained-receipt"),
    path("shipments/<int:pk>/resolve/", outbound_views.action, name="retained-resolve"),
    path("", views.overview, name="disposition"),
    path("rule/", views.action, name="retention-record"),
    path("new/", views.action, name="instruction-record"),
    path("notices/<int:notice_id>/record/", views.action, name="instruct-withdrawal"),
    path("notices/<int:notice_id>/decline/", withdrawal_views.decline, name="decline-withdrawal"),
    path("<int:pk>/", views.detail, name="disposition-detail"),
    path("<int:pk>/approve/", views.approve, name="instruction-approve"),
    path("items/<int:item_id>/", views.action, name="disposition-execute"),
]
