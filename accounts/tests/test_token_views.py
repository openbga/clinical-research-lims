"""Staff account menu, named token issue, one-time display and prompt revocation."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.api_tokens import issue_token
from accounts.grant_ends import end_of
from accounts.models import ApiToken
from clients.models import Client

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

PAGE = reverse("account-api-tokens")
ISSUE = reverse("account-api-token-issue")
LOOKUP = reverse("lookup", args=["token-accounts"])


@pytest.mark.confirmation
@pytest.mark.requirement("API-006")
def test_admin_confirms_and_secret_only_appears_in_the_issue_response(client, make_user):
    admin = make_user("issuer", "admin", credentials_locked=True)
    owner = make_user("reader", "data_manager", credentials_locked=True)
    client.force_login(admin)
    assert ISSUE.encode() in client.get(PAGE).content
    assert b'name="confirm_password"' in client.get(ISSUE).content
    data = {"account": owner.pk, "label": "Nightly check", "end_date": timezone.localdate()}
    assert client.post(ISSUE, data).context["form"].errors["confirm_password"]
    assert not ApiToken.objects.exists()
    response = client.post(ISSUE, {**data, "confirm_password": PASSWORD})
    assert "no-store" in response["Cache-Control"]
    secret = response.context["secret"]
    assert response.content.count(secret.encode()) == 1
    assert b"data-vr-forget" in response.content
    assert b'hx-history="false"' in response.content
    assert secret not in str(dict(client.session))
    token = ApiToken.objects.get()
    assert token.account == owner and token.issued_by == admin
    # A resubmission cannot recover the secret or silently issue a second active token.
    duplicate = client.post(ISSUE, data)
    assert duplicate.context["form"].non_field_errors()
    assert ApiToken.objects.count() == 1
    for page in (duplicate, client.get(ISSUE), client.get(PAGE)):
        assert secret.encode() not in page.content and token.digest.encode() not in page.content


@pytest.mark.requirement("API-005")
def test_admin_chooses_eligible_accounts_and_corrects_invalid_form(client, make_user):
    admin = make_user("issuer", "admin")
    staff = make_user("staff-reader", "analyst", first_name="Example")
    make_user("staff-inactive", "data_manager", is_active=False)
    billing = make_user("staff-billing", "billing")
    make_user("staff-portal", client=Client.objects.create(name="Example organization"))
    client.force_login(admin)
    assert client.get(LOOKUP, {"q": "staff"}).json()["results"] == [
        {"value": str(staff.pk), "text": "Example (staff-reader)"}
    ]
    assert client.get(LOOKUP, {"q": "staff", "page": 2}).json()["results"] == []
    data = {"label": "Inventory", "end_date": timezone.localdate() + timedelta(days=366)}
    assert client.post(ISSUE, {**data, "account": billing.pk}).context["form"].errors["account"]
    response = client.post(ISSUE, {**data, "account": staff.pk})
    assert response.context["form"].non_field_errors()
    assert b"Example (staff-reader)" in response.content and b"Inventory" in response.content
    assert not ApiToken.objects.exists()


@pytest.mark.requirement("API-007")
def test_only_owner_and_admin_can_see_and_revoke_even_after_roles_end(client, make_user):
    admin = make_user("issuer", "admin")
    owner = make_user("reader", "reviewer")
    token, _ = issue_token(
        actor=admin, account_id=owner.pk, label="Inventory", end_date=timezone.localdate()
    )
    revoke = reverse("account-api-token-revoke", args=[token.pk])
    client.force_login(admin)
    assert revoke.encode() in client.get(PAGE).content
    client.force_login(make_user("other", "reviewer"))
    response = client.get(PAGE)
    assert b"No tokens issued yet" in response.content
    assert ISSUE.encode() not in response.content and revoke.encode() not in response.content
    assert client.post(revoke).status_code == 403
    owner.groups.clear()
    client.force_login(owner)
    assert revoke.encode() in client.get(PAGE).content
    assert client.get(revoke).status_code == 405
    assert client.post(revoke).url == PAGE
    client.force_login(admin)
    assert b"This token is no longer active." in client.post(revoke, follow=True).content
    page = client.get(PAGE)
    assert b"Revoked" in page.content and revoke.encode() not in page.content


@pytest.mark.parametrize("portal", [True, False])
@pytest.mark.requirement("API-005")
def test_staff_role_is_not_issuance_and_portal_has_no_token_menu(client, make_user, portal):
    user = (
        make_user("site", client=Client.objects.create(name="Example organization"))
        if portal
        else make_user("staff", "supervisor", is_staff=True, is_superuser=True)
    )
    client.force_login(user)
    menu = client.get(reverse("account-sessions"))
    assert (PAGE.encode() in menu.content) is (not portal)
    assert client.get(PAGE).status_code == (403 if portal else 200)
    assert client.get(ISSUE).status_code == client.post(ISSUE).status_code == 403
    assert client.get(LOOKUP).status_code == 403
    assert not ApiToken.objects.exists()


def test_token_list_pages_newest_first_without_per_row_queries(
    client, make_user, django_assert_max_num_queries
):
    admin = make_user("issuer", "admin")
    owner = make_user("reader", "data_manager")
    ApiToken.objects.bulk_create(
        ApiToken(
            issued_by=admin,
            account=owner,
            label=f"Monitor {n:02}",
            digest=f"{n:064x}",
            ends_at=end_of(timezone.localdate()),
        )
        for n in range(26)
    )
    client.force_login(admin)
    with django_assert_max_num_queries(35):
        first = client.get(PAGE)
    assert first.context["tokens"].paginator.count == 26
    assert first.content.index(b"Monitor 25") < first.content.index(b"Monitor 01")
    assert b"Monitor 00" not in first.content and b'rel="next"' in first.content
    second = client.get(PAGE, {"page": 2})
    assert b"Monitor 00" in second.content and b"Monitor 01" not in second.content
    assert b'rel="prev"' in second.content
