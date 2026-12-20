"""Compare only numeric observations, using the original collection calendar."""

from collections import defaultdict

from django.db.models import Case, F, OuterRef, Q, Subquery, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _

from studies.models import ResultFormat
from studies.ranges import current_alert_limits, current_ranges

from .models import Decision, RangeIndicator, Result


def index_ranges(study_id, requests):
    """Read each schedule once, even for repeated tests in an import."""
    codes = {
        row.requirement.test_code
        for row in requests
        if row.requirement.result_format == ResultFormat.NUMERIC
    }

    def index(schedule):
        by_test = defaultdict(list)
        for version in schedule.filter(test_code__in=codes).order_by("-effective_on"):
            by_test[version.test_code, version.unit].append(version)
        return by_test

    return index(current_ranges(study_id)), index(current_alert_limits(study_id))


def applicable(request, versions):
    requirement = request.requirement
    if requirement.result_format != ResultFormat.NUMERIC:
        return None, None, None
    specimen = request.specimen
    shipment = getattr(specimen.visit, "shipment", None)
    day = (shipment and shipment.collection_date) or timezone.localdate(specimen.received_at)

    def select(schedule):
        candidates = schedule[requirement.test_code, requirement.unit]
        return next((r for r in candidates if r.effective_on <= day), None)

    references, alerts = versions
    return day, select(references), select(alerts)


def for_entry(request, study_id):
    return applicable(request, index_ranges(study_id, [request]))


def compare(number, version):
    if version is None:
        return RangeIndicator.NONE
    if version.lower is not None and number < version.lower:
        return RangeIndicator.LOW
    if version.upper is not None and number > version.upper:
        return RangeIndicator.HIGH
    return RangeIndicator.WITHIN


def limits(version):
    if version is None:
        return RangeIndicator.NONE.label
    lower, upper = version.lower_text, version.upper_text
    if not upper:
        text = f"≥ {lower}"
    elif not lower:
        text = f"≤ {upper}"
    else:
        text = f"{lower} – {upper}"
    return _("%(limits)s %(unit)s (version %(version)s)") % {
        "limits": text,
        "unit": version.unit,
        "version": version.version,
    }


def with_indicators(requests):
    """Worklist only. Never return numbers or expose either signal on a masked row.

    A correction may move a start date, bringing a different version into force
    or leaving no applicable limits. A new schedule alone is not a correction.
    """
    applicable_versions = (
        current_ranges(OuterRef("specimen__visit__participant__study_id"))
        .filter(
            # Replay the schedule known at submission, including corrections.
            # A subsequently entered ordinary start date cannot cause a warning.
            Q(recorded_at__lte=OuterRef("entered_at")) | Q(replaces__isnull=False),
            test_code=OuterRef("test_code"),
            unit=OuterRef("unit"),
            effective_on__lte=OuterRef("range_on"),
        )
        .order_by("-effective_on")
        .annotate(
            indicator=Case(
                When(lower__gt=OuterRef("number"), then=Value(RangeIndicator.LOW)),
                When(upper__lt=OuterRef("number"), then=Value(RangeIndicator.HIGH)),
                default=Value(RangeIndicator.WITHIN),
            )
        )
    )
    latest = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"), test_code=OuterRef("requirement__test_code")
    ).order_by("-revision")
    # Compare the chosen measurement with its original limits and entry date.
    # The release decision itself belongs to the newest request revision.
    checked = (
        Result.objects.filter(pk=OuterRef("selected"))
        .alias(
            corrected=Subquery(applicable_versions.values("replaces_id")[:1]),
            now_indicator=Coalesce(
                Subquery(applicable_versions.values("indicator")[:1]), Value(RangeIndicator.NONE)
            ),
        )
        .annotate(
            needs_review=Case(
                When(
                    Q(reference_range__replacement__isnull=False) | Q(corrected__isnull=False),
                    range_on__isnull=False,
                    then=~Q(range_indicator=F("now_indicator")),
                ),
                default=False,
            )
        )
    )
    latest = latest.annotate(
        selected=Coalesce("review__reported_id", "pk"),
        selected_indicator=Coalesce("review__reported__range_indicator", "range_indicator"),
        review_flag=Case(
            When(
                review__decision=Decision.RELEASE,
                repeat__isnull=True,
                then=Subquery(checked.values("needs_review")[:1]),
            ),
            default=False,
        ),
    )
    return requests.annotate(
        indicator=Case(
            When(is_masked=False, then=Subquery(latest.values("selected_indicator")[:1]))
        ),
        range_review=Case(When(is_masked=False, then=Subquery(latest.values("review_flag")[:1]))),
    )
