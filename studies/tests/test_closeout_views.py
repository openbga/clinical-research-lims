"""Role-specific counts, safe stale submissions and historical reads during closeout."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import AccessKind, AccessRecord, AuditEvent
from results import views as result_views
from results.tests.factories import release_result
from specimens import services as receiving
from specimens.models import Shipment
from specimens.tests.factories import arrival, manifest
from studies import services
from studies.models import StudyMember
from studies.tests.factories import amend_result_formats, make_visit
from transfers import services as transfers
from transfers.layout import csv_bytes
from transfers.models import State

from .closeout_helpers import deliver, lock, prepare, sheet


def url(route, *records):
    return reverse(route, args=[record.pk for record in records])


def test_no_primary_line_never_looks_reconciled(closeout_team, client):
    t = closeout_team
    Shipment.objects.create(
        visit=t.visit,
        reference="Incomplete",
        dispatched_at=timezone.now(),
        declared_by=t.supervisor,
    )
    client.force_login(t.supervisor)
    checklist = client.get(url("study-closeout", t.study))
    check = next(row for row in checklist.context["checks"] if row.count)
    assert list(client.get(check.url).context["page_obj"]) == [t.visit]
    page = client.get(url("reconcile-visit", t.visit))
    assert page.context["incomplete_manifest"] and b">Reconciled</" not in page.content
    assert b"Report this visit to a supervisor" in page.content


def test_checklist_never_exposes_values_or_an_unavailable_worklist(
    closeout_received, staff, client
):
    t = closeout_received
    path = url("study-closeout", t.study)
    outsider = staff("another", "supervisor")
    for actor, expected in [
        (t.analyst, 403),
        (t.portal, 403),
        (outsider, 404),
        (staff("other", "data_manager"), 403),
    ]:
        client.force_login(actor)
        for response in [client.get(path), client.post(path, {"intent": "lock"})]:
            assert response.status_code == expected
    assert not AccessRecord.objects.filter(object_type="studies.study").exists()
    client.force_login(t.manager)
    assert path in client.get(url("study-detail", t.study)).content.decode()
    review = client.get(path)
    assert "no-store" in review["Cache-Control"]
    assert review.context["sheet"].counts["unaccepted"] == 1
    assert set(
        AccessRecord.objects.filter(
            request_ref=review["X-Request-ID"],
            object_type="studies.study",
            object_id=str(t.study.pk),
        ).values_list("kind", flat=True)
    ) == {AccessKind.RECORD, AccessKind.HISTORY}
    assert b"Data managers arrange" in review.content
    for value in (
        url("transfer-study", t.study),
        t.line.barcode,
        t.visit.participant.code,
        "MX1",
        "64.0900",
        'name="token"',
        "Checked at site",
        "Final absence",
    ):
        assert value not in review.content.decode()
    assert client.post(path, {"intent": "reopen"}).status_code == 403
    other = make_visit(t.manager, t.analyst, t.supervisor, code="ELSEWHERE")
    visit = make_visit(study=t.study, site=t.site)
    for item in (visit, other):
        receiving.dispatch(actor=t.supervisor, **manifest(item, prefix=f"LINE-{item.pk}"))
        first, second = item.specimens.order_by("pk")
        receiving.receive(actor=t.supervisor, **arrival(first))
        receiving.mark_missing(
            actor=t.supervisor, specimen_id=second.pk, reason="Missing", expected_revision=1
        )
    make_visit(study=t.study, site=t.site)
    manager = client.get(path)
    assert b"Analysts enter" in manager.content and b'href="/results/?' not in manager.content
    client.force_login(t.supervisor)
    prepare(t)
    target = client.get(path)
    assert b"64.0900" not in target.content and b"ELSEWHERE" not in target.content
    work = {row.title: row for row in target.context["checks"] if row.count}
    for key in ("Visits to reconcile", "Open discrepancies", "Awaiting entry"):
        row = work[key]
        assert f"study={t.study.pk}" in row.url and row.count == 1
        destination = client.get(row.url)
        assert destination.context["page_obj"].paginator.count == row.count
        assert b"ELSEWHERE" not in destination.content
    prepared = client.get(work["Prepared files"].url)
    assert list(prepared.context["batches"]) == [t.batch]
    transfers.record_step(**t.target, action=State.SENT, reference="EX-SENT")
    transfers.compare_acknowledgement(**t.target, content=t.reply.replace(b"accepted", b"rejected"))
    work = {row.title: row for row in client.get(path).context["checks"] if row.count}
    for key in ("Files awaiting response", "Acknowledgements to review"):
        assert list(client.get(work[key].url).context["batches"]) == [t.batch]


@pytest.mark.requirement("CLS-006")
def test_stale_forms_keep_text_outside_a_new_decision_and_check_current_authority(
    study, manager, staff, client
):
    path = url("study-closeout", study)
    client.force_login(manager)
    page = client.get(path)
    assert b"data-vr-keep" not in page.content
    data = {"intent": "lock", "token": page.context["form"]["token"].value(), "reason": " "}
    assert client.post(path, data).context["form"].has_error("reason")
    data["reason"] = "Check  <private-text>\nsecond line"
    supervisor = staff("supervisor", "supervisor")
    services.add_member(actor=manager, study_id=study.pk, user_id=supervisor.pk)
    stale = client.post(path, data)
    assert stale.context["sheet"].counts == page.context["sheet"].counts
    assert b"Decision not saved" in stale.content
    assert b'vr-verbatim">Check  &lt;private-text&gt;\nsecond line</dd>' in stale.content
    assert b"<private-text>" not in stale.content
    assert b'name="token"' not in stale.content and "no-store" in stale["Cache-Control"]
    assert not study.closeouts.exists()
    data["token"] = client.get(path).context["form"]["token"].value()
    assert client.post(path, data).url == path
    assert client.get(path).context["form"] is None
    assert b'name="token"' not in client.post(path, data).content
    client.force_login(supervisor)
    locked = client.get(path)
    token = locked.context["form"]["token"].value()
    reopen = {"intent": "reopen", "token": token, "reason": "Review discrepancy"}
    assert client.post(path, reopen).context["form"].has_error("approval_reference")
    reopen["approval_reference"] = "<approval>"
    scope = {"actor": supervisor, "study_id": study.pk, "user_id": manager.pk}
    services.change_member(**scope, expected_revision=1, reason="Staff change")
    stale = client.post(path, reopen)
    assert stale.context["sheet"].counts == locked.context["sheet"].counts
    assert stale.context["sheet"].locked
    assert not AuditEvent.objects.filter(action="study.reopened").exists()
    assert b"&lt;approval&gt;" in stale.content and b"Review discrepancy" in stale.content
    assert b'name="token"' not in stale.content
    assert "<approval>" not in str(dict(client.session))
    assert study.closeouts.count() == 1
    client.force_login(manager)
    assert client.post(path, data).status_code == 404


def test_locked_history_downloads_and_portal_access_remain_scoped(closeout_received, client):
    t = closeout_received
    deliver(t)
    original = csv_bytes(t.batch.specification, t.batch.rows.all())
    comparison, _ = transfers.compare_acknowledgement(**t.target, content=t.reply)
    lock(t.manager, t.study, reason="Private lock reason")
    client.force_login(t.supervisor)
    for route, record, absent in (
        ("study-detail", t.study, "study-site-add"),
        ("participant-list", t.study, "participant-create"),
        ("protocol-detail", t.visit.plan.protocol, "protocol-amend"),
        ("participant-detail", t.visit.participant, "visit-create"),
        ("visit-detail", t.visit, "visit-status"),
        ("reconcile-visit", t.visit, "specimen-unexpected"),
        ("specimen-detail", t.line, "specimen-aliquot"),
        ("result-detail", t.line, "result-entry"),
        ("transfer-study", t.study, "transfer-specification"),
        ("transfer-detail", t.batch, "transfer-compare"),
    ):
        response = client.get(url(route, record))
        assert response.status_code == 200 and b"Study locked" in response.content, route
        assert f'href="{url(absent, record)}"'.encode() not in response.content
    assert (
        b"Study locked" in client.get(url("transfer-acknowledgement", t.batch, comparison)).content
    )
    download = client.get(url("transfer-download", t.batch))
    assert download.content == original and "no-store" in download["Cache-Control"]
    assert AccessRecord.objects.filter(
        request_ref=download["X-Request-ID"], kind=AccessKind.FILE, object_id=str(t.batch.pk)
    ).exists()
    for route, record in (
        ("study-member-add", t.study),
        ("participant-create", t.study),
        ("protocol-amend", t.visit.plan.protocol),
        ("specimen-custody", t.line),
        ("result-entry", t.line),
        ("transfer-compare", t.batch),
        ("transfer-specification", t.study),
    ):
        assert client.get(url(route, record)).status_code == 302, route
        assert client.post(url(route, record), {}).status_code == 302, route
    client.force_login(t.analyst)
    assert b"Private lock reason" not in client.get(url("study-detail", t.study)).content
    assert b"64.0900" in client.get(url("result-detail", t.line)).content
    assert url("result-import") not in client.get(url("result-list")).content.decode()
    assert client.get(reverse("lookup", args=["result-entry-studies"])).json()["results"] == []
    upload = client.post(
        url("result-import"),
        {"study": t.study.pk, "file": SimpleUploadedFile("example.csv", t.file)},
    )
    assert upload.context["form"].has_error("study")
    client.force_login(t.portal)
    for route in ("portal-visit", "portal-manifest"):
        page = client.get(url(route, t.visit))
        assert page.status_code == 200 and b"Study locked" in page.content
        for detail in (b"Private lock reason", b"64.0900", b"Final absence", b"Approval reference"):
            assert detail not in page.content
    response = client.post(url("portal-answer", t.issue), {"answer": "Later <reply>"})
    assert b"Later &lt;reply&gt;" in response.content and b"Changes not saved" in response.content
    assert b"64.0900" not in response.content and b"Final absence" not in response.content
    assert client.post(url("portal-dispatch", t.visit), {}).status_code == 302
    services.change_site(**t.scope, site_id=t.site.pk, expected_revision=1, reason="Site closed")
    assert client.get(url("portal-manifest", t.visit)).status_code == 404
    refused = client.post(url("portal-answer", t.issue), {"answer": "UNSAVED-PORTAL"})
    assert refused.status_code == 404 and b"UNSAVED-PORTAL" not in refused.content


@pytest.mark.parametrize("enhanced", [False, True])
def test_locked_amendments_show_only_unsaved_text_to_an_authorized_user(
    closeout_received, client, enhanced, monkeypatch
):
    t = closeout_received
    deliver(t)
    client.force_login(t.analyst)
    headers = {"X-VR-Form": "1"} if enhanced else {}
    path = url("result-entry", t.line)
    assert client.get(path, headers=headers).status_code == 200
    data = {"expected_revision": 1, "qc": "pass", "value": "76.03100", "reason": "<correction>"}
    if enhanced:
        # Lock after the initial read, while the writer is waiting to save.
        original = result_views.submit_result

        def concurrent_lock(**kwargs):
            lock(t.manager, t.study)
            return original(**kwargs)

        monkeypatch.setattr(result_views, "submit_result", concurrent_lock)
    else:
        lock(t.manager, t.study)
    response = client.post(path, data, headers=headers)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert (b"<!doctype html>" not in response.content) == enhanced
    assert b"data-vr-form-page" in response.content
    assert b"Changes not saved" in response.content and b"76.03100" in response.content
    assert b"&lt;correction&gt;" in response.content and b"<correction>" not in response.content
    assert b"64.0900" not in response.content and b">Save revision</button>" not in response.content
    assert (
        b"data-vr-kept" not in response.content
        and b'name="expected_revision"' not in response.content
    )
    assert (
        b"Cancel" in response.content and url("result-detail", t.line) in response.content.decode()
    )
    assert "76.03100" not in str(dict(client.session))
    assert t.line.results.get() == t.release
    assert AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"], kind=AccessKind.RECORD, object_id=str(t.release.pk)
    ).exists()
    services.change_member(**t.scope, user_id=t.analyst.pk, expected_revision=1, reason="Ended")
    refused = client.post(path, data, headers=headers)
    assert refused.status_code == 404 and b"76.03100" not in refused.content


def test_unsaved_qualitative_result_preserves_internal_spaces_and_escaping(
    closeout_received, client
):
    t = closeout_received
    amend_result_formats(t.supervisor, t.study)
    visit = make_visit(study=t.study, site=t.site)
    receiving.dispatch(actor=t.portal, **manifest(visit, prefix="LATER"))
    for item in visit.specimens.select_related("requirement"):
        line = receiving.receive(actor=t.supervisor, **arrival(item))
        if item.requirement.result_format == "qualitative":
            qualitative = line
            value = "Earlier observation"
        else:
            value = "007"
        release_result(line, t.analyst, t.supervisor, value=value)
    deliver(t)
    lock(t.manager, t.study)
    client.force_login(t.analyst)
    stale = client.post(url("result-entry", qualitative), {"value": "Unsent  <observation>"})
    assert b'vr-verbatim">Unsent  &lt;observation&gt;</dd>' in stale.content
    assert b"Earlier observation" not in stale.content


def test_locked_forms_exclude_hidden_confirmation_and_uploaded_data(closeout_received, client):
    t = closeout_received
    deliver(t)
    comparison, _ = transfers.compare_acknowledgement(**t.target, content=t.reply)
    lock(t.manager, t.study)
    client.force_login(t.supervisor)
    for path, name in [
        (url("study-site-add", t.study), "code"),
        (url("participant-create", t.study), "code"),
        (url("protocol-amend", t.visit.plan.protocol), "label"),
        (url("specimen-custody", t.line), "location"),
        (url("specimen-aliquot", t.line), "barcode"),
        (url("transfer-specification", t.study), "reason"),
        (url("transfer-response", t.batch), "reference"),
        (url("transfer-review", t.batch, comparison), "reason"),
    ]:
        data = {
            name: "Unsent <text>",
            "confirm_password": "UNSAVED-PASSWORD",
            "confirm_code": "UNSAVED-CODE",
            "expected_revision": "UNSAVED-REVISION",
            "site": "UNSAVED-KEY",
            "study_site": "UNSAVED-KEY",
            "file": SimpleUploadedFile("UNSAVED-FILE.csv", b"UNSAVED-BYTES"),
        }
        response = client.post(path, data, headers={"X-VR-Form": "1"})
        assert response.status_code == 200 and b"Unsent &lt;text&gt;" in response.content, path
        assert b"UNSAVED-" not in response.content and b"<form " not in response.content, path
    assert not t.line.aliquots.exists()


def test_locked_draft_and_setup_leave_queues_but_stay_in_history(study, client, staff, manager):
    admin = staff("laboratory", "admin")
    lock(manager, study)
    client.force_login(admin)
    for route, filters in (
        ("study-list", {"draft": "yes"}),
        ("study-list", {"status": "open"}),
        ("transfer-list", {"queue": "setup"}),
    ):
        assert not list(client.get(url(route), filters).context["page_obj"])
    assert list(client.get(url("study-list"), {"status": "locked"}).context["page_obj"]) == [study]
    assert list(client.get(url("transfer-list")).context["page_obj"]) == [study]
    assert b"Study locked" in client.get(url("protocol-detail", study.protocols.get())).content
    queues = {q["label"]: q["count"] for q in client.get(url("dashboard")).context["queues"]}
    assert queues["Transfer setup"] == queues["Protocol drafts"] == 0
    assert sheet(admin, study).locked


def test_entry_lookup_is_open_studies_only_and_respects_assignments(closeout_team, client):
    t = closeout_team
    lookup = reverse("lookup", args=["result-entry-studies"])
    for actor in (t.portal, t.manager):
        client.force_login(actor)
        assert client.get(lookup).status_code == 403
    other = make_visit(t.supervisor, code="UNASSIGNED").participant.study
    client.force_login(t.analyst)
    assert [row["text"] for row in client.get(lookup).json()["results"]] == [t.study.code]
    StudyMember.objects.create(study=other, user=t.analyst, is_active=False)
    assert not client.get(lookup, {"q": "UNASSIGNED"}).json()["results"]
