from django.urls import path

from . import views

urlpatterns = [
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
