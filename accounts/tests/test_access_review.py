"""The access review records decisions without changing any grants."""

import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts import access_reviews
from accounts.grant_ends import database_today, end_of
from accounts.models import AccessReview, CapabilityEnd, User
from clients.models import Client, ClientSite, PortalAccess
from core.models import AccessKind, AccessRecord, AuditEvent
from studies.models import Study, StudyMember

pytestmark = pytest.mark.django_db
URL = reverse("access-review")


@pytest.fixture
def admin(client, make_user):
    administrator = make_user("manager", "admin")
    client.force_login(administrator)
    return administrator


@pytest.fixture
def people(make_user, capability):
    staff = make_user("worker", "analyst", last_login=timezone.now() - timedelta(days=20))
    staff.user_permissions.add(capability)
    staff.groups.get().permissions.add(capability)
    CapabilityEnd.objects.create(
        user=staff, permission=capability, ends_at=end_of(database_today())
    )
    for code, active in [("S-1", True), ("S-2", False)]:
        study = Study.objects.create(code=code, title="Study title withheld", sponsor="Sponsor")
        StudyMember.objects.create(study=study, user=staff, is_active=active)
    org = Client.objects.create(name="Example office")
    portal = make_user("site", client=org)
    grant = PortalAccess.objects.create(
        user=portal, client=org, ends_at=end_of(database_today() + timedelta(days=5))
    )
    grant.sites.add(ClientSite.objects.create(client=org, name="East", code="E1"))
    return staff, portal


def submission(client):
    return {
        "expected": client.get(URL).context["form"]["expected"].value(),
        "period_start": database_today() - timedelta(days=30),
        "period_end": database_today(),
        "changes": "worker REF-123",
        "confirmed": "on",
        "note": "Routine check",
    }


def download(client, key, **filters):
    response = client.get(URL, {"download": key, **filters})
    assert "no-store" in response["Cache-Control"]
    assert response["Content-Type"].startswith("text/csv")
    return {row["username"]: row for row in csv.DictReader(io.StringIO(response.content.decode()))}


@pytest.mark.requirement("ACC-009")
def test_directory_and_recorded_downloads(client, admin, people):
    staff, portal = people
    inactive = User.objects.create(username="former", is_active=False)
    page = client.get(URL)
    assert b"Study title withheld" not in page.content
    assert b"Inactive" in page.content
    assert b"East (E1)" in page.content
    assert b"Can do an example" in page.content
    current = download(client, "current")
    assert set(current) == {admin.username, portal.username, staff.username, inactive.username}
    assert current["worker"]["active_studies"] == "S-1"
    assert current["worker"]["ended_studies"] == "S-2"
    assert "example_capability / analyst" in current["worker"]["capabilities"]
    assert "direct (last day" in current["worker"]["capabilities"]
    assert current["site"]["sites"] == f"East (E1) #{portal.portal_access.sites.get().pk}"
    assert current["site"]["organization"] == "Example office"
    assert current["site"]["grant_last_day"] == str(database_today() + timedelta(days=5))
    assert current["former"]["active"] == "False"
    files = AccessRecord.objects.filter(account=admin, kind=AccessKind.FILE)
    assert files.filter(object_type="accounts.user").count() == 4

    before, _, _ = access_reviews.directory(admin)
    post = submission(client)
    assert client.post(URL, post).status_code == 302
    review = AccessReview.objects.get()
    assert review.reviewer == admin and review.previous is None
    assert review.period_start == post["period_start"]
    assert access_reviews.directory(admin)[0] == before
    stored = json.dumps(review.accounts)
    for hidden in ("Study title withheld", "Sponsor", staff.email, staff.password):
        assert hidden not in stored
    event = AuditEvent.objects.get(action=access_reviews.ACTION)
    assert event.actor == admin and event.object_id == str(review.pk)
    assert event.after == {"accounts": 4, "changed": 1}
    assert b"Changed" in client.get(URL).content and b"REF-123" in client.get(URL).content

    staff.groups.clear()
    portal.username = "renamed"
    portal.save(update_fields=["username"])
    past = download(client, review.pk)
    assert past["worker"]["roles"] == "analyst"
    assert past["worker"]["outcome"] == "changed"
    assert past["worker"]["reference"] == "REF-123"
    assert past["site"]["outcome"] == "kept"
    assert past["site"]["reviewer"] == admin.username
    assert past["site"]["note"] == post["note"]
    assert files.filter(object_type="accounts.accessreview", object_id=str(review.pk)).exists()
    assert client.post(URL, {**submission(client), "changes": ""}).status_code == 302
    assert AccessReview.objects.latest("pk").previous == review
    for operation in [lambda: AccessReview.objects.update(note="Rewrite"), review.delete]:
        with pytest.raises(DatabaseError), transaction.atomic():
            operation()


def test_filters_intersect_and_include_never_signed_in(client, admin, people):
    assert set(download(client, "current", idle=20)) == {"worker", "site"}
    assert set(download(client, "current", ending=0)) == {"worker"}
    assert set(download(client, "current", idle=21, ending=5)) == {"site"}
    PortalAccess.objects.update(ends_at=end_of(database_today() - timedelta(days=1)))
    CapabilityEnd.objects.update(ends_at=end_of(database_today() - timedelta(days=1)))
    assert download(client, "current")["site"]["grant_ended"] == "True"
    assert client.get(URL, {"ending": 5}).context["rows"] == []
    invalid = client.get(URL, {"idle": -1, "download": "current"})
    assert invalid.context["rows"] == [] and invalid.context["form"] is None


def retry_stale_review(client, post):
    assert b"Reload and compare" in client.post(URL, post).content
    assert not AccessReview.objects.exists()
    events = AuditEvent.objects.filter(action=access_reviews.ACTION)
    assert not events.exists()

    assert client.post(URL, submission(client)).status_code == 302
    review = AccessReview.objects.get()
    assert events.get().object_id == str(review.pk)
    return download(client, review.pk)


@pytest.mark.requirement("ACC-005")
def test_ending_study_assignment_invalidates_review(client, admin, people):
    staff, _ = people
    post = submission(client)
    StudyMember.objects.filter(user=staff, study__code="S-1").update(is_active=False)

    row = retry_stale_review(client, post)[staff.username]
    assert row["active_studies"] == ""
    assert row["ended_studies"] == "S-1; S-2"


@pytest.mark.requirement("ACC-006")
def test_direct_capability_last_day_invalidates_review(client, admin, people):
    staff, _ = people
    post = submission(client)
    last_day = database_today() + timedelta(days=2)
    CapabilityEnd.objects.filter(user=staff).update(ends_at=end_of(last_day))

    row = retry_stale_review(client, post)[staff.username]
    assert f"example_capability / direct (last day {last_day})" in row["capabilities"]


@pytest.mark.requirement("ACC-006")
def test_portal_grant_last_day_invalidates_review(client, admin, people):
    _, portal = people
    post = submission(client)
    last_day = database_today() + timedelta(days=2)
    PortalAccess.objects.filter(user=portal).update(ends_at=end_of(last_day))

    row = retry_stale_review(client, post)[portal.username]
    assert row["grant_last_day"] == str(last_day)


@pytest.mark.requirement("ACC-007")
def test_same_name_sites_and_deactivation_invalidate_review(client, admin, people):
    portal = people[1]
    grant = portal.portal_access
    first, second = [ClientSite.objects.create(client=portal.client, name="West") for _ in range(2)]
    grant.sites.set([first])
    post = submission(client)
    grant.sites.set([second])
    assert b"Reload and compare" in client.post(URL, post).content
    post = submission(client)
    second.is_active = False
    second.save()
    assert b"Reload and compare" in client.post(URL, post).content
    assert not AccessReview.objects.exists()
    grant.whole_organization = True
    grant.save()
    assert client.post(URL, submission(client)).status_code == 302
    review = AccessReview.objects.get()
    row = download(client, review.pk)["site"]
    assert row["organization_id"] == str(portal.client_id)
    assert row["all_sites"] == "True"
    assert f"West #{first.pk}" in row["sites"]
    assert f"West #{second.pk} (inactive)" in row["sites"]


@pytest.mark.requirement("ACC-008")
def test_sign_in_during_review_is_recorded_without_invalidating_access(client, admin, people):
    post = submission(client)
    staff = people[0]
    now = timezone.now()
    User.objects.filter(pk=staff.pk).update(last_login=now)
    assert client.post(URL, post).status_code == 302
    assert (
        download(client, AccessReview.objects.get().pk)["worker"]["last_sign_in"] == now.isoformat()
    )


@pytest.mark.requirement("ACC-004")
def test_invalid_review_and_stale_submission(client, admin, people):
    post = submission(client)
    for invalid in [
        {"changes": "worker"},
        {"changes": "worker REF-1\nworker REF-2"},
        {"changes": "unknown REF-1"},
        {"note": " "},
        {"confirmed": ""},
        {"period_start": database_today() + timedelta(days=1)},
        {"period_end": database_today() + timedelta(days=1)},
        {"expected": "invalid"},
    ]:
        form = client.post(URL, {**post, **invalid}).context["form"]
        assert form.errors
    people[0].groups.clear()
    assert b"Reload and compare" in client.post(URL, post).content
    assert not AccessReview.objects.exists()
    post = submission(client)
    assert client.post(URL, post).status_code == 302
    assert b"Reload and compare" in client.post(URL, post).content
    assert AccessReview.objects.count() == 1


@pytest.mark.requirement("ACC-003")
def test_supervisor_owner_and_portal_cannot_read_download_or_record(
    client, admin, people, make_user
):
    post = submission(client)
    assert client.post(URL, post).status_code == 302
    review = AccessReview.objects.get()
    for person in (
        make_user("lead", "supervisor"),
        make_user("owner", is_superuser=True),
        people[1],
    ):
        client.force_login(person)
        for params in [{}, {"download": "current"}, {"download": review.pk}]:
            assert client.get(URL, params).status_code == 403
        assert client.post(URL, post).status_code == 403
        assert not AccessRecord.objects.filter(account=person, kind=AccessKind.FILE).exists()
    admin.groups.clear()
    post.pop("confirmed")
    with pytest.raises(PermissionDenied):
        access_reviews.record_review(actor=admin, **post)
    assert AccessReview.objects.count() == 1


@pytest.mark.requirement("ACC-010")
def test_audit_failure_rolls_back_review(client, admin, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr(access_reviews, "record_event", fail)
    post = submission(client)
    post.pop("confirmed")
    post["changes"] = ""
    with pytest.raises(RuntimeError, match="audit failed"):
        access_reviews.record_review(actor=admin, **post)
    assert not AccessReview.objects.exists()


def test_csv_protects_free_text_and_retains_original_review(client, admin):
    post = submission(client)
    post.update(changes="manager =ref", note="+value")
    assert client.post(URL, post).status_code == 302
    review = AccessReview.objects.get()
    row = download(client, review.pk)["manager"]
    assert row["reference"] == "'=ref" and row["note"] == "'+value"
    assert review.note == "+value"


def test_directory_query_budget(admin, people, django_assert_max_num_queries):
    User.objects.bulk_create(
        [User(username=f"person{i}", email=f"person{i}@example.invalid") for i in range(60)]
    )
    with django_assert_max_num_queries(12):
        rows, _, _ = access_reviews.directory(admin)
        assert len(rows) == 63


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("ACC-011")
def test_concurrent_first_reviews_only_one_succeeds(admin, client, monkeypatch):
    post = submission(client)
    post.pop("confirmed")
    post["changes"] = ""
    barrier = Barrier(2, timeout=15)
    directory = access_reviews.directory

    def simultaneous(actor):
        reading = directory(actor)
        barrier.wait()
        return reading

    def submit():
        try:
            access_reviews.record_review(actor=admin, **post)
            return True
        except ValidationError as exc:
            assert "Reload and compare" in str(exc)
            return False
        finally:
            connections.close_all()

    monkeypatch.setattr(access_reviews, "directory", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        assert sorted(f.result(timeout=30) for f in futures) == [False, True]
    assert (
        AccessReview.objects.count()
        == AuditEvent.objects.filter(action=access_reviews.ACTION).count()
        == 1
    )
