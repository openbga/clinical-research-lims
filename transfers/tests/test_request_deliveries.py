"""Each requested test on a shared barcode has its own delivery history."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.roles import MASKING_CAPABILITY
from results.models import Decision, Disposition, Quality
from results.services import decide_request, review_result, submit_result
from results.tests.factories import make_grouped_team, release_result
from specimens.models import Arrival
from specimens.services import correct_arrival
from studies import masking
from transfers import selectors
from transfers.layout import DEFAULT_HEADERS, edc_bytes
from transfers.models import State
from transfers.selectors import delivery_history, frozen_rows, preview, stale, study_queue
from transfers.services import prepare, record_prior_delivery, record_step

from .conftest import configure

CODES = {"MX1": "EX01", "MX2": "EX02", "MX3": "EX03", "MX4": "EX04"}


def _amend(t, request, value, *, qc=Quality.PASS):
    return submit_result(
        actor=t.analyst,
        request_id=request.pk,
        expected_revision=1,
        expected_sequence=0,
        value=value,
        qc=qc,
        reason="Checked observation",
    )


def _release_pending(t, request, pending):
    return review_result(
        actor=t.reviewer,
        request_id=request.pk,
        expected_revision=pending.revision,
        expected_sequence=0,
        decision=Decision.RELEASE,
    ).result


@pytest.fixture
def shared(db):
    t = make_grouped_team()
    t.scope = dict(actor=t.manager, study_id=t.study.pk)
    configure(t, codes=CODES)
    t.number = release_result(t.numeric, t.analyst, t.reviewer, value="6.250")
    t.code = release_result(t.coded, t.analyst, t.reviewer, value="007")
    decide_request(
        actor=t.reviewer,
        request_id=t.text.pk,
        expected_revision=0,
        expected_sequence=0,
        action=Disposition.CLOSE,
        reason="No observation",
    )
    return t


def _prepare(t):
    return prepare(**t.scope, token=preview(t.manager, t.study).token)


def _send(t, batch):
    record_step(**t.scope, transfer_id=batch.pk, action=State.SENT, reference="Example delivery")


def _lineage(row, result, change, previous=None):
    assert row.result == result
    assert row.previous == previous
    assert row.cells["change"] == change
    assert row.cells["prior_batch"] == (str(previous.transfer) if previous else "")
    assert row.cells["prior_release"] == (str(previous.result_id) if previous else "")
    assert row.cells["prior_revision"] == (previous.cells["revision"] if previous else "")


def test_rejection_with_remapped_tests_keeps_each_prior_release_and_frozen_bytes(shared):
    t = shared
    first = _prepare(t)
    number, code = first.rows.all()
    assert [number.ordinal, code.ordinal] == [1, 2]
    assert number.cells["specimen"] == code.cells["specimen"] == t.specimen.barcode
    _lineage(number, t.number, "NEW")
    _lineage(code, t.code, "NEW")
    package = edc_bytes(first, first.rows.all())
    assert b'"EX01","6.250","AU"' in package and b'"EX02","007",""' in package
    assert b"EX03" not in package and b"No observation" not in package
    _send(t, first)
    record_step(
        **t.scope,
        transfer_id=first.pk,
        action=State.REJECTED,
        reference="Example reply",
        reason="Review mapping",
    )
    configure(t, version=1, codes=CODES | {"MX1": "EX02", "MX2": "EX01"})
    old = preview(t.manager, t.study)
    amended = release_result(t.coded, t.analyst, t.reviewer, value="A-2", reason="Correct code")
    with pytest.raises(ValidationError, match="latest rows"):
        prepare(**t.scope, token=old.token)
    replacement = _prepare(t)
    reissue, correction = replacement.rows.all()
    assert reissue.cells["test"] == "EX02" and correction.cells["test"] == "EX01"
    _lineage(reissue, t.number, "REISSUE", number)
    _lineage(correction, amended, "CORRECTION", code)
    assert study_queue(t.manager).get().changed_since_delivery
    _send(t, replacement)
    assert not study_queue(t.manager).get().changed_since_delivery
    assert edc_bytes(first, first.rows.all()) == package


@pytest.mark.requirement("TRF-028")
@pytest.mark.parametrize("quality", [Quality.PASS, Quality.HOLD])
def test_an_amendment_blocks_the_preparation_but_a_void_gives_neither_test_a_prior(
    shared, quality, client
):
    t = shared
    first = _prepare(t)
    pending = _amend(t, t.numeric, "5.80000070", qc=quality)
    assert list(frozen_rows(t.manager, first).values_list("result_id", "release_changed")) == [
        (t.number.pk, True),
        (t.code.pk, False),
    ]
    client.force_login(t.manager)
    detail = reverse("transfer-detail", args=[first.pk])
    assert client.get(reverse("transfer-edc-download", args=[first.pk])).url == detail
    page = client.get(detail)
    assert pending.value.encode() not in page.content
    for row in first.rows.all():
        markup = page.content.split(f'id="transfer-row-{row.pk}"'.encode())[1].split(b"</tr>")[0]
        assert markup.count(b"Release changed") == (1 if row.result_id == t.number.pk else 0)
    with pytest.raises(ValidationError, match="Void"):
        _send(t, first)
    record_step(**t.scope, transfer_id=first.pk, action=State.VOID, reason="Unsent")
    sibling = _prepare(t)
    _lineage(sibling.rows.get(), t.code, "NEW")
    if quality == Quality.HOLD:
        current = release_result(
            t.numeric, t.analyst, t.reviewer, value="5.810", reason="Resolve hold"
        )
    else:
        current = _release_pending(t, t.numeric, pending)
    assert not stale(t.manager, sibling)
    _send(t, sibling)
    _lineage(_prepare(t).rows.get(), current, "NEW")


def test_only_a_handoff_for_the_same_test_clears_an_affected_delivery(shared, monkeypatch):
    t = shared
    monkeypatch.setattr(selectors, "BATCH_SIZE", 1)
    assert preview(t.manager, t.study).more
    first = _prepare(t)
    _send(t, first)
    pending = _amend(t, t.numeric, "5.800")
    second = _prepare(t)
    _lineage(second.rows.get(), t.code, "NEW")
    _send(t, second)

    def affected():
        return list(delivery_history(t.manager, t.study).filter(changed_since_delivery=True))

    assert affected() == [first]
    changed = study_queue(t.manager).filter(**selectors.QUEUES["changed"])
    assert changed.get() == t.study
    assert frozen_rows(t.manager, first).get().release_changed
    assert not frozen_rows(t.manager, second).get().release_changed
    _amend(t, t.coded, "A-2", qc=Quality.HOLD)
    assert affected() == [second, first]
    assert changed.get() == t.study
    assert preview(t.manager, t.study) is None
    _release_pending(t, t.numeric, pending)
    correction = _prepare(t)
    _lineage(correction.rows.get(), pending, "CORRECTION", first.rows.get())
    assert affected() == [second, first]
    _send(t, correction)
    assert affected() == [second]
    assert changed.get() == t.study
    resolved = release_result(t.coded, t.analyst, t.reviewer, value="A-2", reason="Resolve hold")
    last = _prepare(t)
    _lineage(last.rows.get(), resolved, "CORRECTION", second.rows.get())
    _send(t, last)
    assert affected() == []
    assert not changed.exists()


@pytest.mark.parametrize("simultaneous", [False, True])
def test_verified_handoff_keeps_both_prior_rows_in_release_time_then_id_order(
    shared, monkeypatch, simultaneous
):
    t = shared
    first = _prepare(t)
    delivered = timezone.now()
    number = _amend(t, t.numeric, "8.140")
    code = _amend(t, t.coded, "A-2")
    record_prior_delivery(
        actor=t.supervisor,
        study_id=t.study.pk,
        transfer_id=first.pk,
        confirmed=True,
        occurred_at=delivered,
        reason="Verified handoff after both revisions changed",
        reference="Example dispatch",
    )
    assert preview(t.manager, t.study) is None
    # Release in reverse entry order. Only a tie puts the earlier entry first.
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    _release_pending(t, t.coded, code)
    if not simultaneous:
        now += timedelta(seconds=1)
    _release_pending(t, t.numeric, number)
    rows = list(_prepare(t).rows.all())
    assert [row.ordinal for row in rows] == [1, 2]
    expected = [number, code] if simultaneous else [code, number]
    for row, result in zip(rows, expected, strict=True):
        prior = first.rows.get(result__test_code=result.test_code)
        _lineage(row, result, "CORRECTION", prior)


def test_protecting_a_closed_sibling_still_restricts_the_entire_archive(shared, client):
    t = shared
    batch = _prepare(t)
    _send(t, batch)
    package = edc_bytes(batch, batch.rows.all())
    path = reverse("transfer-edc-download", args=[batch.pk])
    client.force_login(t.manager)
    assert client.get(path).content == package
    t.supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))

    def decide(**target):
        action = dict(actor=t.supervisor, study_id=t.study.pk, **target)
        masking.decide(
            **action, token=masking.confirmation_token(**action), reason="Review test access"
        )

    decide(intent="protect", test_code=t.text.requirement.test_code)
    assert client.get(path).status_code == 404
    assert not frozen_rows(t.manager, batch).exists()
    with pytest.raises(PermissionDenied):
        preview(t.manager, t.study)
    decide(intent="grant", user_id=t.manager.pk)
    assert client.get(path).content == package
    assert list(frozen_rows(t.manager, batch).values_list("result_id", flat=True)) == [
        t.number.pk,
        t.code.pk,
    ]


@pytest.mark.requirement("REC-013", "REC-014")
def test_condition_corrections_affect_only_files_with_the_codes(shared, client):
    t = shared

    def correct(*codes, logger=""):
        t.specimen.refresh_from_db()
        correct_arrival(
            actor=t.supervisor,
            specimen_id=t.specimen.pk,
            expected_revision=t.specimen.revision,
            temperature="unknown",
            conditions=codes,
            note="EX-NOTE" if "other" in codes else "",
            logger_reference=logger,
            reason="EX-CHECK",
        )

    Arrival.objects.create(
        specimen=t.specimen, recorded_by=t.supervisor, conditions=["clotted"], temperature="unknown"
    )
    # A pre-existing specification omits the column and ignores corrections.
    first = _prepare(t)
    assert all("specimen_condition" not in row.cells for row in first.rows.all())
    correct()
    _send(t, first)
    record_step(
        **t.scope,
        transfer_id=first.pk,
        action=State.REJECTED,
        reference="EX-1",
        reason="Include condition codes",
    )
    configure(
        t, version=1, codes=CODES, headers=DEFAULT_HEADERS | {"specimen_condition": "CONDITION"}
    )
    empty = preview(t.manager, t.study)
    assert [row.cells["specimen_condition"] for row in empty.rows] == ["", ""]
    correct("other", "haemolysed", logger="EX-LOGGER")
    with pytest.raises(ValidationError, match="latest rows"):
        prepare(**t.scope, token=empty.token)
    client.force_login(t.manager)
    study_page = client.get(reverse("transfer-study", args=[t.study.pk])).content
    batch = _prepare(t)
    detail = reverse("transfer-detail", args=[batch.pk])
    for page in (study_page, client.get(detail).content):
        assert page.count(b"haemolysed,other") == 2
        assert b'<th scope="col">Reference range</th>' not in page
    package = edc_bytes(batch, batch.rows.all())
    assert package.count(b'"haemolysed,other"') == 2 and b'"CONDITION"' in package
    assert b"EX-NOTE" not in package and b"EX-LOGGER" not in package and b"EX-CHECK" not in package
    correct("haemolysed", "other", logger="EX-REVISED")
    assert not stale(t.manager, batch)
    correct("lipaemic")
    assert stale(t.manager, batch)
    page = client.get(detail).content
    for row in batch.rows.all():
        markup = page.split(f'id="transfer-row-{row.pk}"'.encode())[1].split(b"</tr>")[0]
        assert b"Condition changed" in markup and b"Release changed" not in markup
    for route in ("transfer-download", "transfer-edc-download"):
        assert client.get(reverse(route, args=[batch.pk])).url == detail
    with pytest.raises(ValidationError, match="Void"):
        _send(t, batch)
    record_step(**t.scope, transfer_id=batch.pk, action=State.VOID, reason="Corrected")
    updated = _prepare(t)
    _send(t, updated)
    archive = reverse("transfer-download", args=[updated.pk])
    original = client.get(archive).content
    assert original.count(b'"lipaemic"') == 2
    assert not study_queue(t.manager).get().changed_since_delivery
    correct()
    assert study_queue(t.manager).get().changed_since_delivery
    assert delivery_history(t.manager, t.study).get(changed_since_delivery=True) == updated
    assert client.get(archive).content == original
