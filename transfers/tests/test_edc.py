"""EDC1 exchanges the original sponsor CSV and compares one numbered receipt at a time."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.urls import reverse
from django.views.debug import ExceptionReporter

from accounts.models import User
from core.models import AccessKind, AccessRecord, AuditEvent
from results.tests.factories import release_result
from specimens.models import Shipment
from studies.locking import StudyLocked
from studies.models import StudyActivity, StudyMember
from studies.tests.closeout_helpers import lock, sheet
from studies.tests.factories import make_visit
from transfers import layout, services
from transfers.acknowledgements import MAX_BYTES, MAX_ROWS
from transfers.models import Acknowledgement, AcknowledgementFinding, FindingKind, State
from transfers.selectors import open_acknowledgements, preview
from transfers.services import compare_acknowledgement, prepare, record_step, review_acknowledgement

from .conftest import configure, staff

pytestmark = pytest.mark.django_db

HEADER = b"profile,transfer,receipt,package_sha256,release,status\r\n"
UNKNOWN = "9827645123456701234"


def url(action, *records):
    return reverse(f"transfer-{action}", args=[record.pk for record in records])


def package(batch):
    rows = list(batch.rows.all())
    csv = layout.csv_bytes(batch.specification, rows)
    assert sha256(csv).hexdigest() == batch.checksum
    prefix = f"EDC1,{batch},{batch.specification.version},{len(rows)},{batch.checksum}\r\n"
    return prefix.encode("ascii") + csv


def receipt(batch, number=1, *, rows=None):
    digest = sha256(package(batch)).hexdigest()
    if rows is None:
        rows = [(row.cells["release"], "accepted") for row in batch.rows.all()]
    return HEADER + b"".join(
        f"EDC1,{batch},{number},{digest},{release},{status}\r\n".encode()
        for release, status in rows
    )


def upload(content):
    return {"file": SimpleUploadedFile("example-private.csv", content)}


def revision(t):
    return StudyActivity.objects.get(study=t.study).revision


@pytest.fixture
def delivered(ready):
    t = ready
    t.supervisor = staff("supervisor")
    StudyMember.objects.create(study=t.study, user=t.supervisor)
    Shipment.objects.create(
        visit=t.visit,
        reference="EX-SHIP",
        dispatched_at=t.first.received_at - timedelta(hours=1),
        declared_by=t.supervisor,
    )
    second = release_result(t.second, t.analyst, t.reviewer)
    t.ids = t.released.pk, second.pk
    t.batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
    t.target = dict(**t.scope, transfer_id=t.batch.pk)
    record_step(**t.target, action=State.SENT, reference="EX-HANDOFF")
    t.reply = receipt(t.batch)
    t.mixed = receipt(t.batch, rows=[(t.ids[0], "accepted"), (t.ids[1], "rejected")])
    return t


@pytest.mark.requirement("EXC-002")
def test_download_protects_frozen_bytes_without_recording_handoff(prepared, client):
    t = prepared
    client.force_login(t.manager)
    detail, download, compare = (
        url(action, t.batch) for action in ("detail", "edc-download", "edc-compare")
    )
    start = revision(t)
    data = package(t.batch)
    page = client.get(detail)
    assert b"Download CSV" in page.content and b"Download EDC package" in page.content
    assert sha256(data).hexdigest().encode() in page.content
    assert compare.encode() not in page.content
    assert client.head(download).status_code == 200
    assert client.post(download).status_code == 405
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    response = client.get(download)
    assert response.status_code == 200 and response.content == data
    assert response["Content-Disposition"] == f'attachment; filename="{t.batch}.edc"'
    assert response["Content-Type"] == "application/octet-stream"
    assert int(response["Content-Length"]) == len(data)
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
    read = AccessRecord.objects.get(kind=AccessKind.FILE)
    assert read.object_type == "transfers.transfer" and read.object_id == str(t.batch.pk)
    assert read.account_id == t.manager.pk
    assert revision(t) == start and not t.batch.events.exists()
    target = dict(**t.scope, transfer_id=t.batch.pk)
    content = receipt(t.batch)
    assert client.post(compare, upload(content)).url == detail
    with pytest.raises(ValidationError, match="delivered"):
        compare_acknowledgement(**target, content=content, edc=True)
    release_result(t.first, t.analyst, t.reviewer, value="4.60", reason="Correction")
    assert client.get(download).url == detail
    assert download.encode() not in client.get(detail).content
    record_step(**target, action=State.VOID, reason="Superseded")
    assert client.get(download).status_code == 404
    assert download.encode() not in client.get(detail).content
    assert client.post(compare, upload(content)).url == detail
    with pytest.raises(ValidationError, match="delivered"):
        compare_acknowledgement(**target, content=content, edc=True)
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 1
    assert not Acknowledgement.objects.exists()


def test_package_limits_include_the_envelope(prepared, monkeypatch):
    batch = prepared.batch
    rows = list(batch.rows.all())
    with pytest.raises(PermissionDenied, match="checksum"):
        layout.edc_bytes(batch, [])
    for invalid in ([], rows * 101):
        batch.checksum = sha256(layout.csv_bytes(batch.specification, invalid)).hexdigest()
        with pytest.raises(ValidationError, match="100"):
            layout.edc_bytes(batch, invalid)
    # Test the size boundary with an in-memory payload, without saving invalid study rows.
    size = 1024 * 1024 - len(f"EDC1,{batch},1,100,{batch.checksum}\r\n")
    for length in (size, size + 1):
        payload = b"x" * length
        batch.checksum = sha256(payload).hexdigest()
        monkeypatch.setattr(layout, "csv_bytes", lambda spec, rows, content=payload: content)
        if length == size:
            assert len(layout.edc_bytes(batch, rows * 100)) == 1024 * 1024
        else:
            with pytest.raises(ValidationError, match="1 MiB"):
                layout.edc_bytes(batch, rows * 100)


@pytest.mark.parametrize(
    "sent", [False, pytest.param(True, marks=pytest.mark.requirement("EXC-005"))]
)
def test_checksum_failure_keeps_history_and_void_available(prepared, client, monkeypatch, sent):
    t = prepared
    client.force_login(t.manager)
    target = dict(**t.scope, transfer_id=t.batch.pk)
    if sent:
        record_step(**target, action=State.SENT, reference="EX-HANDOFF")
        content = receipt(t.batch)
        first, _ = compare_acknowledgement(**target, content=content, edc=True)
        corrected = receipt(t.batch, 2)
    monkeypatch.setattr(layout, "csv_bytes", lambda spec, rows: b"Changed")
    page = client.get(url("detail", t.batch))
    assert page.status_code == 200 and b"File unavailable" in page.content
    assert b"File prepared" in page.content and b"checksum does not match" in page.content
    for route in ("download", "edc-download"):
        location = url(route, t.batch)
        assert f'href="{location}"'.encode() not in page.content
        assert client.get(location).status_code == 403
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    if sent:
        assert url("edc-compare", t.batch).encode() not in page.content
        assert client.get(url("acknowledgement", t.batch, first)).status_code == 200
        for data in (content, corrected):
            with pytest.raises(PermissionDenied, match="checksum"):
                compare_acknowledgement(**target, content=data, edc=True)
        assert Acknowledgement.objects.get() == first
    else:
        assert url("void", t.batch).encode() in page.content
        assert url("handoff", t.batch).encode() not in page.content
        assert client.get(url("handoff", t.batch)).url == url("detail", t.batch)
        with pytest.raises(PermissionDenied, match="checksum"):
            record_step(**target, action=State.SENT, reference="EX-UNSENT")
        assert client.post(url("void", t.batch), {"reason": "Unsent"}).status_code == 302
        assert t.batch.events.get().action == State.VOID


def test_profiles_cannot_be_swapped_on_first_upload_or_retry(delivered, client):
    t = delivered
    client.force_login(t.manager)
    plain = f"transfer,release,status\n{t.batch},{t.ids[0]},accepted\n".encode()
    generic, edc = (url(action, t.batch) for action in ("compare", "edc-compare"))
    form = client.get(edc)
    assert b"EDC receipt CSV" in form.content and HEADER.strip() in form.content
    assert b"multipart/form-data" in form.content and b"data-vr-kept" not in form.content
    assert "no-store" in form["Cache-Control"]
    assert b"Download archived EDC package" in client.get(url("detail", t.batch)).content
    for files in (
        SimpleUploadedFile("wrong.edc", t.reply),
        [SimpleUploadedFile(name, t.reply) for name in ("one.csv", "two.csv")],
    ):
        invalid = client.post(edc, {"file": files})
        assert invalid.context["form"].errors["file"] and not invalid.wsgi_request.FILES
    for count in (0, 2):
        for location, data in ((generic, t.reply), (edc, plain)):
            invalid = client.post(location, upload(data))
            assert invalid.context["form"].errors["file"] and not invalid.wsgi_request.FILES
        assert Acknowledgement.objects.count() == count
        if not count:
            assert client.post(generic, upload(plain)).status_code == 302
            assert client.post(edc, upload(t.reply)).status_code == 302
    generic_ack = Acknowledgement.objects.get(edc_receipt=None)
    edc_ack = Acknowledgement.objects.get(edc_receipt=1)
    assert generic_ack.checksum == sha256(plain).hexdigest()
    assert edc_ack.checksum == sha256(t.reply).hexdigest()
    assert client.post(edc, upload(t.reply)).url == url("acknowledgement", t.batch, edc_ack)
    assert client.post(generic, upload(plain)).url == url("acknowledgement", t.batch, generic_ack)
    assert AuditEvent.objects.filter(action="transfer.compared").count() == 2


@pytest.mark.requirement("EXC-004")
@pytest.mark.parametrize("line", [2, 3])
def test_each_receipt_row_must_identify_the_selected_package(delivered, line):
    t = delivered
    start = revision(t)
    rows = t.reply.splitlines(keepends=True)
    original = rows[line - 1]
    digest = sha256(package(t.batch)).hexdigest().encode()
    # The other row is valid. The CSV checksum alone does not identify the full package.
    for current, wrong in (
        (str(t.batch).encode(), b"TR-999999"),
        (digest, t.batch.checksum.encode()),
    ):
        rows[line - 1] = original.replace(current, wrong)
        with pytest.raises(ValidationError, match=rf"[Ll]ine {line}\b"):
            compare_acknowledgement(**t.target, content=b"".join(rows), edc=True)
    assert revision(t) == start
    assert not Acknowledgement.objects.exists()
    assert not AuditEvent.objects.filter(action="transfer.compared").exists()


def test_invalid_envelopes_leave_no_comparison_or_activity(delivered):
    t = delivered
    start = revision(t)
    digest = sha256(package(t.batch)).hexdigest()
    line = f"EDC1,{t.batch},1,{digest},{t.ids[0]},accepted\r\n".encode()
    valid = HEADER + line
    bad = [
        b"",
        HEADER,
        b"\xff" + valid,
        b"\xef\xbb\xbf\xef\xbb\xbf" + valid,
        valid.replace(b"package_sha256", b"csv_sha256"),
        valid.replace(b"release,status", b"status,release"),
        valid + b"\n",
        valid + b'"unterminated',
        valid + b"x" * MAX_BYTES,
        HEADER + line * (MAX_ROWS + 1),
        valid + line.replace(b"accepted", b'"acce\npted"'),
        valid + line.replace(b"accepted", b"accepted,"),
        valid + line.replace(b"accepted", b"accepted\x00"),
        valid + line.replace(b"accepted", b"Accepted"),
        valid + line.replace(b"EDC1", b"EDC2"),
        valid + line.replace(str(t.batch).encode(), b"TR-999999"),
        valid + line.replace(digest.encode(), t.batch.checksum.encode()),
        valid + line.replace(digest.encode(), digest.upper().encode()),
        valid + line.replace(digest.encode(), b"0" * 64),
    ]
    bad.append(valid + f"EDC1,{t.batch},2,{digest},1,accepted\n".encode())
    for number in ("", "0", "01", "1 ", "+1", "１", "1000000000"):
        bad.append(HEADER + f"EDC1,{t.batch},{number},{digest},1,accepted\n".encode())
    for release in ("", "0", "01", "+1", "1.0", "９", UNKNOWN + "0"):
        bad.append(valid + f"EDC1,{t.batch},1,{digest},{release},accepted\n".encode())
    for content in bad:
        with pytest.raises(ValidationError) as error:
            compare_acknowledgement(**t.target, content=content, edc=True)
        assert UNKNOWN not in str(error.value) and "TR-999999" not in str(error.value)
        assert digest not in str(error.value)
    assert revision(t) == start
    assert not Acknowledgement.objects.exists() and not AcknowledgementFinding.objects.exists()
    assert not AuditEvent.objects.filter(action="transfer.compared").exists()
    maximum = HEADER + line.replace(b"accepted", b'"accepted"') * MAX_ROWS
    saved, created = compare_acknowledgement(**t.target, content=maximum, edc=True)
    assert created and saved.lines == MAX_ROWS and saved.duplicates == 1
    assert saved.findings.get(kind=FindingKind.DUPLICATE).accepted_lines == list(
        range(2, MAX_ROWS + 2)
    )


def test_numbered_findings_preserve_bytes_and_lines_without_unknown_values(
    delivered, client, caplog
):
    t = delivered
    client.force_login(t.manager)
    first, second = t.ids
    rows = [(first, "accepted"), (UNKNOWN, "accepted"), (first, "rejected")]
    content = b"\xef\xbb\xbf" + receipt(t.batch, 999999999, rows=rows).replace(b"\r\n", b"\n")
    location = url("edc-compare", t.batch)
    start = revision(t)
    result = client.post(location, upload(content))
    comparison = Acknowledgement.objects.get()
    assert result.url == url("acknowledgement", t.batch, comparison)
    assert not result.wsgi_request.FILES and revision(t) == start + 1
    assert comparison.actor == t.manager and comparison.edc_receipt == 999999999
    assert comparison.checksum == sha256(content).hexdigest()
    assert comparison.lines == 3 and comparison.outstanding and not comparison.complete
    assert comparison.accepted == comparison.rejected == 0
    assert comparison.duplicates == comparison.missing == comparison.unknown == 1
    duplicate, extra, missing = comparison.findings.all()
    assert duplicate.kind == FindingKind.DUPLICATE and duplicate.row.result_id == first
    assert duplicate.accepted_lines == [2] and duplicate.rejected_lines == [4]
    assert extra.kind == FindingKind.UNKNOWN and extra.row_id is None
    assert extra.accepted_lines == [3] and extra.rejected_lines == []
    assert missing.kind == FindingKind.MISSING and missing.row.result_id == second
    assert not missing.accepted_lines and not missing.rejected_lines
    page = client.get(result.url)
    assert b"EDC receipt number" in page.content and b"999999999" in page.content
    assert comparison.checksum.encode() in page.content
    assert b"EDC receipt 999999999" in client.get(url("detail", t.batch)).content
    reads = AccessRecord.objects.filter(
        object_type="transfers.acknowledgement", object_id=str(comparison.pk)
    )
    assert set(reads.values_list("kind", flat=True)) == {AccessKind.RECORD, AccessKind.HISTORY}
    event = AuditEvent.objects.get(action="transfer.compared")
    assert event.after["sha256"] == comparison.checksum and event.after["profile"] == "EDC1"
    assert event.actor == t.manager and event.object_id == str(t.batch.pk)
    for marker in (UNKNOWN, "example-private.csv", t.first.barcode):
        assert marker.encode() not in page.content and marker not in caplog.text
        assert marker not in str(event.after) and marker not in str(dict(client.session))
        assert marker not in str(list(comparison.findings.values()))
    assert t.batch.events.get().action == State.SENT


@pytest.mark.requirement("EXC-007", "EXC-009", "EXC-011")
def test_retry_after_review_reissue_and_final_decision_stays_scoped_to_the_delivery(
    delivered, client
):
    t = delivered
    client.force_login(t.manager)
    archive = package(t.batch)
    issue, created = compare_acknowledgement(**t.target, content=t.mixed, edc=True)
    assert created and issue.complete and issue.outstanding
    assert issue.accepted == issue.rejected == 1
    assert issue.findings.get().rejected_lines == [3]
    assert preview(t.manager, t.study) is None and t.batch.events.get().action == State.SENT
    start = revision(t)
    for changed in (t.reply, t.mixed.replace(b"\r\n", b"\n"), b"\xef\xbb\xbf" + t.mixed):
        with pytest.raises(ValidationError, match="different file"):
            compare_acknowledgement(**t.target, content=changed, edc=True)
    assert revision(t) == start and Acknowledgement.objects.get() == issue
    assert AuditEvent.objects.get(action="transfer.compared").after["acknowledgement"] == issue.pk

    corrected = receipt(t.batch, 2)
    clean, created = compare_acknowledgement(**t.target, content=corrected, edc=True)
    assert created and not clean.outstanding and clean.edc_receipt == 2
    assert sheet(t.supervisor, t.study).counts["comparisons"] == 1
    assert open_acknowledgements().get() == issue and preview(t.manager, t.study) is None
    record_step(**t.target, action=State.REJECTED, reference="EX-REJECT", reason="Revise mapping")
    configure(t, version=1, codes={"MX1": "NEW1", "MX2": "NEW2"})
    replacement = prepare(**t.scope, token=preview(t.manager, t.study).token)
    assert all(row.cells["change"] == "REISSUE" for row in replacement.rows.all())
    assert all(row.previous.transfer == t.batch for row in replacement.rows.all())
    target = dict(**t.scope, transfer_id=replacement.pk)
    record_step(**target, action=State.SENT, reference="EX-REISSUE")
    assert package(replacement).startswith(f"EDC1,{replacement},2,2,".encode())
    for old in (t.reply, t.reply.replace(str(t.batch).encode(), str(replacement).encode())):
        with pytest.raises(ValidationError):
            compare_acknowledgement(**target, content=old, edc=True)
    new, created = compare_acknowledgement(**target, content=receipt(replacement), edc=True)
    assert created and new.edc_receipt == issue.edc_receipt == 1
    assert new.complete and new.accepted == 2
    record_step(**target, action=State.ACCEPTED, reference="EX-ACCEPT")
    assert not sheet(t.supervisor, t.study).ready
    with pytest.raises(ValidationError, match="outstanding"):
        lock(t.supervisor, t.study)
    review_acknowledgement(**t.target, acknowledgement_id=issue.pk, reason="Reissue confirmed")
    check = sheet(t.supervisor, t.study)
    assert check.ready
    assert compare_acknowledgement(
        **{**t.target, "actor": t.supervisor}, content=t.mixed, edc=True
    ) == (issue, False)
    assert client.get(url("edc-download", t.batch)).content == archive
    assert sheet(t.supervisor, t.study).revision == check.revision
    assert lock(t.supervisor, t.study, check.token).locked
    for data in (t.mixed, receipt(t.batch, 3)):
        with pytest.raises(StudyLocked):
            compare_acknowledgement(**t.target, content=data, edc=True)
        denied = client.post(url("edc-compare", t.batch), upload(data))
        assert denied.url == url("detail", t.batch) and not denied.wsgi_request.FILES
    page = client.get(url("detail", t.batch))
    assert url("edc-compare", t.batch).encode() not in page.content
    assert client.get(url("edc-download", t.batch)).content == archive
    assert client.get(url("acknowledgement", t.batch, issue)).status_code == 200
    assert AuditEvent.objects.filter(action="transfer.compared").count() == 3


@pytest.mark.requirement("EXC-006")
def test_current_role_and_study_gate_every_receipt_and_download(delivered, client):
    t = delivered
    record, _ = compare_acknowledgement(**t.target, content=t.reply, edc=True)
    outside = staff("data_manager", "outside")
    other = make_visit(outside, code="EX-OTHER").participant.study
    portal = User.objects.create_user(
        "site", "site@example.invalid", client=t.visit.participant.site.client
    )
    other_target = dict(actor=outside, study_id=other.pk, transfer_id=t.batch.pk)
    with pytest.raises(PermissionDenied):
        compare_acknowledgement(**other_target, content=t.reply, edc=True)
    t.study.members.filter(user=t.manager).update(is_active=False)
    t.supervisor.groups.clear()
    next_reply = receipt(t.batch, 2)
    start = revision(t)
    for actor, status in (
        (t.analyst, 403),
        (t.reviewer, 403),
        (portal, 403),
        (outside, 404),
        (t.manager, 404),
        (t.supervisor, 403),
    ):
        client.force_login(actor)
        for page in (
            url("edc-download", t.batch),
            url("edc-compare", t.batch),
            url("acknowledgement", t.batch, record),
        ):
            assert client.get(page).status_code == status
        for data in (t.reply, next_reply):
            response = client.post(url("edc-compare", t.batch), upload(data))
            assert response.status_code == status and not response.wsgi_request.FILES
            with pytest.raises(PermissionDenied):
                compare_acknowledgement(**{**t.target, "actor": actor}, content=data, edc=True)
    assert not AccessRecord.objects.filter(object_type__startswith="transfers.").exists()
    assert revision(t) == start and Acknowledgement.objects.get() == record


@pytest.mark.requirement("EXC-010")
def test_audit_failure_rolls_back_the_number_and_suppresses_upload_details(
    delivered, settings, client, monkeypatch
):
    t = delivered
    settings.DEBUG = False
    client.force_login(t.manager)
    client.raise_request_exception = False
    content = receipt(t.batch, rows=[(UNKNOWN, "rejected")])
    start = revision(t)
    audit_error = RuntimeError("Audit unavailable")

    def fail(**kwargs):
        assert kwargs["action"] == "transfer.compared"
        raise audit_error

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        response = client.post(url("edc-compare", t.batch), upload(content))
    assert response.status_code == 500 and not response.wsgi_request.FILES
    assert response.exc_info[1] is audit_error
    report = ExceptionReporter(response.wsgi_request, *response.exc_info).get_traceback_text()
    assert UNKNOWN not in report and "example-private.csv" not in report
    assert not Acknowledgement.objects.exists() and not AcknowledgementFinding.objects.exists()
    assert (
        revision(t) == start and not AuditEvent.objects.filter(action="transfer.compared").exists()
    )
    saved, created = compare_acknowledgement(**t.target, content=content, edc=True)
    assert saved.edc_receipt == 1 and created and revision(t) == start + 1
    assert compare_acknowledgement(**t.target, content=content, edc=True) == (saved, False)
    assert Acknowledgement.objects.get() == saved and revision(t) == start + 1
    assert saved.checksum == sha256(content).hexdigest()
    assert saved.findings.get(kind=FindingKind.UNKNOWN).rejected_lines == [2]
    missing = saved.findings.filter(kind=FindingKind.MISSING)
    assert set(missing.values_list("row__result_id", flat=True)) == set(t.ids)
    event = AuditEvent.objects.get(action="transfer.compared")
    assert event.actor == t.manager and event.object_id == str(t.batch.pk)
    assert event.after["acknowledgement"] == saved.pk and event.after["sha256"] == saved.checksum


def test_database_guards_scoped_number_and_original_comparison(delivered):
    t = delivered
    first, _ = compare_acknowledgement(**t.target, content=t.mixed, edc=True)
    for number in (0, 1, 1_000_000_000):
        with pytest.raises(IntegrityError), transaction.atomic():
            Acknowledgement.objects.create(
                transfer=t.batch,
                actor=t.manager,
                checksum=sha256(t.reply).hexdigest(),
                edc_receipt=number,
                lines=2,
                accepted=2,
                rejected=0,
                missing=0,
                duplicates=0,
                unknown=0,
            )
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        Acknowledgement.objects.filter(pk=first.pk).update(edc_receipt=2)
    with pytest.raises(DatabaseError, match="Historical"), transaction.atomic():
        Acknowledgement.objects.filter(pk=first.pk)._raw_delete(using="default")
    assert Acknowledgement.objects.get().edc_receipt == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("EXC-008")
@pytest.mark.parametrize("changed", [False, True])
def test_concurrent_receipts_create_one_comparison(delivered, changed):
    t = delivered
    start = revision(t)
    gate = Barrier(2, timeout=10)

    def save(actor, content):
        try:
            gate.wait()
            try:
                record, created = compare_acknowledgement(
                    **{**t.target, "actor": actor}, content=content, edc=True
                )
            except ValidationError as exc:
                assert "different file" in str(exc)
                return "conflict"
            assert record.checksum == sha256(content).hexdigest()
            return "created" if created else "replayed"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(save, [t.manager, t.supervisor], [t.mixed, t.reply if changed else t.mixed])
        )
    assert set(outcomes) == {"created", "conflict" if changed else "replayed"}
    saved = Acknowledgement.objects.get()
    assert saved.edc_receipt == 1 and saved.actor in (t.manager, t.supervisor)
    assert saved.findings.count() == int(saved.checksum == sha256(t.mixed).hexdigest())
    assert revision(t) == start + 1
    event = AuditEvent.objects.get(action="transfer.compared")
    assert event.actor == saved.actor and event.after["acknowledgement"] == saved.pk


def test_batch_history_cost_is_bounded_with_more_than_one_page_of_receipts(
    delivered, client, django_assert_max_num_queries
):
    t = delivered
    for number in range(1, 22):
        compare_acknowledgement(**t.target, content=receipt(t.batch, number), edc=True)
    client.force_login(t.manager)
    with django_assert_max_num_queries(40):
        page = client.get(url("detail", t.batch))
        assert len(page.context["comparisons"]) == 20
        assert page.context["comparisons"].paginator.count == 21
