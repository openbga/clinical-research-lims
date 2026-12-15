import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from clients.models import PortalAccess
from studies.tests.factories import make_visit


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def account():
    def create(name, role=None, **kwargs):
        user = User.objects.create_user(name, f"{name}@example.invalid", **kwargs)
        if role:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return create


@pytest.fixture
def receiver(account):
    return account("receiving", "client_services")


@pytest.fixture
def visit(receiver):
    return make_visit(receiver)


@pytest.fixture
def site_user(visit, account):
    site = visit.participant.site
    user = account("site_user", client=site.client)
    access = PortalAccess.objects.create(user=user, client=site.client)
    access.sites.add(site)
    return user
