"""Publish, replace and retain limits for an exact study, test and unit."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse

from core.models import AccessKind, AccessRecord, AuditEvent
from studies import ranges
from studies.locking import StudyLocked
from studies.models import AlertLimit, ReferenceRange, Visit
from studies.tests.factories import make_visit

from .closeout_helpers import lock, sheet
from .test_visit_status import change


def limits(team, **changes):
    return {
        "actor": team.manager,
        "study_id": team.study.pk,
        "test_code": "MX1",
        "unit": "AU",
        "expected_version": 0,
        "effective_on": date(2026, 1, 1),
        "source": "laboratory",
        "lower": Decimal("-0.000000000001"),
        "upper": Decimal("999999999999.000000000001"),
        "reason": " First limits ",
        **changes,
    }


@pytest.mark.requirement("RNG-002")
def test_dated_versions_and_corrections_preserve_precision_and_audit(closeout_team):
    team = closeout_team
    first = ranges.record_range(**limits(team))
    second = ranges.record_range(
        **limits(
            team,
            lower=None,
            upper=Decimal("0.00"),
            effective_on=date(2026, 4, 1),
            expected_version=1,
        )
    )
    correction = ranges.record_range(
        **limits(
            team,
            actor=team.supervisor,
            expected_version=2,
            replaces_id=first.pk,
            effective_on=date(2025, 12, 31),
            upper=None,
            source="sponsor",
            reason="Fix date",
        )
    )
    assert [first.version, second.version, correction.version] == [1, 2, 3]
    assert list(ranges.current_ranges(team.study.pk).order_by("effective_on")) == [
        correction,
        second,
    ]
    first.refresh_from_db()
    assert first.lower_text == "-0.000000000001" and first.upper_text == "999999999999.000000000001"
    assert first.reason == "First limits" and first.effective_on == date(2026, 1, 1)
    assert first.replacement == correction
    second.refresh_from_db()
    assert second.lower_text == "" and second.upper_text == "0.00"
    assert correction.upper_text == "" and correction.reason == "Fix date"
    assert list(
        AuditEvent.objects.filter(action__startswith="study.range_").values_list(
            "action", "actor_id", "after"
        )
    ) == [
        ("study.range_recorded", team.manager.pk, {"range": first.pk}),
        ("study.range_recorded", team.manager.pk, {"range": second.pk}),
        ("study.range_corrected", team.supervisor.pk, {"range": correction.pk}),
    ]
    with pytest.raises(DatabaseError), transaction.atomic():
        ReferenceRange.objects.filter(pk=first.pk).update(reason="Change")
    with pytest.raises(DatabaseError), transaction.atomic():
        correction.delete()
    for changes in [
        dict(replaces_id=first.pk),
        dict(replaces_id=correction.pk, effective_on=second.effective_on),
        dict(test_code="MX2", replaces_id=correction.pk, expected_version=0),
    ]:
        with pytest.raises(ValidationError):
            ranges.record_range(**limits(team, **{"expected_version": 3, **changes}))


@pytest.mark.requirement("RNG-003")
def test_failed_correction_keeps_the_current_range(closeout_team, monkeypatch):
    team = closeout_team
    original = ranges.record_range(**limits(team))

    def fail(**kwargs):
        assert kwargs["action"] == "study.range_corrected"
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(ranges, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        ranges.record_range(
            **limits(
                team, replaces_id=original.pk, expected_version=1, lower=None, reason="Fix limit"
            )
        )
    assert ReferenceRange.objects.get() == original
    assert ranges.current_ranges(team.study.pk).get() == original
    assert not AuditEvent.objects.filter(action="study.range_corrected").exists()


@pytest.mark.parametrize(
    "invalid",
    [
        {"test_code": "MX3"},
        {"unit": "au"},
        {"reason": " "},
        {"source": "other"},
        {"lower": Decimal("1.0000000000001")},
        {"lower": Decimal("NaN")},
        {"lower": Decimal("2"), "upper": Decimal("1.999999999999")},
        {"lower": None, "upper": None},
    ],
)
def test_refuse_invalid_or_mismatched_limits(closeout_team, invalid):
    with pytest.raises(ValidationError):
        ranges.record_range(**limits(closeout_team, **invalid))
    assert not ReferenceRange.objects.exists()


@pytest.mark.parametrize(
    "record,model", [(ranges.record_range, ReferenceRange), (ranges.record_alert_limit, AlertLimit)]
)
def test_lock_and_audit_failure_leave_no_partial_change(closeout_team, monkeypatch, record, model):
    team = closeout_team
    change(team.manager, team.visit, Visit.Status.CANCELLED)
    token = sheet(team.manager, team.study).token

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ranges, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            record(**limits(team))
        assert not model.objects.exists()
        assert sheet(team.manager, team.study).token == token
    record(**limits(team))
    assert sheet(team.manager, team.study).token != token
    lock(team.manager, team.study)
    with pytest.raises(StudyLocked):
        record(**limits(team, test_code="MX2"))


@pytest.mark.parametrize(
    "page,route,record,model",
    [
        pytest.param(
            "study-ranges",
            "study-range-record",
            ranges.record_range,
            ReferenceRange,
            marks=pytest.mark.requirement("RNG-001"),
        ),
        ("study-alert-limits", "study-alert-limit-record", ranges.record_alert_limit, AlertLimit),
    ],
)
def test_pages_and_changes_require_current_assignment_and_manager_role(
    closeout_team, client, staff, page, route, record, model
):
    team = closeout_team
    overview = reverse(page, args=[team.study.pk])
    requirement = team.visit.requirements().get(test_code="MX1")
    action = reverse(route, args=[team.study.pk, requirement.pk])
    for actor, status in (
        (team.analyst, 403),
        (team.portal, 403),
        (staff("other", "supervisor"), 404),
    ):
        client.force_login(actor)
        assert client.get(overview).status_code == client.get(action).status_code == status
        assert client.post(action).status_code == status
        with pytest.raises(PermissionDenied):
            record(**limits(team, actor=actor))
    client.force_login(team.manager)
    foreign = make_visit(team.manager, code="OTHER").requirements().first()
    path = reverse(route, args=[team.study.pk, foreign.pk])
    assert client.post(path).status_code == 404
    assert not model.objects.exists()


def test_forms_keep_input_and_show_append_only_history(closeout_team, client):
    team = closeout_team
    client.force_login(team.supervisor)
    overview = reverse("study-ranges", args=[team.study.pk])
    detail = reverse("study-detail", args=[team.study.pk])
    requirement = team.visit.requirements().get(test_code="MX1")
    action = reverse("study-range-record", args=[team.study.pk, requirement.pk])
    assert overview in client.get(detail).content.decode()
    page = client.get(overview)
    assert action in page.content.decode() and b"No ranges recorded" in page.content
    assert AccessRecord.objects.filter(
        request_ref=page["X-Request-ID"], kind=AccessKind.HISTORY, object_id=str(team.study.pk)
    ).exists()
    form = client.get(action, headers={"X-VR-Form": "1"})
    assert b"data-vr-form-page" in form.content and b"data-vr-keep" not in form.content
    data = dict(
        expected_version=0,
        lower="1.2300",
        upper="1",
        source="laboratory",
        effective_on="2026-01-01",
        reason="Range rationale",
    )
    for invalid in ("1e3", "-999999999999.1234567890123"):
        error = client.post(action, {**data, "lower": invalid})
        assert "lower" in error.context["form"].errors
        assert invalid in error.content.decode()
    error = client.post(action, data)
    assert "upper" in error.context["form"].errors
    assert b"1.2300" in error.content and b"Range rationale" in error.content
    data["upper"] = ""
    assert client.post(action, data).url == overview
    assert b"Range rationale" not in client.get(detail).content
    first = ReferenceRange.objects.get()
    correction = reverse("study-range-correct", args=[team.study.pk, first.pk])
    assert b"1.2300" in client.get(correction).content
    assert b"The ranges changed" in client.post(action, data).content
    data.update(expected_version=1, lower="0.00", reason="Correction rationale")
    assert b"already starts" in client.post(action, data).content
    assert client.post(correction, data).url == overview
    stale = client.post(correction, data)
    assert b"The ranges changed" in stale.content and b"Correction rationale" in stale.content
    page = client.get(overview)
    assert correction not in page.content.decode()
    for text in (b"Replaced by version 2", b"Replaces version 1", b"1.2300", b"0.00"):
        assert text in page.content
    assert ReferenceRange.objects.count() == 2


@pytest.mark.parametrize(
    "record,route",
    [(ranges.record_range, "study-ranges"), (ranges.record_alert_limit, "study-alert-limits")],
)
def test_version_history_pages_have_bounded_queries(
    closeout_team, client, django_assert_max_num_queries, record, route
):
    team = closeout_team
    client.force_login(team.manager)
    for index in range(11):
        record(
            **limits(
                team, expected_version=index, effective_on=date(2026, 1, 1) + timedelta(days=index)
            )
        )
    with django_assert_max_num_queries(36):
        page = client.get(reverse(route, args=[team.study.pk]))
    assert page.context["history"].has_next()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "record,model,stale",
    [
        pytest.param(
            ranges.record_range,
            ReferenceRange,
            "ranges changed",
            marks=pytest.mark.requirement("RNG-004"),
        ),
        (ranges.record_alert_limit, AlertLimit, "alert limits changed"),
    ],
)
def test_only_one_concurrent_first_version_is_accepted(closeout_team, record, model, stale):
    team = closeout_team
    gate = Barrier(2)

    def write():
        try:
            gate.wait(timeout=10)
            record(**limits(team))
            return True
        except ValidationError as exc:
            assert stale in str(exc)
            return False
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        outcomes = [pool.submit(write) for _ in range(2)]
        assert sorted(f.result(timeout=15) for f in outcomes) == [False, True]
    assert model.objects.count() == 1


def test_alert_limits_have_separate_versions_and_immutable_history(closeout_team, client):
    team = closeout_team
    reference = ranges.record_range(**limits(team))
    first = ranges.record_alert_limit(**limits(team, lower=None, upper=Decimal("1.250")))
    assert first.version == reference.version == 1
    assert first.effective_on == reference.effective_on
    assert first.upper_text == "1.250"
    client.force_login(team.supervisor)
    path = reverse("study-alert-limits", args=[team.study.pk])
    correct = reverse("study-alert-limit-correct", args=[team.study.pk, first.pk])
    page = client.get(path)
    assert correct in page.content.decode()
    assert reference.upper_text not in page.content.decode()
    assert AccessRecord.objects.filter(
        request_ref=page["X-Request-ID"], kind=AccessKind.HISTORY, object_id=str(team.study.pk)
    ).exists()
    data = dict(
        expected_version=1,
        lower="",
        upper="2.500",
        source="sponsor",
        effective_on=first.effective_on.isoformat(),
        reason="Correct alert limit",
    )
    assert "reason" in client.post(correct, {**data, "reason": ""}).context["form"].errors
    assert client.post(correct, data).url == path
    assert b"The alert limits changed" in client.post(correct, data).content
    current = ranges.current_alert_limits(team.study.pk).get()
    assert current.version == 2 and current.replaces == first and current.upper_text == "2.500"
    assert ranges.current_ranges(team.study.pk).get() == reference
    assert list(
        AuditEvent.objects.filter(action__startswith="study.alert_limit_").values_list(
            "action", "actor_id", "after"
        )
    ) == [
        ("study.alert_limit_recorded", team.manager.pk, {"alert_limit": first.pk}),
        ("study.alert_limit_corrected", team.supervisor.pk, {"alert_limit": current.pk}),
    ]
    with pytest.raises(DatabaseError), transaction.atomic():
        AlertLimit.objects.filter(pk=first.pk).update(reason="Change")
    with pytest.raises(DatabaseError), transaction.atomic():
        current.delete()
