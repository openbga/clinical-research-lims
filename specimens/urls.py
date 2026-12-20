from django.urls import include, path

from . import views

urlpatterns = [
    path("disposition/<int:study_id>/", include("specimens.disposition_urls")),
    path("storage/", include("specimens.storage_urls")),
    path("", views.specimen_list, name="specimen-list"),
    path("visit/<int:pk>/", views.reconcile, name="reconcile-visit"),
    path("visit/<int:pk>/dispatch/", views.action, name="specimen-dispatch"),
    path("visit/<int:pk>/unexpected/", views.action, name="specimen-unexpected"),
    path("<int:pk>/", views.detail, name="specimen-detail"),
    path("<int:pk>/arrival/", views.action, name="specimen-correct-arrival"),
    path("<int:pk>/receive/", views.action, name="specimen-receive"),
    path("<int:pk>/missing/", views.action, name="specimen-missing"),
    path("<int:pk>/aliquot/", views.action, name="specimen-aliquot"),
    path("<int:pk>/store/", views.action, name="specimen-store"),
    path("<int:pk>/take-out/", views.action, name="specimen-take-out"),
    path("<int:pk>/custody/", views.action, name="specimen-custody"),
    path("discrepancies/", views.discrepancy_list, name="discrepancy-list"),
    path("discrepancies/<int:pk>/assign/", views.action, name="discrepancy-assign"),
    path("discrepancies/<int:pk>/resolve/", views.action, name="discrepancy-resolve"),
]
