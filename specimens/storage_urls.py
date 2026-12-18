from django.urls import path

from . import storage_views as views

urlpatterns = [
    path("", views.overview, name="storage-list"),
    path("new/", views.action, name="storage-unit-create"),
    path("<int:pk>/retire/", views.action, name="storage-unit-retire"),
    path("<int:pk>/boxes/new/", views.action, name="storage-box-create"),
    path("boxes/<int:pk>/", views.box_detail, name="storage-box"),
    path("boxes/<int:pk>/retire/", views.action, name="storage-box-retire"),
    path("studies/<int:pk>/", views.inventory, name="storage-inventory"),
    path("studies/<int:pk>/inventory.csv", views.download, name="storage-download"),
]
