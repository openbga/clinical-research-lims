"""An acknowledgement describes individual releases in one delivered file."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.views.debug import ExceptionReporter

from accounts.models import User
from core.models import AccessKind, AccessRecord, AuditEvent
from results.tests.factories import release_result
from studies.models import StudyMember
from studies.tests.factories import make_visit
from transfers import services
from transfers.acknowledgements import MAX_BYTES, MAX_ROWS
from transfers.layout import csv_bytes
from transfers.models import (
    Acknowledgement,
    AcknowledgementFinding,
    AcknowledgementReview,
    FindingKind,
    State,
)
from transfers.selectors import (
    QUEUES,
    delivery_history,
    open_acknowledgements,
    preview,
    study_queue,
    unresolved_acknowledgements,
)
from transfers.services import (
    compare_acknowledgement,
    prepare,
    record_prior_delivery,
    record_step,
    review_acknowledgement,
)

from .conftest import staff

pytestmark = pytest.mark.django_db

HEADER = b"transfer,release,status\r\n"
UNKNOWN = "9037811251000267"


def csv_file(batch, *rows):
    return HEADER + "".join(f"{batch},{release},{status}\r\n" for release, status in rows).encode()


def action(name, *objects):
    return reverse(f"transfer-{name}", args=[obj.pk for obj in objects])


def assign(t, role="supervisor"):
    actor = staff(role)
    StudyMember.objects.create(study=t.study, user=actor)
    return actor


@pytest.fixture
def delivered(ready):
    t = ready
    second = release_result(t.second, t.analyst, t.reviewer)
    t.batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
    t.target = dict(**t.scope, transfer_id=t.batch.pk)
    record_step(**t.target, action=State.SENT, reference="EX-SENT")
    t.ids = t.released.pk, second.pk
    t.exact = csv_file(t.batch, (second.pk, "accepted"), (t.released.pk, "accepted"))
    t.mixed = csv_file(t.batch, (t.released.pk, "accepted"), (second.pk, "rejected"))
    return t


@pytest.mark.requirement("TRF-004")
def test_exact_and_mixed_replies_do_not_decide_or_reissue_a_delivery(delivered):
    t = delivered
    archive = csv_bytes(t.spec, t.batch.rows.all())
    content = b"\xef\xbb\xbf" + t.exact
    exact, created = compare_acknowledgement(**t.target, content=content)
    assert created and exact.actor == t.manager and exact.checksum == sha256(content).hexdigest()
    assert exact.complete and exact.lines == exact.accepted == 2
    assert not exact.outstanding and not exact.findings.exists()
    assert not open_acknowledgements().exists()
    with pytest.raises(ValidationError):
        review_acknowledgement(**t.target, acknowledgement_id=exact.pk, reason="Unnecessary")

    mixed, _ = compare_acknowledgement(**t.target, content=t.mixed)
    assert mixed.complete and mixed.outstanding and mixed.accepted == mixed.rejected == 1
    finding = mixed.findings.get()
    assert finding.kind == FindingKind.REJECTED and finding.rejected_lines == [3]
    assert finding.row.result_id == t.ids[1]
    assert preview(t.manager, t.study) is None
    assert t.batch.events.get().action == State.SENT
    assert delivery_history(t.manager, t.study).get().acknowledgements_to_review
    # Neither a final batch decision nor a corrected acknowledgement clears prior work.
    record_step(**t.target, action=State.REJECTED, reference="EX-REPLY", reason="Check mapping")
    assert compare_acknowledgement(**t.target, content=t.exact)[1]
    assert unresolved_acknowledgements(t.manager, t.study).get() == mixed
    assert csv_bytes(t.spec, t.batch.rows.all()) == archive
    replacement = prepare(**t.scope, token=preview(t.manager, t.study).token)
    assert all(row.cells["change"] == "REISSUE" for row in replacement.rows.all())
    target = dict(**t.scope, transfer_id=replacement.pk)
    record_step(**target, action=State.SENT, reference="EX-NEW")
    with pytest.raises(ValidationError, match="Line 2"):
        compare_acknowledgement(**target, content=t.mixed)
    assert compare_acknowledgement(**t.target, content=t.mixed) == (mixed, False)
    assert open_acknowledgements().get() == mixed


@pytest.mark.requirement("ACK-004")
def test_missing_unknown_and_repeated_ids_are_counted_once(delivered):
    t = delivered
    first, second = t.ids
    content = csv_file(
        t.batch,
        (first, "accepted"),
        (UNKNOWN, "accepted"),
        (first, "rejected"),
        (first, "accepted"),
        (UNKNOWN, "rejected"),
    )
    comparison, _ = compare_acknowledgement(**t.target, content=content)
    assert comparison.lines == 5 and not comparison.complete and comparison.outstanding
    assert comparison.accepted == comparison.rejected == 0
    assert comparison.duplicates == comparison.unknown == comparison.missing == 1
    duplicate, unknown, absent = comparison.findings.all()
    assert duplicate.row.result_id == first and duplicate.kind == FindingKind.DUPLICATE
    assert duplicate.label == "Conflicting duplicate"
    assert duplicate.accepted_lines == [2, 5] and duplicate.rejected_lines == [4]
    assert unknown.row_id is None and unknown.kind == FindingKind.UNKNOWN
    assert unknown.accepted_lines == [3] and unknown.rejected_lines == [6]
    assert absent.kind == FindingKind.MISSING and absent.row.result_id == second
    assert absent.rejected_lines == absent.accepted_lines == []
    assert UNKNOWN not in str(list(comparison.findings.values()))
    assert UNKNOWN not in str(Acknowledgement.objects.values().get())
    event = AuditEvent.objects.get(action="transfer.compared")
    assert event.actor == t.manager and event.object_id == str(t.batch.pk)
    assert event.after["sha256"] == comparison.checksum
    assert UNKNOWN not in str(event.after) and t.first.barcode not in str(event.after)
    same = csv_file(t.batch, (first, "rejected"), (first, "rejected"), (second, "accepted"))
    also, _ = compare_acknowledgement(**t.target, content=same)
    assert also.duplicates == 1 and also.rejected == 0
    assert also.findings.get().label == "Duplicate"
    assert also.findings.get().rejected_lines == [2, 3]


@pytest.mark.requirement("ACK-003", "ACK-006")
def test_release_from_another_delivery_leaves_the_selected_delivery_unreconciled(prepared):
    t = prepared
    target = dict(**t.scope, transfer_id=t.batch.pk)
    record_step(**target, action=State.SENT, reference="EX-FIRST")
    second = release_result(t.second, t.analyst, t.reviewer)
    other = prepare(**t.scope, token=preview(t.manager, t.study).token)
    record_step(**t.scope, transfer_id=other.pk, action=State.SENT, reference="EX-SECOND")
    assert other.rows.get().result_id == second.pk

    content = csv_file(t.batch, (second.pk, "accepted"))
    mismatch, _ = compare_acknowledgement(**target, content=content)
    assert mismatch.accepted == 0 and mismatch.unknown == mismatch.missing == 1
    unknown = mismatch.findings.get(kind=FindingKind.UNKNOWN)
    assert unknown.row_id is None and unknown.accepted_lines == [2]
    assert mismatch.findings.get(kind=FindingKind.MISSING).row == t.batch.rows.get()

    corrected = csv_file(t.batch, (t.released.pk, "accepted"))
    match, _ = compare_acknowledgement(**target, content=corrected)
    assert match.complete and match.accepted == 1
    assert open_acknowledgements().get() == mismatch
    assert not other.acknowledgements.exists()


@pytest.mark.requirement("ACK-003")
def test_late_handoff_and_historical_releases_match_only_the_frozen_ids(prepared, monkeypatch):
    t = prepared
    supervisor = assign(t)
    target = dict(actor=supervisor, study_id=t.study.pk, transfer_id=t.batch.pk)
    archive = csv_bytes(t.spec, t.batch.rows.all())
    actual = t.batch.prepared_at + timedelta(seconds=5)
    monkeypatch.setattr(timezone, "now", lambda: actual + timedelta(minutes=2))
    new = release_result(t.first, t.analyst, t.reviewer, value="4.006", reason="Example revision")
    record_prior_delivery(
        **target, confirmed=True, occurred_at=actual, reason="Delayed entry", reference="EX-LATE"
    )
    record_step(**target, action=State.ACCEPTED, reference="EX-ACCEPTED")
    content = csv_file(t.batch, (t.released.pk, "accepted"))
    assert compare_acknowledgement(**target, content=content)[0].complete
    content = csv_file(t.batch, (new.pk, "accepted"))
    mismatch, _ = compare_acknowledgement(**target, content=content)
    assert mismatch.missing == mismatch.unknown == 1 and mismatch.accepted == 0
    assert csv_bytes(t.spec, t.batch.rows.all()) == archive
    assert t.batch.events.last().action == State.ACCEPTED
    assert preview(supervisor, t.study).rows[0].result == new


@pytest.mark.requirement("ACK-001")
def test_unissued_and_void_files_refused_in_service_and_view(prepared, client):
    t = prepared
    target = dict(**t.scope, transfer_id=t.batch.pk)
    content = csv_file(t.batch, (t.released.pk, "accepted"))
    client.force_login(t.manager)
    route = action("compare", t.batch)
    for void in [False, True]:
        if void:
            record_step(**target, action=State.VOID, reason="Unsent")
        with pytest.raises(ValidationError, match="delivered"):
            compare_acknowledgement(**target, content=content)
        assert route.encode() not in client.get(action("detail", t.batch)).content
        assert client.get(route).url == action("detail", t.batch)
        assert client.post(
            route, {"file": SimpleUploadedFile("example.csv", content)}
        ).url == action("detail", t.batch)
    assert not Acknowledgement.objects.exists()


@pytest.mark.requirement("ACK-005")
def test_malformed_files_are_rejected_in_full_without_echoing_values(delivered):
    t = delivered
    row = f"{t.batch},{t.ids[0]},accepted\n".encode()
    bad = [
        b"",
        HEADER,
        b"transfer,status,release\n" + row,
        b"transfer,release,status,extra\n" + row,
        b"\xff",
        t.exact + b"\n",
        t.exact + b'"unterminated',
        t.exact + b"a" * MAX_BYTES,
        HEADER + row * (MAX_ROWS + 1),
        t.exact + row.replace(b"accepted", b"accepted,more"),
        t.exact + row.replace(str(t.batch).encode(), b"TR-900000007"),
        t.exact + row.replace(b"accepted", b'"acce\npted"'),
        t.exact + row.replace(b"accepted", b"accepted\x00"),
        t.exact + row.replace(b"accepted", b"Accepted"),
        t.exact + row.replace(b"accepted", b" pending"),
    ]
    for release in ("", "0", "01", " 1", "+2", "1E3", "９", UNKNOWN * 2, "EXAMPLE-MARKER"):
        bad.append(t.exact + f"{t.batch},{release},accepted\n".encode())
    for content in bad:
        with pytest.raises(ValidationError) as exc:
            compare_acknowledgement(**t.target, content=content)
        assert all(
            marker not in str(exc.value) for marker in (UNKNOWN, "EXAMPLE-MARKER", "900000007")
        )
    assert not Acknowledgement.objects.exists()
    assert not AuditEvent.objects.filter(action="transfer.compared").exists()
    valid = HEADER + row.replace(b"accepted", b'"accepted"') * MAX_ROWS
    comparison, _ = compare_acknowledgement(**t.target, content=valid)
    assert comparison.lines == MAX_ROWS and comparison.duplicates == 1


@pytest.mark.requirement("ACK-006")
def test_upload_review_and_queue_keep_each_comparison_separate(client, delivered, caplog):
    t = delivered
    client.force_login(t.manager)
    compare = action("compare", t.batch)
    listing = reverse("transfer-list", query={"queue": "acknowledgements"})
    study = action("study", t.study)
    detail = action("detail", t.batch)
    archive = client.get(action("download", t.batch)).content
    assert not list(client.get(listing).context["page_obj"])
    assert b"multipart/form-data" in client.get(compare).content
    filename = "SYNTHETIC-NAME.csv"
    for file in (
        SimpleUploadedFile("EXAMPLE.txt", t.mixed),
        [SimpleUploadedFile(filename, t.mixed), SimpleUploadedFile("second.csv", t.mixed)],
        SimpleUploadedFile(filename, t.mixed + f"{t.batch},{UNKNOWN},SECRET-STATUS".encode()),
    ):
        response = client.post(compare, {"file": file})
        assert response.context["form"].errors["file"]
        assert b"SECRET-STATUS" not in response.content and UNKNOWN.encode() not in response.content
        assert filename.encode() not in response.content
    assert not Acknowledgement.objects.exists()

    content = csv_file(t.batch, (t.ids[0], "accepted"), (UNKNOWN, "rejected"))
    result = client.post(compare, {"file": SimpleUploadedFile(filename, content)})
    comparison = Acknowledgement.objects.get()
    location = action("acknowledgement", t.batch, comparison)
    review = action("review", t.batch, comparison)
    assert result.url == location
    assert client.post(compare, {"file": SimpleUploadedFile("retry.csv", content)}).url == location
    assert AuditEvent.objects.filter(action="transfer.compared").count() == 1
    response = client.get(location)
    assert b"Unknown release" in response.content and b"Missing" in response.content
    assert b"already compared" in response.content and "no-store" in response["Cache-Control"]
    assert (
        str(comparison).encode() in response.content
        and t.first.barcode.encode() not in response.content
    )
    assert (
        f"{detail}#transfer-row-{t.batch.rows.get(result_id=t.ids[1]).pk}".encode()
        in response.content
    )
    for marker in [UNKNOWN, filename, "SECRET-STATUS"]:
        assert marker.encode() not in response.content and marker not in caplog.text
        assert marker not in str(
            list(AuditEvent.objects.filter(action="transfer.compared").values())
        )
    logged = AccessRecord.objects.filter(
        object_type="transfers.acknowledgement", object_id=str(comparison.pk)
    )
    assert set(logged.values_list("kind", flat=True)) == {AccessKind.RECORD, AccessKind.HISTORY}
    assert list(client.get(listing).context["page_obj"]) == [t.study]
    assert list(client.get(study, {"review": "yes"}).context["batches"]) == [t.batch]
    assert list(client.get(detail, {"review": "yes"}).context["comparisons"]) == [comparison]
    assert client.post(review, {"reason": " "}).context["form"].errors["reason"]
    other, _ = compare_acknowledgement(**t.target, content=t.mixed)
    supervisor = assign(t)
    client.force_login(supervisor)
    reason = "Reconciled against sponsor correspondence"
    assert client.post(review, {"reason": reason}).url == location
    assert client.post(review, {"reason": "Second submission"}).url == location
    assert client.get(review).url == location
    saved = AcknowledgementReview.objects.get()
    assert saved.actor == supervisor and saved.reason == reason
    page = client.get(location).content
    assert reason.encode() in page and review.encode() not in page
    event = AuditEvent.objects.get(action="transfer.acknowledgement_reviewed")
    assert event.actor == supervisor and event.after == {
        "acknowledgement": comparison.pk,
        "review": saved.pk,
    }
    assert event.reason == "" and not event.before
    assert open_acknowledgements().get() == other
    assert compare_acknowledgement(**t.target, content=content) == (comparison, False)
    review_acknowledgement(**t.target, acknowledgement_id=other.pk, reason="Sponsor clarified")
    assert not open_acknowledgements().exists() and not list(
        client.get(listing).context["page_obj"]
    )
    assert b"No acknowledgements to review" in client.get(study, {"review": "yes"}).content
    assert t.batch.events.get().action == State.SENT
    assert client.get(action("download", t.batch)).content == archive


@pytest.mark.requirement("ACK-002")
def test_access_checks_both_assigned_study_and_requested_transfer(client, delivered):
    t = delivered
    comparison, _ = compare_acknowledgement(**t.target, content=t.mixed)
    unassigned = staff("data_manager", "outside")
    other = make_visit(unassigned, code="EX-OTHER").participant.study
    portal = User.objects.create_user(
        "portal", "portal@example.invalid", client=t.visit.participant.site.client
    )
    for actor, status in ((t.analyst, 403), (t.reviewer, 403), (portal, 403), (unassigned, 404)):
        client.force_login(actor)
        for route in (
            action("compare", t.batch),
            action("review", t.batch, comparison),
            action("acknowledgement", t.batch, comparison),
        ):
            assert client.get(route).status_code == status
        assert (
            client.post(
                action("compare", t.batch), {"file": SimpleUploadedFile("example.csv", t.exact)}
            ).status_code
            == status
        )
        assert (
            client.post(action("review", t.batch, comparison), {"reason": "Check"}).status_code
            == status
        )
        target = {**t.target, "actor": actor}
        with pytest.raises(PermissionDenied):
            compare_acknowledgement(**target, content=t.mixed)
        with pytest.raises(PermissionDenied):
            review_acknowledgement(**target, acknowledgement_id=comparison.pk, reason="Check")
    assert not AccessRecord.objects.filter(object_type="transfers.acknowledgement").exists()
    assert not unresolved_acknowledgements(unassigned, t.study).exists()
    assert not study_queue(unassigned).filter(**QUEUES["acknowledgements"]).exists()
    assert not open_acknowledgements().filter(transfer__specification__study=other).exists()
    for target in (
        {**t.target, "actor": unassigned, "study_id": other.pk},
        {**t.target, "transfer_id": t.batch.pk + 1},
    ):
        with pytest.raises(PermissionDenied):
            compare_acknowledgement(**target, content=t.mixed)
    client.force_login(t.manager)
    record_step(**t.target, action=State.REJECTED, reference="EX-RESPONSE", reason="Revise")
    new = prepare(**t.scope, token=preview(t.manager, t.study).token)
    record_step(**t.scope, transfer_id=new.pk, action=State.SENT, reference="EX-NEW")
    assert client.get(action("acknowledgement", new, comparison)).status_code == 404
    assert client.post(action("review", new, comparison), {"reason": "Check"}).status_code == 404
    with pytest.raises(PermissionDenied):
        review_acknowledgement(
            **t.scope, transfer_id=new.pk, acknowledgement_id=comparison.pk, reason="Check"
        )
    t.study.members.filter(user=t.manager).update(is_active=False)
    with pytest.raises(PermissionDenied):
        review_acknowledgement(**t.target, acknowledgement_id=comparison.pk, reason="Check")
    with pytest.raises(PermissionDenied):
        compare_acknowledgement(**t.target, content=t.exact)
    assert not AcknowledgementReview.objects.exists() and Acknowledgement.objects.count() == 1


@pytest.mark.requirement("ACK-006")
def test_review_requires_a_reason_and_history_is_append_only(delivered):
    t = delivered
    comparison, _ = compare_acknowledgement(**t.target, content=t.mixed)
    target = dict(**t.target, acknowledgement_id=comparison.pk)
    for reason in ("\t", "x" * 501, None):
        with pytest.raises(ValidationError):
            review_acknowledgement(**target, reason=reason)
    review_acknowledgement(**target, reason="Example clarification")
    with pytest.raises(ValidationError, match="no outstanding"):
        review_acknowledgement(**target, reason="Repeated review")
    for model in [Acknowledgement, AcknowledgementFinding, AcknowledgementReview]:
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            model.objects.update(id=F("id"))
        with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
            model.objects.all()._raw_delete(using="default")
    with pytest.raises(IntegrityError), transaction.atomic():
        comparison.pk = None
        comparison.save(force_insert=True)


@pytest.mark.requirement("ACK-008")
def test_audit_failure_rolls_back_comparison_findings_and_review(delivered, monkeypatch):
    t = delivered
    first, _ = compare_acknowledgement(**t.target, content=t.mixed)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError):
        compare_acknowledgement(**t.target, content=csv_file(t.batch, (UNKNOWN, "accepted")))
    with pytest.raises(RuntimeError):
        review_acknowledgement(**t.target, acknowledgement_id=first.pk, reason="Reconciled")
    assert Acknowledgement.objects.get() == first and AcknowledgementFinding.objects.count() == 1
    assert open_acknowledgements().get() == first and not AcknowledgementReview.objects.exists()


def test_production_error_report_omits_upload_name_and_contents(
    delivered, client, settings, monkeypatch
):
    t = delivered
    client.force_login(t.manager)
    client.raise_request_exception = False
    settings.DEBUG = False

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", fail)
    content = csv_file(t.batch, (UNKNOWN, "accepted"))
    name = "example-private-upload.csv"
    response = client.post(action("compare", t.batch), {"file": SimpleUploadedFile(name, content)})
    assert response.status_code == 500
    report = ExceptionReporter(response.wsgi_request, *response.exc_info).get_traceback_text()
    assert name not in report and UNKNOWN not in report
    assert not Acknowledgement.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("ACK-007")
def test_concurrent_retry_and_review_each_commit_once(delivered):
    t = delivered
    actors = [t.manager, assign(t)]
    start = Barrier(2, timeout=10)

    def save(actor):
        target = {**t.target, "actor": actor}
        try:
            start.wait()
            comparison, created = compare_acknowledgement(**target, content=t.mixed)
            start.wait()
            try:
                review_acknowledgement(
                    **target, acknowledgement_id=comparison.pk, reason="Confirmed"
                )
            except ValidationError:
                return comparison.pk, created, False
            return comparison.pk, created, True
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, actors))
    assert {pk for pk, _, _ in outcomes} == {Acknowledgement.objects.get().pk}
    assert sum(created for _, created, _ in outcomes) == 1
    assert sum(reviewed for _, _, reviewed in outcomes) == 1
    assert AcknowledgementReview.objects.count() == AcknowledgementFinding.objects.count() == 1
    assert AuditEvent.objects.filter(action="transfer.compared").count() == 1
    assert AuditEvent.objects.filter(action="transfer.acknowledgement_reviewed").count() == 1
