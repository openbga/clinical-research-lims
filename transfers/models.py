"""Frozen sponsor specifications, transfer rows and acknowledgments.

These tables share the frame's PostgreSQL append-only rule. A transfer's state
comes from its latest event. Sending, voiding or rejecting never alters the file.
"""

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models import F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from .layout import OPTIONAL_FIELDS


class Specification(models.Model):
    study = models.ForeignKey("studies.Study", on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    # Ordered [source, heading] pairs. The order of keys in a JSON object isn't stable.
    columns = models.JSONField()
    test_codes = models.JSONField()
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("study", "version"), name="transfer_spec_version"),
            models.CheckConstraint(condition=Q(version__gt=0), name="transfer_spec_positive"),
        ]

    @property
    def code_pairs(self):
        # A test code called "items" would shadow dict.items in a template.
        return sorted(self.test_codes.items())


class State(models.TextChoices):
    PREPARED = "prepared", gettext_lazy("Prepared")
    SENT = "sent", gettext_lazy("Awaiting response")
    ACCEPTED = "accepted", gettext_lazy("Accepted")
    REJECTED = "rejected", gettext_lazy("Rejected")
    VOID = "void", gettext_lazy("Voided")


TONES = {
    State.PREPARED: "info",
    State.SENT: "progress",
    State.ACCEPTED: "success",
    State.REJECTED: "warning",
    State.VOID: "neutral",
}


class TransferQuerySet(models.QuerySet):
    def with_state(self):
        latest = Event.objects.filter(transfer_id=OuterRef("pk")).order_by("-pk")
        return self.annotate(
            state=Coalesce(Subquery(latest.values("action")[:1]), Value(State.PREPARED))
        )


class Transfer(models.Model):
    specification = models.ForeignKey(Specification, on_delete=models.PROTECT)
    checksum = models.CharField(max_length=64)
    prepared_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    prepared_at = models.DateTimeField(auto_now_add=True)

    objects = TransferQuerySet.as_manager()

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)

    def __str__(self):
        return f"TR-{self.pk:06d}"

    @property
    def label(self):
        return State(self.state).label

    @property
    def tone(self):
        return TONES[self.state]

    @property
    def delivered(self):
        return self.state in (State.SENT, State.ACCEPTED, State.REJECTED)


class TransferRow(models.Model):
    transfer = models.ForeignKey(Transfer, on_delete=models.PROTECT, related_name="rows")
    result = models.ForeignKey("results.Result", on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()
    cells = models.JSONField()
    # Last sent row for this specimen and local test code, regardless of response.
    previous = models.ForeignKey("self", on_delete=models.PROTECT, null=True)

    class Meta:
        default_permissions = ()
        ordering = ("ordinal",)
        constraints = [
            models.UniqueConstraint(fields=("transfer", "result"), name="transfer_unique_result"),
            models.UniqueConstraint(fields=("transfer", "ordinal"), name="transfer_unique_row"),
        ]

    @property
    def delivery_label(self):
        change = self.cells.get("change", "")
        return DELIVERY_LABELS.get(change, change.title())

    @property
    def has_range_columns(self):
        return not self.cells.keys().isdisjoint(OPTIONAL_FIELDS)


DELIVERY_LABELS = {
    "NEW": pgettext_lazy("sponsor delivery type", "New"),
    "REISSUE": gettext_lazy("Reissue"),
    "CORRECTION": gettext_lazy("Correction"),
}


class Event(models.Model):
    transfer = models.ForeignKey(Transfer, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    # Only the exception for an earlier external delivery has a separate event time.
    occurred_at = models.DateTimeField(null=True, blank=True)
    action = models.CharField(
        max_length=12, choices=[pair for pair in State.choices if pair[0] != State.PREPARED]
    )
    reference = models.CharField(max_length=120, blank=True)
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("transfer",),
                condition=Q(action__in=(State.SENT, State.VOID)),
                name="transfer_single_handoff_or_void",
            ),
            models.UniqueConstraint(
                fields=("transfer",),
                condition=Q(action__in=(State.ACCEPTED, State.REJECTED)),
                name="transfer_single_response",
            ),
            models.CheckConstraint(
                condition=Q(action=State.VOID)
                | (Q(action__in=(State.SENT, State.ACCEPTED, State.REJECTED)) & ~Q(reference="")),
                name="transfer_action_reference",
            ),
            models.CheckConstraint(
                condition=~Q(action__in=(State.REJECTED, State.VOID)) | ~Q(reason=""),
                name="transfer_reason_required",
            ),
            models.CheckConstraint(
                condition=Q(occurred_at__isnull=True)
                | (Q(action=State.SENT, occurred_at__lte=F("recorded_at")) & ~Q(reason="")),
                name="transfer_prior_delivery_time",
            ),
        ]

    @property
    def label(self):
        if self.occurred_at:
            return _("Prior delivery recorded")
        return _("Handoff recorded") if self.action == State.SENT else self.get_action_display()


class Acknowledgement(models.Model):
    """One comparison per distinct file. Counts partition the union of release IDs."""

    transfer = models.ForeignKey(
        Transfer, on_delete=models.PROTECT, related_name="acknowledgements"
    )
    checksum = models.CharField(max_length=64)
    # Only an EDC1 reply has a receipt number. The original three-column CSV has none.
    edc_receipt = models.PositiveIntegerField(null=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    compared_at = models.DateTimeField(auto_now_add=True)
    lines = models.PositiveIntegerField()
    accepted = models.PositiveIntegerField()
    rejected = models.PositiveIntegerField()
    missing = models.PositiveIntegerField()
    duplicates = models.PositiveIntegerField()
    unknown = models.PositiveIntegerField()

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("transfer", "checksum"), name="transfer_unique_acknowledgement"
            ),
            models.UniqueConstraint(
                fields=("transfer", "edc_receipt"),
                condition=Q(edc_receipt__isnull=False),
                name="transfer_unique_edc_receipt",
            ),
            models.CheckConstraint(
                condition=Q(edc_receipt__range=(1, 999_999_999)),
                name="transfer_edc_receipt_range",
            ),
            models.CheckConstraint(
                condition=Q(lines__gt=0)
                & Q(lines__gte=F("accepted") + F("rejected") + 2 * F("duplicates") + F("unknown")),
                name="transfer_acknowledgement_lines",
            ),
        ]

    def __str__(self):
        return f"ACK-{self.pk:06d}"

    @property
    def complete(self):
        return not (self.missing or self.duplicates or self.unknown)

    @property
    def outstanding(self):
        return (not self.complete or self.rejected > 0) and not hasattr(self, "review")

    @property
    def label(self):
        if self.outstanding:
            return _("Needs review")
        return _("Reviewed") if hasattr(self, "review") else _("No findings")


class FindingKind(models.TextChoices):
    MISSING = "missing", gettext_lazy("Missing")
    UNKNOWN = "unknown", gettext_lazy("Unknown release")
    DUPLICATE = "duplicate", gettext_lazy("Duplicate")
    REJECTED = "rejected", gettext_lazy("Rejected")


class AcknowledgementFinding(models.Model):
    """One group per exception. Unknown release IDs never leave the parser."""

    acknowledgement = models.ForeignKey(
        Acknowledgement, on_delete=models.PROTECT, related_name="findings"
    )
    row = models.ForeignKey(TransferRow, on_delete=models.PROTECT, null=True)
    kind = models.CharField(max_length=10, choices=FindingKind)
    accepted_lines = ArrayField(models.PositiveIntegerField())
    rejected_lines = ArrayField(models.PositiveIntegerField())

    class Meta:
        default_permissions = ()
        ordering = ("pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("acknowledgement", "row"), name="transfer_unique_finding"
            ),
            models.CheckConstraint(
                condition=Q(kind=FindingKind.UNKNOWN, row__isnull=True)
                | Q(
                    kind__in=(FindingKind.MISSING, FindingKind.DUPLICATE, FindingKind.REJECTED),
                    row__isnull=False,
                ),
                name="transfer_finding_reference",
            ),
        ]

    @property
    def label(self):
        if len(self.accepted_lines) + len(self.rejected_lines) > 1:
            conflict = self.accepted_lines and self.rejected_lines
            label = _("Conflicting duplicate") if conflict else _("Duplicate")
            return label if self.row_id else _("Unknown release · %(label)s") % {"label": label}
        return self.get_kind_display()


class AcknowledgementReview(models.Model):
    acknowledgement = models.OneToOneField(
        Acknowledgement, on_delete=models.PROTECT, related_name="review"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="transfer_acknowledgement_reason")
        ]
