from django.urls import path

from . import assembly_views, definition_views, resupply_views, shipment_views, views

urlpatterns = [
    path("resupply/", resupply_views.overview, name="kit-resupply"),
    path("resupply/<int:site>/<int:version>/", resupply_views.detail, name="kit-stock"),
    path("resupply/<int:site>/<int:version>/minimum/", resupply_views.minimum, name="kit-minimum"),
    path("requests/<int:pk>/decline/", resupply_views.process, name="kit-decline"),
    path("requests/<int:pk>/send/", resupply_views.process, name="kit-fulfil"),
    path("shipments/", shipment_views.overview, name="kit-shipments"),
    path("shipments/send/", shipment_views.send, name="kit-send"),
    path("shipments/<int:pk>/", shipment_views.detail, name="kit-shipment"),
    path("items/<int:pk>/resolve/", shipment_views.resolve, name="kit-resolve"),
    path("batches/", assembly_views.overview, name="kit-batches"),
    path("versions/<int:pk>/assemble/", assembly_views.create, name="kit-assemble"),
    path("batches/<int:pk>/", assembly_views.detail, name="kit-batch"),
    path("studies/<int:pk>/", definition_views.overview, name="study-kits"),
    path("plans/<int:pk>/new/", definition_views.create, name="kit-definition-create"),
    path("versions/<int:pk>/add/", definition_views.change, name="kit-component-add"),
    path("versions/<int:pk>/approve/", definition_views.change, name="kit-definition-approve"),
    path("versions/<int:pk>/retire/", definition_views.change, name="kit-definition-retire"),
    path("", views.overview, name="kit-materials"),
    path("materials/new/", views.action, name="kit-material-create"),
    path("materials/<int:pk>/", views.material_detail, name="kit-material"),
    path("materials/<int:pk>/correct/", views.action, name="kit-material-correct"),
    path("materials/<int:pk>/receive/", views.action, name="kit-lot-receive"),
    path("lots/<int:pk>/", views.lot_detail, name="kit-lot"),
    path("lots/<int:pk>/correct/", views.action, name="kit-lot-correct"),
    path("lots/<int:pk>/adjust/", views.action, name="kit-stock-adjust"),
    path("lots/<int:pk>/status/", views.action, name="kit-status-change"),
]
