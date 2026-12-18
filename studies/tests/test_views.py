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
            {
                "specimen_type": "Matrix A",
                "storage_condition": "frozen",
                "test_code": "MX",
                "unit": "AU",
                "expected_revision": 2,
            },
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


def test_study_picker_limits_search_and_selection_to_current_assignments(
    study, manager, staff, site, client
):
    from accounts.models import User
    from studies.services import add_member, change_member

    lookup = reverse("lookup", args=["study-picker"])
    picker = url("study-list")
    reader = staff("reader", "analyst")
    add_member(actor=manager, study_id=study.pk, user_id=reader.pk)
    other = make_visit(manager, code="OTHER-202").participant.study
    client.force_login(reader)
    result = client.get(lookup, {"q": "synthetic sponsor"}).json()
    assert result["results"] == [{"value": str(study.pk), "text": f"{study.code} · {study.title}"}]
    assert client.get(lookup, {"q": other.code}).json()["results"] == []
    assert client.get(picker, {"open_study": study.pk}).url == url("study-detail", study)
    for value in (other.pk, "malformed", "9" * 100):
        assert client.get(picker, {"open_study": value}).status_code == 404

    change_member(
        actor=manager,
        study_id=study.pk,
        user_id=reader.pk,
        expected_revision=1,
        reason="Assignment ended",
    )
    assert client.get(lookup).json()["results"] == []
    assert client.get(picker, {"open_study": study.pk}).status_code == 404
    assert client.get(url("study-detail", study)).status_code == 404
    assert not AccessRecord.objects.filter(account=reader, object_type="studies.protocol").exists()

    portal = User.objects.create_user("portal", "site@example.invalid", client=site.client)
    for user in (portal, staff("billing", "billing")):
        client.force_login(user)
        assert client.get(lookup).status_code == 403
        assert client.get(picker, {"open_study": study.pk}).status_code == 403


def test_study_picker_pages_and_orders_search_results_for_admin(staff, client):
    client.force_login(staff("admin", "admin"))
    Study.objects.bulk_create(
        Study(code=f"DEMO-{n:02}", title="Schedule", sponsor="Example") for n in reversed(range(21))
    )
    lookup = reverse("lookup", args=["study-picker"])
    first = client.get(lookup, {"q": "demo"}).json()
    second = client.get(lookup, {"q": "demo", "page": 2}).json()
    assert len(first["results"]) == 20 and first["more"]
    assert not second["more"]
    assert second["results"][0]["text"] == "DEMO-20 · Schedule"


def test_study_schedule_uses_current_until_publication_and_records_only_the_read_version(
    manager, staff, client
):
    from studies.protocols import amend_protocol

    reader = staff("reader", "analyst")
    visit = make_visit(manager, reader)
    study, current = visit.participant.study, visit.plan.protocol
    draft = amend_protocol(
        actor=manager, study_id=study.pk, source_id=current.pk, label="2", reason="Amend visit"
    )
    extra = draft.plans.create(name="Follow-up", day=7, early_days=1, late_days=2)
    client.force_login(manager)
    result = client.get(url("study-detail", study), {"plan": extra.pk})
    assert result.context["plans"] == [visit.plan]
    assert result.context["selected"] is None
    page = result.content.decode()
    assert "MX1" in page and "Matrix B" in page and "Follow-up" not in page
    assert url("protocol-detail", draft) in page and url("plan-edit", visit.plan) not in page
    assert url("requirement-add", visit.plan) not in page
    assert set(
        AccessRecord.objects.filter(account=manager).values_list("object_type", "object_id")
    ) == {("studies.study", str(study.pk)), ("studies.protocol", str(current.pk))}

    client.force_login(reader)
    result = client.get(url("protocol-detail", draft), {"plan": extra.pk})
    assert result.context["missing"] == [extra]
    assert result.context["selected"] == extra
    page = result.content.decode()
    assert "Follow-up" in page and "1d early / 2d late" in page
    assert url("plan-edit", extra) not in page and url("requirement-add", extra) not in page
    assert client.get(url("plan-edit", extra)).status_code == 403


def test_draft_schedule_loads_all_requirements_in_one_query(study, manager, client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    draft = study.protocols.get()
    client.force_login(manager)
    assert b"No planned visits" in client.get(url("study-detail", study)).content
    for day in reversed(range(1, 32)):
        plan = draft.plans.create(day=day, name=f"Visit {day}")
        plan.requirements.create(
            test_code=f"TEST-{day}", storage_condition="ambient", specimen_type="Matrix", unit="AU"
        )
    for path in (url("study-detail", study), url("protocol-detail", draft)):
        with CaptureQueriesContext(connection) as captured:
            response = client.get(path)
        assert [p.day for p in response.context["plans"]] == list(range(1, 32))
        assert response.context["ready"] and response.context["can_edit"]
        assert b"TEST-31" in response.content
        assert sum('FROM "studies_requirement"' in q["sql"] for q in captured) == 1


def test_study_schedule_groups_tests_after_a_move_and_hides_locked_draft_controls(
    study, manager, client
):
    from studies.tests.closeout_helpers import lock

    draft = study.protocols.get()
    plan = draft.plans.create(name="Baseline", day=1)
    first, second = [
        plan.requirements.create(
            test_code=code, storage_condition="ambient", specimen_type="Matrix A", unit="AU"
        )
        for code in ("MX1", "MX2")
    ]
    # A moved test can have a lower primary key than its container.
    first.container = second
    first.save(update_fields=["container"])
    client.force_login(manager)
    path = url("study-detail", study)
    edit = url("requirement-edit", first)
    page = client.get(path)
    assert page.context["plans"][0].containers == [second]
    assert page.context["plans"][0].containers[0].tests == [second, first]
    assert "1 expected container" in page.content.decode()
    assert edit in page.content.decode()
    lock(manager, study)
    locked = client.get(path).content.decode()
    assert "Study locked" in locked and "MX1" in locked and "MX2" in locked
    assert edit not in locked and url("requirement-test-add", second) not in locked
    assert url("plan-add", draft) not in locked and url("plan-edit", plan) not in locked
