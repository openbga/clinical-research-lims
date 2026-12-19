"""Counts and elapsed times for one authorized study, within a single reading."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Aggregate, Count, DurationField, Exists, F, OuterRef, Q
from django.db.models.functions import Coalesce, TruncDate
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from results.models import Decision, Quality, Result
from specimens.models import Discrepancy, Specimen
from transfers.models import State, TransferRow

from .models import Visit


class Median(Aggregate):
    """PostgreSQL interpolates the two middle intervals and ignores null endpoints."""

    template = "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = DurationField()
    window_compatible = False


def _duration(interval, unit):
    if interval is None:
        return None
    return (Decimal(interval // timedelta(microseconds=1)) / unit).quantize(Decimal("0.01"))


HOUR = timedelta(hours=1) // timedelta(microseconds=1)
DAY = 24 * HOUR


def _grouped(rows, **measures):
    # Pool the actual observations for the total, including across unequal site sizes.
    by_site = {row["location"]: row for row in rows.values("location").annotate(**measures)}
    by_site[None] = rows.aggregate(**measures)
    return by_site


class Metrics:
    """Build the summary and its matching lists from the same scoped querysets.

    Dates refer to the event being counted, or the end of an interval. The primary
    container is counted once regardless of how many tests share it.
    """

    def __init__(self, study, date_from, date_to, today):
        self.today = today
        self.sites = dict(study.study_sites.values_list("site_id", "code"))
        self.sites[None] = _("Total")
        period = date_from, date_to
        visits = Visit.objects.filter(participant__study=study)
        self.visits = (
            visits.filter(scheduled_on__range=period)
            .annotate(location=F("participant__site_id"), happened=F("scheduled_on"))
            .order_by()
        )
        containers = Specimen.objects.filter(visit__in=visits, parent=None).annotate(
            location=F("visit__participant__site_id")
        )
        self.receipts = containers.filter(received_at__date__range=period).annotate(
            happened=F("received_at")
        )
        self.issues = Discrepancy.objects.filter(
            specimen__in=containers, opened_at__date__range=period
        ).annotate(location=F("specimen__visit__participant__site_id"), happened=F("opened_at"))
        self.unresolved = self.issues.filter(resolved_at=None).annotate(day=TruncDate("opened_at"))
        results = Result.objects.filter(specimen__in=containers).annotate(
            location=F("specimen__visit__participant__site_id")
        )
        # Only the first entry after a repeat request is a repeat. Subsequent
        # corrections retain a nonzero repeat_count and may select an older observation.
        repeat = Exists(
            Result.objects.filter(
                specimen_id=OuterRef("specimen_id"),
                test_code=OuterRef("test_code"),
                revision=OuterRef("revision") - 1,
                repeat__isnull=False,
            )
        )
        self.entries = (
            results.filter(entered_at__date__range=period)
            .annotate(happened=F("entered_at"))
            .alias(is_repeat=repeat)
        )
        self.reviews = results.filter(review__reviewed_at__date__range=period).annotate(
            happened=F("review__reviewed_at")
        )
        self.handoffs = (
            TransferRow.objects.filter(
                transfer__specification__study=study,
                transfer__events__action=State.SENT,
                result__in=results,
                result__review__decision=Decision.RELEASE,
            )
            .annotate(
                location=F("result__specimen__visit__participant__site_id"),
                sent=Coalesce("transfer__events__occurred_at", "transfer__events__recorded_at"),
            )
            .filter(sent__date__range=period)
            .order_by()
        )

        # Keep each predicate beside its source. Use it as a filtered count in
        # the summary and as a WHERE condition when opening that count.
        self.counts = {
            "due": (_("Due"), self.visits, Q()),
            "dispatched": (_("With dispatch"), self.visits, Q(shipment__isnull=False)),
            "missed": (
                pgettext("metric column", "Missed"),
                self.visits,
                Q(status=Visit.Status.MISSED),
            ),
            "cancelled": (
                pgettext("metric column", "Cancelled"),
                self.visits,
                Q(status=Visit.Status.CANCELLED),
            ),
            "received": (_("Received"), self.receipts, Q()),
            "missing": (
                _("Missing on arrival"),
                self.issues,
                Q(kind=Discrepancy.Kind.MISSING, specimen__status=Specimen.Status.MISSING),
            ),
            "unexpected": (
                pgettext("metric column", "Unexpected"),
                self.receipts,
                Q(requirement=None),
            ),
            "held": (
                _("Held"),
                self.receipts,
                Q(status__in=[Specimen.Status.HELD, Specimen.Status.TIMING, Specimen.Status.KIT]),
            ),
            "returned": (
                pgettext("metric column", "Returned"),
                self.reviews,
                Q(review__decision=Decision.RETURN),
            ),
            "qc_hold": (_("QC holds"), self.entries, Q(qc=Quality.HOLD)),
            "repeated": (_("Repeated"), self.entries, Q(is_repeat=True)),
            "corrected": (
                pgettext("metric column", "Corrected"),
                self.entries,
                Q(revision__gt=1, is_repeat=False),
            ),
            "open": (_("Open discrepancies"), self.issues, Q(resolved_at=None)),
        }
        for kind in Discrepancy.Kind:
            self.counts[f"opened_{kind}"] = (kind.label, self.issues, Q(kind=kind))

    def matches(self, key, site):
        """Project operational identifiers only. Never load result values or review notes."""
        if key.startswith("open_"):
            day = date.fromisoformat(key.removeprefix("open_"))
            label, rows = _("Open discrepancies"), self.unresolved.filter(day=day)
        else:
            label, source, condition = self.counts[key]
            rows = source.filter(condition)
        if site is not None:
            rows = rows.filter(location=site)
        if rows.model is Visit:
            fields = dict(
                target=F("pk"),
                identifier=F("plan__name"),
                timepoint=F("plan__timepoint"),
                participant_code=F("participant__code"),
            )
        else:
            prefix = "" if rows.model is Specimen else "specimen__"
            fields = dict(
                target=F(prefix + "pk"),
                identifier=F(prefix + "barcode"),
                participant_code=F(prefix + "visit__participant__code"),
            )
            if rows.model is Discrepancy:
                fields.update(issue_id=F("pk"), issue_kind=F("kind"))
        return label, rows.order_by("-happened", "-pk").values("location", "happened", **fields)

    def figures(self):
        """Key each column by site ID. None is the study total."""
        figures = {key: Counter() for key in self.counts}
        groups = defaultdict(dict)
        for key, (_label, source, condition) in self.counts.items():
            groups[source][key] = Count("pk", filter=condition)
        for source, counts in groups.items():
            for row in source.values("location").annotate(**counts):
                for key in counts:
                    figures[key][row["location"]] = row[key]
                    figures[key][None] += row[key]

        intervals = (
            (
                "collection_receipt",
                self.receipts,
                F("received_at") - F("visit__shipment__collected_at"),
            ),
            (
                "receipt_release",
                self.reviews.filter(review__decision=Decision.RELEASE),
                F("review__reviewed_at") - F("specimen__received_at"),
            ),
            ("release_handoff", self.handoffs, F("sent") - F("result__review__reviewed_at")),
        )
        for key, rows, interval in intervals:
            figures[key] = {}
            for site, row in _grouped(rows, elapsed=Median(interval)).items():
                figures[key][site] = _duration(row["elapsed"], HOUR)

        medians = {
            kind.value: Median(F("resolved_at") - F("opened_at"), filter=Q(kind=kind))
            for kind in Discrepancy.Kind
        }
        figures.update({f"days_{kind}": {} for kind in Discrepancy.Kind})
        for site, row in _grouped(self.issues, **medians).items():
            for kind in Discrepancy.Kind:
                figures[f"days_{kind}"][site] = _duration(row[kind], DAY)

        ages = defaultdict(Counter)
        for row in self.unresolved.values("location", "day").annotate(n=Count("pk")):
            ages[row["day"]][row["location"]] = row["n"]
            ages[row["day"]][None] += row["n"]
        for day in sorted(ages):
            figures[f"open_{day}"] = ages[day]
        return figures
