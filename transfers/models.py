"""Frozen sponsor specifications, transfer rows and acknowledgments.

These tables share the frame's PostgreSQL append-only rule. A transfer's state
comes from its latest event. Sending, voiding or rejecting never alters the file.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce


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
    PREPARED = "prepared", "Prepared"
    SENT = "sent", "Awaiting response"
    ACCEPTED = "accepted", "Accepted"
    REJECTED = "rejected", "Rejected"
    VOID = "void", "Voided"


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


class TransferRow(models.Model):
    transfer = models.ForeignKey(Transfer, on_delete=models.PROTECT, related_name="rows")
    result = models.ForeignKey("results.Result", on_delete=models.PROTECT)
    ordinal = models.PositiveIntegerField()
    cells = models.JSONField()
    # Last sent row for this specimen, whether acknowledged or still awaiting an answer.
    previous = models.ForeignKey("self", on_delete=models.PROTECT, null=True)

    class Meta:
        default_permissions = ()
        ordering = ("ordinal",)
        constraints = [
            models.UniqueConstraint(fields=("transfer", "result"), name="transfer_unique_result"),
            models.UniqueConstraint(fields=("transfer", "ordinal"), name="transfer_unique_row"),
        ]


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
            return "Prior delivery recorded"
        return "Handoff recorded" if self.action == State.SENT else self.get_action_display()
