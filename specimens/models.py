"""A dispatch is the site's declaration. Receipt and subsequent custody are separate facts."""

from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper
from django.utils import timezone

validate_barcode = RegexValidator(
    r"\A[A-Za-z0-9][A-Za-z0-9._:/+-]*\Z",
    "Start with a letter or digit. Use A–Z, a–z, digits, dot, underscore, colon, /, + or -.",
)


class Shipment(models.Model):
    """One original manifest per visit. A courier reference can cover several visits."""

    visit = models.OneToOneField("studies.Visit", on_delete=models.PROTECT)
    reference = models.CharField(max_length=80)
    collected_at = models.DateTimeField(null=True, blank=True)
    # Capture the basis of the original calendar check even if the lab changes zones.
    collection_timezone = models.CharField(max_length=100, null=True, blank=True)
    dispatched_at = models.DateTimeField()
    declared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(collected_at__isnull=True, collection_timezone__isnull=True)
                    | (
                        Q(
                            collected_at__isnull=False,
                            collected_at__lte=F("dispatched_at"),
                            collection_timezone__isnull=False,
                        )
                        & ~Q(collection_timezone="")
                    )
                ),
                name="specimens_collection_before_dispatch",
            ),
        ]

    @property
    def collection_date(self):
        if self.collected_at:
            return timezone.localdate(self.collected_at, ZoneInfo(self.collection_timezone))
        return None

    @property
    def outside_window(self):
        day = self.collection_date
        if day is None:
            return None
        return not self.visit.window_from <= day <= self.visit.window_to


class Specimen(models.Model):
    """One line per protocol requirement, plus separately identified extras and aliquots.

    A missing barcode on a line means the site did not send the expected container. Never
    infer a dispatch from an extra arrival, or count child containers as protocol receipts.
    """

    class Status(models.TextChoices):
        DECLARED = "declared", "Awaiting receipt"
        NOT_SENT = "not_sent", "Not sent"
        MISSING = "missing", "Missing"
        ACCEPTED = "accepted", "Accepted"
        TIMING = "timing", "Timing hold"
        HELD = "held", "On hold"
        REJECTED = "rejected", "Rejected"
        ALIQUOT = "aliquot", "Aliquot"

    visit = models.ForeignKey("studies.Visit", on_delete=models.PROTECT, related_name="specimens")
    requirement = models.ForeignKey(
        "studies.Requirement", on_delete=models.PROTECT, null=True, blank=True
    )
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="aliquots", null=True, blank=True
    )
    barcode = models.CharField(max_length=80, null=True, blank=True, validators=[validate_barcode])
    specimen_type = models.CharField(max_length=120)
    status = models.CharField(max_length=12, choices=Status)
    received_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Upper("barcode"),
                name="specimens_barcode_unique",
                violation_error_message="Use another barcode. This one is unavailable.",
            ),
            models.UniqueConstraint(
                fields=("visit", "requirement"), name="specimens_one_line_per_requirement"
            ),
            models.CheckConstraint(
                condition=(
                    Q(barcode__isnull=True, status="not_sent")
                    | (~Q(status="not_sent") & Q(barcode__isnull=False) & ~Q(barcode=""))
                ),
                name="specimens_barcode_unless_not_sent",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        status__in=("declared", "missing", "not_sent"),
                        received_at__isnull=True,
                        requirement__isnull=False,
                        parent__isnull=True,
                    )
                    | Q(
                        status__in=("accepted", "timing"),
                        received_at__isnull=False,
                        requirement__isnull=False,
                        parent__isnull=True,
                    )
                    | Q(
                        status__in=("held", "rejected"),
                        received_at__isnull=False,
                        parent__isnull=True,
                    )
                    | Q(
                        status="aliquot",
                        received_at__isnull=False,
                        requirement__isnull=True,
                        parent__isnull=False,
                    )
                ),
                name="specimens_receipt_consistent",
            ),
        ]
        indexes = [models.Index(fields=["status", "visit"])]

    @property
    def identifier(self):
        return self.barcode or f"Line {self.pk}"

    @property
    def tone(self):
        return {
            self.Status.DECLARED: "progress",
            self.Status.NOT_SENT: "warning",
            self.Status.MISSING: "warning",
            self.Status.ACCEPTED: "success",
            self.Status.TIMING: "hold",
            self.Status.HELD: "hold",
            self.Status.REJECTED: "danger",
            self.Status.ALIQUOT: "info",
        }[self.status]

    @property
    def can_move(self):
        return self.status in (
            self.Status.ACCEPTED,
            self.Status.TIMING,
            self.Status.HELD,
            self.Status.ALIQUOT,
        )

    @property
    def can_receive(self):
        return self.status in (self.Status.DECLARED, self.Status.MISSING)

    def __str__(self):
        return self.identifier


ASSIGNMENT_REASONS = {
    "follow_up": "Follow up with the site",
    "review": "Review site reply",
    "handover": "Hand over responsibility",
    "reassign": "Correct assignment",
}


class Discrepancy(models.Model):
    """One site-facing question with a separate, staff-only finding and resolution."""

    class Kind(models.TextChoices):
        NOT_SENT = "not_sent", "Not sent"
        MISSING = "missing", "Missing on arrival"
        UNEXPECTED = "unexpected", "Unexpected arrival"
        UNSUITABLE = "unsuitable", "Unsuitable on arrival"
        WINDOW = "window", "Collection outside visit window"

    specimen = models.ForeignKey(Specimen, on_delete=models.PROTECT, related_name="discrepancies")
    kind = models.CharField(max_length=12, choices=Kind)
    question = models.CharField(max_length=240)
    finding = models.CharField(max_length=500)
    opened_at = models.DateTimeField(auto_now_add=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    answer = models.CharField(max_length=500, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    resolution = models.CharField(max_length=500, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["specimen"],
                condition=Q(resolved_at__isnull=True) & ~Q(kind="window"),
                name="specimens_one_open_receipt_query",
            ),
            models.UniqueConstraint(
                fields=["specimen"],
                condition=Q(kind="window"),
                name="specimens_one_window_query",
            ),
            models.CheckConstraint(
                condition=(
                    Q(answered_at__isnull=True, answered_by__isnull=True, answer="")
                    | (Q(answered_at__isnull=False, answered_by__isnull=False) & ~Q(answer=""))
                ),
                name="specimens_answer_attributed",
            ),
            models.CheckConstraint(
                condition=(
                    Q(resolved_at__isnull=True, resolved_by__isnull=True, resolution="")
                    | (Q(resolved_at__isnull=False, resolved_by__isnull=False) & ~Q(resolution=""))
                ),
                name="specimens_resolution_attributed",
            ),
        ]
        indexes = [models.Index(fields=["resolved_at", "opened_at"])]

    @property
    def tone(self):
        if self.resolved_at:
            return "success"
        return "info" if self.answered_at else "warning"

    @property
    def state_label(self):
        if self.resolved_at:
            return "Resolved"
        if self.answered_at:
            return "Site replied"
        return "Open"


class CustodyEvent(models.Model):
    """Append-only movements with the event time and the time it was recorded."""

    class Kind(models.TextChoices):
        DISPATCH = "dispatch", "Dispatch"
        RECEIPT = "receipt", "Receipt"
        TRANSFER = "transfer", "Custody transfer"
        ALIQUOT = "aliquot", "Aliquot recorded"

    specimen = models.ForeignKey(Specimen, on_delete=models.PROTECT, related_name="custody_events")
    kind = models.CharField(max_length=12, choices=Kind)
    occurred_at = models.DateTimeField()
    location = models.CharField(max_length=120)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("occurred_at", "pk")
