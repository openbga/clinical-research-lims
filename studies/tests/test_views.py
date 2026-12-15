import secrets
from datetime import date

import pytest
from django.urls import reverse

from clients.models import Client, ClientSite
from core.models import AccessRecord
from studies.models import Participant, Study
from studies.tests.factories import make_visit


def url(route, instance=None):
    return reverse(route, args=[instance.pk] if instance else [])


def test_create_a_study_and_schedule_a_visit_from_the_forms(manager, client):
    client.force_login(manager)
    response = client.post(
        url("study-create"),
        {
            "code": "TEAM-1",
            "title": "Example schedule",
            "sponsor": "Example sponsor",
            "label": "1.0",
        },
    )
    assert response.status_code == 302
    study = Study.objects.get()
    assert response.url == url("study-detail", study)
    draft = study.protocols.get()
    assert client.get(response.url).status_code == 200
    assert client.get(url("protocol-detail", draft)).status_code == 200
    assert (
        client.post(
            url("plan-add", draft),
            {
                "name": "Visit A",
                "timepoint": "Morning",
                "day": 1,
                "early_days": 0,
                "late_days": 1,
                "expected_revision": 1,
            },
        ).status_code
        == 302
    )
    plan = draft.plans.get()
    form = client.get(url("requirement-add", plan))
    assert b"Sponsor mappings apply across versions" in form.content
    assert (
        client.post(
            url("requirement-add", plan),
            {"specimen_type": "Matrix A", "test_code": "MX", "unit": "AU", "expected_revision": 2},
        ).status_code
        == 302
    )
    publication = client.get(url("protocol-publish", draft))
    assert b"Existing visits keep their original versions." in publication.content
    assert b"Review any new codes" not in publication.content
    assert (
        client.post(
            url("protocol-publish", draft), {"reason": "Ready", "expected_revision": 3}
        ).status_code
        == 302
    )
    site = ClientSite.objects.create(
        client=Client.objects.create(name="Test organization"), name="Site A"
    )
    assert (
        client.post(url("study-site-add", study), {"site": site.pk, "code": "AB"}).status_code
        == 302
    )
    response = client.post(
        url("participant-create", study),
        {
            "study_site": study.study_sites.get().pk,
            "code": "P-3",
            "reference_on": "2026-01-15",
            "protocol_id": draft.pk,
        },
    )
    assert response.status_code == 302
    participant = Participant.objects.get()
    visit = participant.visits.get()
    assert visit.scheduled_on == date(2026, 1, 15)
    assert client.get(response.url).status_code == 200
    response = client.get(url("visit-detail", visit))
    assert response.status_code == 200
    assert url("reconcile-visit", visit) in response.content.decode()
    assert AccessRecord.objects.filter(
        object_type="studies.visit", object_id=str(visit.pk)
    ).exists()


def test_assigned_pages_and_cross_study_scope(manager, staff, client):
    visit = make_visit(manager)
    participant = visit.participant
    study = participant.study
    peer = staff("other", "supervisor")
    client.force_login(peer)
    for route, obj in [
        ("study-detail", study),
        ("participant-list", study),
        ("participant-detail", participant),
        ("visit-detail", visit),
        ("protocol-detail", visit.plan.protocol),
        ("participant-create", study),
    ]:
        assert client.get(url(route, obj)).status_code == 404
    for name in ("study-list", "visit-list"):
        response = client.get(url(name))
        assert response.status_code == 200
        assert study.code not in response.content.decode()
    client.force_login(manager)
    for route, obj in [
        ("study-list", None),
        ("study-detail", study),
        ("participant-list", study),
        ("participant-detail", participant),
        ("visit-list", None),
        ("visit-detail", visit),
        ("protocol-detail", visit.plan.protocol),
        ("participant-create", study),
        ("visit-create", participant),
        ("study-site-add", study),
        ("study-member-add", study),
        ("study-site-change", study.study_sites.get()),
        ("study-member-change", study.members.get()),
        ("study-create", None),
        ("protocol-amend", visit.plan.protocol),
    ]:
        response = client.get(url(route, obj))
        assert response.status_code == 200, route
    outsider = staff("billing", "billing")
    client.force_login(outsider)
    assert client.get(url("study-list")).status_code == 403
    assert client.get(url("visit-detail", visit)).status_code == 403


@pytest.mark.confirmation
def test_study_access_requires_real_account_confirmation(study, manager, staff, client):
    from core.models import AuditEvent

    password = secrets.token_urlsafe(18)
    manager.set_password(password)
    manager.save(update_fields=["password"])
    colleague = staff("reader", "analyst")
    client.force_login(manager)
    path = url("study-member-add", study)
    page = client.get(path).content.decode()
    assert "Confirm it is you" in page and 'name="confirm_password"' in page
    assert client.post(path, {"user": colleague.pk}).status_code == 200
    assert not study.members.filter(user=colleague).exists()
    result = client.post(path, {"user": colleague.pk, "confirm_password": password})
    assert result.status_code == 302
    member = study.members.get(user=colleague)
    entry = AuditEvent.objects.get(action="study.member_added", object_id=str(member.pk))
    assert password not in str(entry.after) and entry.actor == manager
    assert (
        'name="confirm_password"'
        not in client.get(url("study-member-change", member)).content.decode()
    )


def test_draft_queue_and_label_edit_require_current_revision(study, manager, client):
    published = make_visit(manager, code="OTHER")
    draft = study.protocols.get()
    client.force_login(manager)
    result = client.get(url("study-list"), {"draft": "yes"})
    assert list(result.context["page_obj"]) == [study]
    result = client.get(url("study-list"), {"draft": "no"})
    assert list(result.context["page_obj"]) == [published.participant.study]
    correction = url("protocol-edit", draft)
    assert client.get(correction).status_code == 200
    assert client.get(url("protocol-edit", published.plan.protocol)).status_code == 404
    values = {"label": "2.0", "reason": "Corrected sponsor label", "expected_revision": 1}
    response = client.post(correction, values)
    assert response.status_code == 302 and response.url == url("protocol-detail", draft)
    assert client.post(correction, {**values, "label": "2.1"}).status_code == 200
    draft.refresh_from_db()
    assert draft.label == "2.0"
    page = client.get(response.url)
    assert "1.0 → 2.0" in page.content.decode()


def test_only_export_roles_see_study_transfer_link(manager, staff, client):
    data_manager = staff("data", "data_manager")
    study = make_visit(manager, data_manager).participant.study
    client.force_login(manager)
    page = url("study-detail", study)
    assert url("transfer-study", study) not in client.get(page).content.decode()
    client.force_login(data_manager)
    assert url("transfer-study", study) in client.get(page).content.decode()
