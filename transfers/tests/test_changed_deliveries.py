"""An amendment during external delivery must leave a complete and truthful trail."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from results.models import Decision, Quality
from results.services import review_result, submit_result
from results.tests.factories import release_result
from studies.models import StudyActivity, StudyMember
from transfers.models import Event, State
from transfers.selectors import QUEUES, delivery_history, preview, study_queue
from transfers.services import prepare, record_prior_delivery, record_step

from .conftest import staff

pytestmark = pytest.mark.django_db


def _url(step, record):
    return reverse(f"transfer-{step}", args=[record.pk])


def _amend(t, quality=Quality.PASS, revision=1):
    return submit_result(
        actor=t.analyst,
        specimen_id=t.first.pk,
        expected_revision=revision,
        value="6.4209" if revision == 1 else "4.008",
        qc=quality,
        reason="Check prior observation",
    )


def _supervisor(t):
    supervisor = staff("supervisor")
    StudyMember.objects.create(study=t.study, user=supervisor)
    return supervisor


def _prior(t, actor):
    return {
        "actor": actor,
        "study_id": t.study.pk,
        "transfer_id": t.batch.pk,
        "occurred_at": t.batch.prepared_at + timedelta(seconds=10),
        "reference": "EX-DELIVERY",
        "reason": "Release changed before confirmation",
        "confirmed": True,
    }


@pytest.fixture
def delayed(prepared, monkeypatch):
    t = prepared
    t.prior = _prior(t, _supervisor(t))
    # The external delivery precedes the amendment. The lab is catching up now.
    now = t.batch.prepared_at + timedelta(minutes=3)
    monkeypatch.setattr(timezone, "now", lambda: now)
    t.amendment = _amend(t)
    return t


def test_prior_delivery_only_for_stale_preparations_and_assigned_supervisors(prepared, client):
    t = prepared
    prior = _prior(t, _supervisor(t))
    route = _url("prior-delivery", t.batch)
    detail = _url("detail", t.batch)
    client.force_login(prior["actor"])
    assert client.get(route).url == detail
    assert f'href="{route}"'.encode() not in client.get(detail).content
    with pytest.raises(ValidationError, match="blocked"):
        record_prior_delivery(**prior)
    _amend(t)
    for actor in [t.manager, t.reviewer, staff("supervisor", "other")]:
        client.force_login(actor)
        assert client.get(route).status_code in (403, 404)
        assert client.post(route, {}).status_code in (403, 404)
        with pytest.raises(PermissionDenied):
            record_prior_delivery(**{**prior, "actor": actor})
    client.force_login(t.manager)
    assert f'href="{route}"'.encode() not in client.get(detail).content
    StudyMember.objects.filter(user=prior["actor"]).update(is_active=False)
    with pytest.raises(PermissionDenied):
        record_prior_delivery(**prior)
    assert not Event.objects.exists()


def test_prior_delivery_requires_evidence_and_a_valid_time(delayed):
    t = delayed
    for key, value in (
        ("occurred_at", None),
        ("occurred_at", timezone.make_naive(t.prior["occurred_at"])),
        ("occurred_at", t.batch.prepared_at),
        ("occurred_at", t.batch.prepared_at - timedelta(seconds=1)),
        ("occurred_at", timezone.now() + timedelta(seconds=1)),
        ("reference", " "),
        ("reason", " "),
        ("confirmed", False),
        ("confirmed", 1),
    ):
        with pytest.raises(ValidationError) as error:
            record_prior_delivery(**{**t.prior, key: value})
        assert key in error.value.message_dict
    assert not Event.objects.exists()
    for action, reason in ((State.VOID, "Example"), (State.SENT, "")):
        with pytest.raises(IntegrityError), transaction.atomic():
            Event.objects.create(
                actor=t.prior["actor"],
                transfer=t.batch,
                occurred_at=t.prior["occurred_at"],
                action=action,
                reason=reason,
                reference="EXAMPLE",
            )


def test_prior_delivery_preserves_timestamps_and_allows_a_real_reply(delayed, client):
    t = delayed
    actor = t.prior["actor"]
    client.force_login(actor)
    route = _url("prior-delivery", t.batch)
    detail = _url("detail", t.batch)
    assert f'href="{route}"'.encode() in client.get(detail).content
    assert b"Do not send" in client.get(route).content
    assert client.get(_url("download", t.batch)).url == detail
    data = {
        "occurred_at": timezone.localtime(t.prior["occurred_at"]).strftime("%Y-%m-%dT%H:%M:%S"),
        "reference": t.prior["reference"],
        "reason": t.prior["reason"],
    }
    assert client.post(route, data).context["form"].errors["confirmed"]
    assert client.post(route, {**data, "confirmed": "0"}).context["form"].errors["confirmed"]
    data["confirmed"] = "on"
    assert client.post(_url("handoff", t.batch), data).url == detail
    assert not t.batch.events.exists()
    assert client.post(route, data).url == detail
    event = t.batch.events.get()
    assert event.action == State.SENT and event.actor == actor
    assert event.occurred_at == t.prior["occurred_at"].replace(microsecond=0)
    assert event.recorded_at > event.occurred_at > t.batch.prepared_at
    assert event.reason == t.prior["reason"]
    assert client.post(route, data).url == detail and t.batch.events.count() == 1
    log = AuditEvent.objects.get(action="transfer.sent")
    assert log.actor == actor and log.after["prior_delivery_confirmed"] is True
    assert event.reason not in str(log.after) and event.reference not in str(log.after)
    page = client.get(detail).content
    assert b"Prior delivery recorded" in page and b"Delivered at" in page
    assert b"6.4209" not in page and b"Release changed" in page
    assert study_queue(t.manager).get().changed_since_delivery
    assert (
        client.post(
            _url("response", t.batch),
            {
                "decision": "accepted",
                "reference": "EX-DECISION",
            },
        ).url
        == detail
    )
    assert t.batch.events.last().action == State.ACCEPTED
    assert preview(t.manager, t.study) is None
    review_result(
        actor=t.reviewer,
        specimen_id=t.first.pk,
        expected_revision=t.amendment.revision,
        decision=Decision.RELEASE,
    )
    (row,) = preview(t.manager, t.study).rows
    assert row.previous == t.batch.rows.get() and row.cells["change"] == "CORRECTION"


def test_recording_delivery_that_followed_a_release_change_preserves_the_evidence(
    prepared, client, monkeypatch
):
    t = prepared
    prior = _prior(t, _supervisor(t))
    # The file was downloaded, an amendment was entered, then an external
    # delivery happened. The supervisor must be able to document the true order.
    now = t.batch.prepared_at + timedelta(minutes=1)
    monkeypatch.setattr(timezone, "now", lambda: now)
    correction = _amend(t)
    prior["occurred_at"] = now + timedelta(minutes=1)
    prior["reason"] = "External delivery confirmed by the sponsor"
    now += timedelta(minutes=2)
    event = record_prior_delivery(**prior)
    event.refresh_from_db()
    assert t.batch.prepared_at < correction.entered_at < event.occurred_at < event.recorded_at
    assert event.occurred_at == prior["occurred_at"]
    assert event.recorded_at == now
    assert event.reason == prior["reason"] and event.reference == prior["reference"]
    assert t.batch.rows.get().result == t.released
    client.force_login(t.manager)
    assert study_queue(t.manager).filter(**QUEUES["changed"]).get() == t.study
    desk = client.get(_url("study", t.study))
    assert b"Affected deliveries" in desk.content
    assert desk.context["latest_changed"] == t.batch
    assert b"6.4209" not in desk.content


def test_rejection_of_prior_delivery_reissues_only_still_eligible_releases(ready, monkeypatch):
    t = ready
    second = release_result(t.second, t.analyst, t.reviewer)
    t.batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
    prior = _prior(t, _supervisor(t))
    monkeypatch.setattr(timezone, "now", lambda: t.batch.prepared_at + timedelta(minutes=2))
    _amend(t, Quality.HOLD)
    record_prior_delivery(**prior)
    record_step(
        **t.scope,
        transfer_id=t.batch.pk,
        action=State.REJECTED,
        reference="EX-R",
        reason="Revise headings",
    )
    (row,) = preview(t.manager, t.study).rows
    assert row.result == second and row.cells["change"] == "REISSUE"
    assert row.cells["prior_batch"] == str(t.batch)


def test_flag_tracks_latest_delivery_even_after_a_correction_is_prepared(client, prepared):
    t = prepared
    client.force_login(t.manager)
    listing = reverse("transfer-list", query={"queue": "changed"})
    study = _url("study", t.study)
    changed = study_queue(t.manager).filter(**QUEUES["changed"])
    record_step(**t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="EX-1")
    record_step(**t.scope, transfer_id=t.batch.pk, action=State.ACCEPTED, reference="EX-2")
    assert not changed.exists()
    entry = _amend(t)
    assert changed.get() == t.study
    assert not study_queue(staff("data_manager", "other")).filter(**QUEUES["changed"]).exists()
    assert list(client.get(listing).context["page_obj"]) == [t.study]
    response = client.get(study)
    assert b"6.4209" not in response.content
    assert b"Show affected transfers" in response.content
    assert _url("detail", t.batch).encode() in response.content
    assert list(client.get(study, {"changed": "yes"}).context["batches"]) == [t.batch]
    review_result(
        actor=t.reviewer,
        specimen_id=t.first.pk,
        expected_revision=entry.revision,
        decision=Decision.RELEASE,
    )
    correction = prepare(**t.scope, token=preview(t.manager, t.study).token)
    assert changed.exists()
    record_step(**t.scope, transfer_id=correction.pk, action=State.SENT, reference="EX-3")
    assert not changed.exists()
    assert not list(client.get(listing).context["page_obj"])
    assert b"No deliveries are still affected" in client.get(study, {"changed": "yes"}).content
    _amend(t, Quality.HOLD, revision=2)
    assert changed.exists()
    assert list(delivery_history(t.manager, t.study).filter(changed_since_delivery=True)) == [
        correction
    ]
    assert b"4.008" not in client.get(study).content
    assert list(client.get(study, {"changed": "yes"}).context["batches"]) == [correction]


def _compete_with_void(t, supervisor, *, prior=False):
    activity = StudyActivity.objects.get(study=t.study)
    revision = activity.revision
    start = Barrier(2, timeout=10)

    def save(action):
        try:
            start.wait()
            if action == State.VOID:
                record_step(**t.scope, transfer_id=t.batch.pk, action=action, reason="Unsent")
            elif prior:
                record_prior_delivery(**t.prior)
            else:
                record_step(
                    actor=supervisor,
                    study_id=t.study.pk,
                    transfer_id=t.batch.pk,
                    action=action,
                    reference="EX-SENT",
                )
            return action
        except ValidationError as error:
            if prior and action == State.SENT:
                assert "Only a blocked preparation" in str(error)
            else:
                assert "no longer at this step" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, [State.SENT, State.VOID]))
    (winner,) = [action for action in outcomes if action is not None]
    event = t.batch.events.get()
    assert event.action == winner
    assert event.actor == (supervisor if winner == State.SENT else t.manager)
    audit = AuditEvent.objects.get(action__in=["transfer.sent", "transfer.void"])
    assert audit.actor == event.actor and audit.action == f"transfer.{winner}"
    assert audit.study_id == t.study.pk and audit.object_id == str(t.batch.pk)
    assert audit.before == {"state": State.PREPARED}
    after = {"state": winner, "event": event.pk}
    if prior and winner == State.SENT:
        after["prior_delivery_confirmed"] = True
    assert audit.after == after
    activity.refresh_from_db()
    assert activity.revision == revision + 1


@pytest.mark.requirement("TRF-025")
@pytest.mark.django_db(transaction=True)
def test_void_and_handoff_cannot_both_commit(prepared):
    _compete_with_void(prepared, _supervisor(prepared))


@pytest.mark.requirement("TRF-025")
@pytest.mark.django_db(transaction=True)
def test_void_and_prior_delivery_cannot_both_commit(delayed):
    _compete_with_void(delayed, delayed.prior["actor"], prior=True)
