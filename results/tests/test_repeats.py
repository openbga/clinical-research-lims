"""Selection belongs to a release. Measurements, reasons and earlier deliveries survive."""

import csv
import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse

from core.models import AuditEvent
from results import services
from results.models import RepeatRequest, ResultReview
from results.selectors import released_results, result_worklist
from results.tests.factories import make_grouped_team, release_result, worker
from results.tests.test_masking import lock, masking_decisions, reads
from results.tests.test_ranges import limits, main
from results.tests.test_request_views import proof, url
from studies.closeout import checklist
from studies.locking import StudyLocked
from studies.models import StudyActivity
from transfers.layout import DEFAULT_HEADERS, csv_bytes
from transfers.selectors import preview
from transfers.services import prepare, record_step, save_specification


def ask(team, previous, category="qc", **kwargs):
    return services.request_repeat(
        actor=team.analyst,
        request_id=team.specimen.test_requests.get().pk,
        expected_revision=previous.revision,
        category=category,
        **kwargs,
    )


def enter(team, previous, value, *, repeat=None, **kwargs):
    return services.submit_result(
        actor=team.analyst,
        specimen_id=team.specimen.pk,
        expected_revision=previous.revision,
        value=value,
        qc="pass",
        reason="Source checked",
        repeat_id=repeat and repeat.pk,
        **kwargs,
    )


@pytest.mark.requirement("RES-015", "RES-017")
def test_repeat_suspends_release_and_freezes_selected_value_and_limits(team, client):
    scope = dict(actor=team.manager, study_id=team.study.pk)
    save_specification(
        **scope,
        expected_version=0,
        headers=DEFAULT_HEADERS
        | {"repeat_count": "N", "range_indicator": "FLAG", "range_lower": "L", "range_upper": "U"},
        test_codes={"MX1": "A1", "MX2": "A2"},
        reason="Agreed layout",
    )
    version = limits(team)
    first = release_result(team.specimen, team.analyst, team.reviewer, value="3.4000")
    old = prepare(**scope, token=preview(team.manager, team.study).token)
    target = team.specimen.test_requests.get()
    amend = services.confirmation_token(actor=team.analyst, request_id=target.pk, intent="entry")
    repeat = ask(team, first, "sponsor", note="  EX-08  ")
    assert repeat.note == "EX-08"
    assert not released_results(team.manager).exists()
    assert result_worklist(team.reviewer).get().result_state == "repeat"
    sheet = checklist(actor=team.supervisor, study_id=team.study.pk)
    assert not sheet.ready and sheet.counts["repeat"] == 1 and sheet.released == 0
    client.force_login(team.supervisor)
    dashboard = client.get(reverse("dashboard"))
    queue = next(q for q in dashboard.context["queues"] if q["label"] == "Awaiting repeat")
    assert queue["count"] == 1
    assert list(client.get(queue["url"]).context["page_obj"]) == [target]
    closeout = client.get(reverse("study-closeout", args=[team.study.pk]))
    check = next(c for c in closeout.context["checks"] if c.title == "Awaiting repeat")
    assert check.count == 1 and list(client.get(check.url).context["page_obj"]) == [target]
    with pytest.raises(ValidationError, match="has changed"):
        record_step(**scope, transfer_id=old.pk, action="sent", reference="EX-10")
    assert not old.events.filter(action="sent").exists()
    record_step(**scope, transfer_id=old.pk, action="void", reason="Repeat requested")
    assert preview(team.manager, team.study) is None
    # More fractional digits than a timestamp so we can check the entire CSV for this value.
    repeat_value = "2.551234567"
    with pytest.raises(ValidationError, match="changed"):
        enter(team, first, repeat_value)
    with pytest.raises(ValidationError, match="changed"):
        enter(team, first, repeat_value, repeat=repeat, token=amend)
    limits(team, lower="2.60", upper="3", replaces=version, version=1)
    second = enter(team, first, repeat_value, repeat=repeat)
    assert (second.observation, second.repeat_count, second.revision) == (2, 1, 2)
    assert not released_results(team.manager).exists()
    review = dict(
        actor=team.reviewer, request_id=target.pk, expected_revision=2, decision="release"
    )
    services.review_result(**review, reported_id=first.pk, reason="Original controls passed")
    assert released_results(team.manager).get().reported == first
    client.force_login(team.reviewer)
    row = client.get(reverse("result-list")).context["page_obj"][0]
    assert row.indicator == "within" and row.range_review
    plan = preview(team.manager, team.study)
    (row,) = plan.rows
    assert row.result_id == second.pk
    batch = prepare(**scope, token=plan.token)
    content = csv_bytes(batch.specification, batch.rows.all())
    assert content == csv_bytes(plan.specification, plan.rows)
    (exported,) = csv.DictReader(io.StringIO(content.decode()))
    assert exported["RELEASE"] == str(second.pk)
    assert (exported["RESULT"], exported["N"]) == ("3.4000", "1")
    assert (exported["L"], exported["U"], exported["FLAG"]) == ("1.00", "3.40", "within")
    assert repeat_value.encode() not in content
    assert old.rows.get().cells["repeat_count"] == "0"


@pytest.mark.requirement("RES-016", "RES-018")
@pytest.mark.parametrize("observation", [1, 2])
def test_release_requires_a_reason_and_correction_follows_the_selection(team, observation):
    first = release_result(team.specimen, team.analyst, team.reviewer)
    second = enter(team, first, "2.55", repeat=ask(team, first))
    selected = first if observation == 1 else second
    review = dict(
        actor=team.reviewer,
        request_id=team.specimen.test_requests.get().pk,
        expected_revision=second.revision,
        decision="release",
    )
    for bad in ({}, {"reason": "No choice"}, {"reported_id": -1, "reason": "Unknown"}):
        with pytest.raises(ValidationError, match="reported_id"):
            services.review_result(**review, **bad)
    with pytest.raises(ValidationError, match="reason"):
        services.review_result(**review, reported_id=selected.pk)
    assert not ResultReview.objects.filter(result=second).exists()
    saved = services.review_result(**review, reported_id=selected.pk, reason="Controls passed")
    assert saved.reported == selected and saved.reason == "Controls passed"
    correction = enter(team, second, "3.100")
    assert correction.observation == observation
    assert (correction.repeat_count, correction.revision) == (1, 3)
    with pytest.raises(ValidationError, match="reported_id"):
        services.review_result(
            **(review | {"expected_revision": 3}), reported_id=selected.pk, reason="Superseded"
        )
    third = enter(team, correction, "3.100", repeat=ask(team, correction))
    assert (third.observation, third.repeat_count) == (3, 2)


@pytest.mark.requirement("RES-011", "RES-012")
def test_reasons_permissions_audit_rollback_and_lock(team, monkeypatch):
    target = team.specimen.test_requests.get()
    with pytest.raises(ValidationError):
        services.request_repeat(
            actor=team.analyst, request_id=target.pk, expected_revision=0, category="qc"
        )
    first = release_result(team.specimen, team.analyst, team.reviewer)
    for actor in (team.reviewer, worker("analyst", "outside")):
        with pytest.raises(PermissionDenied):
            services.request_repeat(
                actor=actor, request_id=target.pk, expected_revision=1, category="qc"
            )
    for category, note in (
        ("invalid", "x"),
        ("sponsor", " "),
        ("other", ""),
        ("range", "x" * 501),
        ("qc", "\x00"),
    ):
        with pytest.raises(ValidationError):
            ask(team, first, category, note=note)

    before = StudyActivity.objects.get(study=team.study).revision
    record_event = services.record_event

    def fail(**kwargs):
        record_event(**kwargs)
        raise RuntimeError("No audit")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="No audit"):
            ask(team, first)
    assert not RepeatRequest.objects.exists()
    assert not AuditEvent.objects.filter(action="result.repeat_requested").exists()
    assert StudyActivity.objects.get(study=team.study).revision == before
    repeat = ask(team, first, "other", note="Example note")
    assert StudyActivity.objects.get(study=team.study).revision == before + 1
    event = AuditEvent.objects.get(action="result.repeat_requested")
    assert event.actor == team.analyst and event.after == {"repeat": repeat.pk} and not event.reason
    with pytest.raises(DatabaseError), transaction.atomic():
        RepeatRequest.objects.update(note="Edited")
    with pytest.raises(DatabaseError), transaction.atomic():
        RepeatRequest.objects.all().delete()
    with pytest.raises(ValidationError):
        ask(team, first)
    second = enter(team, first, "3.40", repeat=repeat)
    lock(team)
    with pytest.raises(StudyLocked):
        ask(team, second)


@pytest.mark.django_db
@pytest.mark.requirement("RES-008")
def test_choice_excludes_siblings_holds_returns_and_every_entrant(client):
    group = make_grouped_team()
    target = group.coded
    sibling = release_result(group.numeric, group.analyst, group.reviewer)

    def record(actor, revision, qc="pass"):
        request = dict(actor=actor, request_id=target.pk, expected_revision=revision)
        repeat = (
            services.request_repeat(**request, category="instrument", note="Private note")
            if revision
            else None
        )
        return services.submit_result(
            **request, value="007", reason="Check", qc=qc, repeat_id=repeat and repeat.pk
        )

    held = record(group.supervisor, 0, "hold")
    returned = record(group.analyst, 1)
    services.review_result(
        actor=group.reviewer,
        request_id=target.pk,
        expected_revision=2,
        decision="return",
        reason="Recheck",
    )
    last = record(group.analyst, 2)
    review = dict(
        request_id=target.pk, expected_revision=3, decision="release", reason="Final reading"
    )
    for actor in (group.supervisor, group.analyst):
        with pytest.raises(PermissionDenied):
            services.review_result(actor=actor, reported_id=last.pk, **review)
    for invalid in (sibling, held, returned):
        with pytest.raises(ValidationError):
            services.review_result(actor=group.reviewer, reported_id=invalid.pk, **review)
        with pytest.raises(DatabaseError, match="current observation"), transaction.atomic():
            ResultReview.objects.create(
                result=last,
                reviewer=group.reviewer,
                reported=invalid,
                decision="release",
                reason="Invalid choice",
            )
    client.force_login(group.reviewer)
    page = client.get(url(target, "review"), HTTP_X_VR_FORM="1")
    assert [key for key, label in page.context["form"].fields["reported_id"].choices] == [
        "",
        str(last.pk),
    ]
    services.review_result(actor=group.reviewer, reported_id=last.pk, **review)
    assert b"Private note" in main(client.get(url(target)))
    assert b"007" in main(client.get(url(target)))
    masking_decisions(group)(code="MX2")
    hidden = main(client.get(url(target)))
    assert b"Private note" not in hidden and b"Final reading" not in hidden and b"007" not in hidden
    client.force_login(group.analyst)
    assert client.get(url(target, "repeat")).status_code == 403
    with pytest.raises(PermissionDenied):
        services.request_repeat(
            actor=group.analyst, request_id=target.pk, expected_revision=3, category="qc"
        )


def test_repeat_invalidates_review_and_legacy_forms(team, client):
    target = team.specimen.test_requests.get()
    first = services.submit_result(
        actor=team.analyst, request_id=target.pk, expected_revision=0, value="3.40", qc="pass"
    )
    client.force_login(team.reviewer)
    release = proof(client, target, "review")
    repeat = ask(team, first)
    response = client.post(url(target, "review"), {**release, "decision": "release"})
    assert b"Changes not saved" in response.content and not ResultReview.objects.exists()
    client.force_login(team.analyst)
    response = client.post(
        reverse("result-entry", args=[team.specimen.pk]),
        {"expected_revision": 1, "value": "2.5", "qc": "pass", "reason": "Old correction"},
    )
    assert b"Changes not saved" in response.content and target.results().count() == 1
    assert enter(team, first, "3.40", repeat=repeat).observation == 2


def test_reads_follow_the_displayed_measurement_and_repeat_note(team, client):
    target = team.specimen.test_requests.get()
    first = release_result(team.specimen, team.analyst, team.reviewer)
    repeat = ask(team, first, "other", note="Repeat note")
    client.force_login(team.analyst)
    entry = client.get(url(target, "entry"))
    assert reads(entry).filter(object_type="results.repeatrequest", object_id=repeat.pk).exists()
    second = enter(team, first, "3.39", repeat=repeat)
    services.review_result(
        actor=team.reviewer,
        request_id=target.pk,
        expected_revision=2,
        decision="release",
        reported_id=first.pk,
        reason="Original reading confirmed",
    )

    def read_results(action):
        response = client.get(url(target, action))
        return set(
            reads(response).filter(object_type="results.result").values_list("object_id", flat=True)
        )

    for action in ("detail", "entry", "repeat"):
        assert read_results(action) == {str(first.pk), str(second.pk)}

    third = enter(team, second, "3.410")
    client.force_login(team.reviewer)
    assert read_results("review") == {str(r.pk) for r in (first, second, third)}
    masking_decisions(team)()
    assert not read_results("detail")
    assert not reads(client.get(url(target, "review"))).exists()
