from django.urls import path

from . import actions, closeout_views, views

urlpatterns = [
    path("", views.study_list, name="study-list"),
    path("new/", actions.study_create, name="study-create"),
    path("<int:pk>/", views.study_detail, name="study-detail"),
    path("<int:pk>/closeout/", closeout_views.study_closeout, name="study-closeout"),
    path("<int:pk>/sites/new/", actions.add_access, name="study-site-add"),
    path("sites/<int:pk>/change/", actions.change_access, name="study-site-change"),
    path("<int:pk>/team/new/", actions.add_access, name="study-member-add"),
    path("team/<int:pk>/change/", actions.change_access, name="study-member-change"),
    path("protocols/<int:pk>/", views.protocol_detail, name="protocol-detail"),
    path("protocols/<int:pk>/edit/", actions.draft_action, name="protocol-edit"),
    path("protocols/<int:pk>/amend/", actions.protocol_action, name="protocol-amend"),
    path("protocols/<int:pk>/publish/", actions.protocol_action, name="protocol-publish"),
    path("protocols/<int:pk>/visits/new/", actions.draft_action, name="plan-add"),
    path("plans/<int:pk>/edit/", actions.draft_action, name="plan-edit"),
    path("plans/<int:pk>/remove/", actions.draft_action, name="plan-remove"),
    path("plans/<int:pk>/requirements/new/", actions.draft_action, name="requirement-add"),
    path("requirements/<int:pk>/edit/", actions.draft_action, name="requirement-edit"),
    path("requirements/<int:pk>/remove/", actions.draft_action, name="requirement-remove"),
    path("<int:pk>/participants/", views.participant_list, name="participant-list"),
    path("<int:pk>/participants/new/", actions.registration, name="participant-create"),
    path("participants/<int:pk>/", views.participant_detail, name="participant-detail"),
    path("participants/<int:pk>/visits/new/", actions.registration, name="visit-create"),
    path("visits/", views.visit_list, name="visit-list"),
    path("visits/<int:pk>/", views.visit_detail, name="visit-detail"),
    path("visits/<int:pk>/status/", actions.visit_status, name="visit-status"),
]
