import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from clients.models import Client, ClientSite
from studies.services import add_site, create_study


@pytest.fixture
def staff(db):
    def create(username, *roles):
        user = User.objects.create_user(username, f"{username}@example.invalid")
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return create


@pytest.fixture
def manager(staff):
    return staff("lead", "study_manager")


@pytest.fixture
def study(manager):
    return create_study(
        actor=manager,
        code="TEST-73",
        title="Synthetic study",
        sponsor="Example Sponsor",
        label="1.0",
    )


@pytest.fixture
def site(study, manager):
    site = ClientSite.objects.create(
        client=Client.objects.create(name="Example Research Center"), name="East campus"
    )
    add_site(actor=manager, study_id=study.pk, site_id=site.pk, code="E1")
    return site
