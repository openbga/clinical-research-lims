"""Selection, immutable comparisons and visibility across all entry paths."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from results import services
from results.models import InstrumentAttempt, Result
from results.tests.factories import make_grouped_team, release_result
from results.tests.test_masking import masking_decisions
from results.tests.test_request_imports import CODED, NUMERIC, TEXT, confirm, preview
from specimens.models import Shipment
from studies.ranges import record_range


def limits(team, *, lower="1.00", upper="3.40", day=None, version=0, replaces=None):
    return record_range(
        actor=team.supervisor,
        study_id=team.study.pk,
        test_code="MX1",
        unit="AU",
        effective_on=day or timezone.localdate(team.specimen.received_at),
        source="laboratory",
        lower=None if lower is None else Decimal(lower),
        upper=None if upper is None else Decimal(upper),
        expected_version=version,
        replaces_id=replaces and replaces.pk,
        reason="Example limits",
    )


@pytest.mark.requirement("RNG-006", "RNG-007")
@pytest.mark.parametrize(
    "lower,upper,value,expected",
    [
        ("0", None, "-0.000000000001", "low"),
        ("-1.000", None, "-1", "within"),
        (None, "999999999999.999999999998", "999999999999.999999999999", "high"),
        ("0", "1.020", "1.02", "within"),
    ],
)
def test_exact_limits_and_receipt_fallback(team, client, lower, upper, value, expected):
    version = limits(team, lower=lower, upper=upper)
    limits(team, day=version.effective_on + timedelta(days=1), version=1)
    result = release_result(team.specimen, team.analyst, team.reviewer, value=value)
    assert result.reference_range == version
    assert result.range_indicator == expected
    assert result.range_on == timezone.localdate(team.specimen.received_at)
    client.force_login(team.analyst)
    page = client.get(reverse("result-detail", args=[team.specimen.pk]))
    assert b"Receipt date used" in main(page)
    assert result.get_range_indicator_display().encode() in main(page)


@pytest.mark.requirement("RNG-005")
def test_collection_date_wins_over_receipt_and_later_start(team):
    collected = team.specimen.received_at - timedelta(days=3)
    shipment = Shipment.objects.create(
        visit=team.visit,
        reference="EX-123",
        collected_at=collected,
        collection_timezone="Pacific/Kiritimati",
        dispatched_at=collected,
        declared_by=team.analyst,
    )
    original = limits(team, day=shipment.collection_date)
    limits(
        team, day=shipment.collection_date + timedelta(days=1), version=1, lower="10", upper=None
    )
    result = release_result(team.specimen, team.analyst, team.reviewer)
    assert result.range_on == shipment.collection_date
    assert result.reference_range == original and result.range_indicator == "within"


def main(page):
    # Help also lists the possible indicators, independently of the current record.
    return page.content.split(b"<main", 1)[1].split(b"</main>", 1)[0]


@pytest.mark.requirement("RES-007", "RNG-010")
def test_correction_flags_only_changed_releases_and_preserves_history(team, client):
    original = limits(team)
    released = release_result(team.specimen, team.analyst, team.reviewer)
    client.force_login(team.reviewer)

    def flagged():
        return b"Review corrected range" in main(client.get(reverse("result-list")))

    assert not flagged()
    same = limits(team, upper="4", replaces=original, version=1)
    assert not flagged()
    changed = limits(team, upper="3", replaces=same, version=2)
    assert flagged()
    released.refresh_from_db()
    assert released.reference_range == original and released.range_indicator == "within"
    amended = release_result(
        team.specimen, team.analyst, team.reviewer, reason="Apply corrected limits"
    )
    assert amended.reference_range == changed and amended.range_indicator == "high"
    assert not flagged()


@pytest.mark.requirement("RNG-010")
def test_later_schedule_cannot_trigger_a_correction_warning(team, client):
    day = timezone.localdate(team.specimen.received_at)
    original = limits(team, day=day - timedelta(days=10), upper="10")
    release_result(team.specimen, team.analyst, team.reviewer, value="8")
    limits(team, day=original.effective_on, upper="11", replaces=original, version=1)
    limits(team, day=day, upper="7", version=2)
    client.force_login(team.reviewer)
    [row] = client.get(reverse("result-list")).context["page_obj"]
    assert row.indicator == "within" and not row.range_review


@pytest.mark.requirement("RNG-011")
def test_date_correction_and_masking(team, client):
    original = limits(team)
    result = release_result(team.specimen, team.analyst, team.reviewer)
    limits(team, day=result.range_on + timedelta(days=1), version=1, replaces=original)
    client.force_login(team.analyst)
    page = client.get(reverse("result-list"))
    assert b"Within range" in main(page) and b"Review corrected range" in main(page)
    masking_decisions(team)()
    for url in (reverse("result-list"), reverse("result-detail", args=[team.specimen.pk])):
        page = client.get(url)
        assert b"Masked" in main(page) and b"Within range" not in main(page)
        assert b"Review corrected range" not in main(page)
        assert b"1.00" not in main(page) and b"3.40" not in main(page)
        if "page_obj" in page.context:
            [row] = page.context["page_obj"]
            assert row.indicator is None and row.range_review is None


@pytest.mark.requirement("RNG-008")
@pytest.mark.parametrize("correction", [False, True], ids=["first-range", "corrected-range"])
def test_manual_form_rejects_concurrent_range_change(team, correction):
    args = dict(actor=team.analyst, request_id=team.specimen.test_requests.get().pk)
    original = limits(team) if correction else None
    token = services.confirmation_token(**args, intent="entry")
    current = limits(team, upper="4", version=1 if correction else 0, replaces=original)
    entry = dict(value="3", qc="pass", expected_revision=0)
    with pytest.raises(ValidationError, match="changed"):
        services.submit_result(**args, **entry, token=token)
    assert not Result.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    fresh = services.confirmation_token(**args, intent="entry")
    result = services.submit_result(**args, **entry, token=fresh)
    assert result.reference_range == current and result.range_indicator == "within"


@pytest.mark.requirement("RNG-009")
@pytest.mark.parametrize("instrument", [True, False], ids=["instrument", "csv"])
@pytest.mark.parametrize("lower,expected", [("-1", "within"), ("0", "low")])
@pytest.mark.django_db
def test_import_previews_bind_numeric_range_only(instrument, lower, expected):
    group = make_grouped_team()
    original = limits(group)
    entries, token = preview(group, NUMERIC, TEXT, CODED, instrument=instrument)
    assert [r.range_indicator for r in entries] == ["low", "", ""]
    replacement = limits(group, lower=lower, version=1, replaces=original)
    with pytest.raises(ValidationError, match="changed after preview"):
        confirm(group, token, instrument)
    assert not Result.objects.exists()
    assert not InstrumentAttempt.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    entries, token = preview(group, NUMERIC, TEXT, CODED, instrument=instrument)
    assert [r.range_indicator for r in entries] == [expected, "", ""]
    confirm(group, token, instrument)
    number = Result.objects.get(test_code="MX1")
    assert number.reference_range == replacement and number.range_indicator == expected
    assert (
        Result.objects.filter(reference_range=None, range_on=None, range_indicator="").count() == 2
    )
