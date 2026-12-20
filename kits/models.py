"""Laboratory inventory and versioned kit contents for published visit plans."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from studies.models import validate_code


class Material(models.Model):
    code = models.CharField(_("Material code"), max_length=40, validators=[validate_code])
    description = models.CharField(_("Description"), max_length=160)
    unit = models.CharField(_("Unit"), max_length=32)
    storage = models.CharField(_("Storage condition"), max_length=100)
    expires = models.BooleanField(_("Requires an expiry date"), default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["code"], name="kit_material_code")]

    def __str__(self):
        return f"{self.code} · {self.description}"


class Lot(models.Model):
    class State(models.TextChoices):
        AVAILABLE = "available", _("Available")
        QUARANTINED = "quarantined", _("Quarantined")
        WITHDRAWN = "withdrawn", _("Withdrawn")

    material = models.ForeignKey(Material, related_name="lots", on_delete=models.PROTECT)
    number = models.CharField(_("Lot number"), max_length=64)
    expiry = models.DateField(_("Expiry date"), null=True, blank=True, db_index=True)
    quantity = models.DecimalField(
        _("On hand"), max_digits=16, decimal_places=3, validators=[MinValueValidator(Decimal(0))]
    )
    received = models.DateField(_("Date received"))
    reference = models.CharField(_("Supplier reference"), max_length=100)
    state = models.CharField(_("Lot status"), max_length=16, choices=State, default=State.AVAILABLE)
    state_reason = models.CharField(_("Status reason"), max_length=500, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["material", "number"], name="kit_lot_number"),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0), name="kit_stock_nonnegative"
            ),
            models.CheckConstraint(
                condition=models.Q(state="available")
                | (models.Q(state__in=["quarantined", "withdrawn"]) & ~models.Q(state_reason="")),
                name="kit_lot_disposition",
            ),
        ]

    def __str__(self):
        return f"{self.material.code} · {self.number}"

    def clean(self):
        if self.received and self.received > timezone.localdate():
            raise ValidationError({"received": _("The receipt date cannot be in the future.")})
        if self.material.expires and not self.expiry:
            raise ValidationError({"expiry": _("Enter the expiry date for this material.")})
        if not self.material.expires and self.expiry:
            raise ValidationError({"expiry": _("This material has no expiry date.")})

    def stock_status(self, today):
        # Keep the supervisor's decision visible even if the stock also expires or runs out.
        if not self.quantity:
            return _("Used up")
        if self.expiry and self.expiry <= today:
            return _("Expired")
        return None


class KitDefinition(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft", _("Draft")
        APPROVED = "approved", pgettext_lazy("kit status", "Approved")
        RETIRED = "retired", pgettext_lazy("kit status", "Retired")

    study = models.ForeignKey("studies.Study", on_delete=models.PROTECT)
    plan = models.ForeignKey("studies.VisitPlan", on_delete=models.PROTECT, related_name="kits")
    code = models.CharField(_("Kit code"), max_length=40, validators=[validate_code])
    version = models.PositiveIntegerField()
    agreement = models.CharField(_("Sponsor agreement reference"), max_length=120)
    state = models.CharField(max_length=10, choices=State, default=State.DRAFT)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                models.F("study"),
                models.functions.Upper("code"),
                models.F("version"),
                name="kit_study_version",
            ),
            models.UniqueConstraint(
                fields=["plan"], condition=models.Q(state="approved"), name="kit_approved_plan"
            ),
        ]


class KitLine(models.Model):
    """A null container denotes a supporting component. Lines keep the chosen unit."""

    definition = models.ForeignKey(KitDefinition, related_name="lines", on_delete=models.PROTECT)
    container = models.ForeignKey("studies.Requirement", null=True, on_delete=models.PROTECT)
    material = models.ForeignKey(Material, on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    description = models.CharField(max_length=160)
    unit = models.CharField(max_length=32)
    quantity = models.DecimalField(_("Quantity"), max_digits=16, decimal_places=3)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["definition", "container"], name="kit_one_line_per_container"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="kit_positive_quantity"
            ),
        ]


class KitBatch(models.Model):
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT)
    assembler = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    assembled_at = models.DateTimeField(auto_now_add=True)
    count = models.PositiveIntegerField()
    expiry = models.DateField(null=True)

    @property
    def status(self):
        if not hasattr(self, "review"):
            return _("Assembled")
        if not self.review.accepted:
            return _("Rejected · codes void")
        used = getattr(self, "used", None)
        if used is None:
            used = self.kits.filter(containers__specimen__isnull=False).exists()
        if used:
            return _("Checked · kits used")
        dispatched = getattr(self, "dispatched", None)
        if dispatched is None:
            dispatched = self.kits.filter(shipment_item__isnull=False).exists()
        if dispatched:
            return _("Checked · kits dispatched")
        return _("Checked · in stock")


class BatchLot(models.Model):
    """Every kit in the batch uses the same lot for this line."""

    batch = models.ForeignKey(KitBatch, related_name="components", on_delete=models.PROTECT)
    line = models.ForeignKey(KitLine, on_delete=models.PROTECT)
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT)
    number = models.CharField(max_length=64)
    expiry = models.DateField(null=True)

    @staticmethod
    def for_container(line_id):
        """Within a batch, supporting components apply to every container."""
        return models.Q(line_id=line_id) | models.Q(line__container_id=None)

    @property
    def changed(self):
        return self.lot.number != self.number or self.lot.expiry != self.expiry

    def blocks_check(self, today):
        return (
            self.changed
            or self.lot.state != Lot.State.AVAILABLE
            or (self.lot.expiry is not None and self.lot.expiry <= today)
        )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["batch", "line"], name="kit_batch_line"),
        ]


class BatchReview(models.Model):
    batch = models.OneToOneField(KitBatch, related_name="review", on_delete=models.PROTECT)
    reviewer = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    accepted = models.BooleanField()
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(accepted=True) | ~models.Q(reason=""),
                name="kit_rejection_reason",
            ),
        ]


class AssembledKit(models.Model):
    batch = models.ForeignKey(KitBatch, related_name="kits", on_delete=models.PROTECT)
    code = models.CharField(max_length=13, unique=True)

    class Meta:
        ordering = ["pk"]

    @property
    def status(self):
        used = getattr(self, "used", None)
        if used is None:
            used = self.containers.filter(specimen__isnull=False).exists()
        if used:
            return pgettext_lazy("kit status", "Used")
        if hasattr(self, "shipment_item"):
            return self.shipment_item.status
        if hasattr(self.batch, "review") and self.batch.review.accepted:
            return _("In stock")
        return self.batch.status


class ContainerCode(models.Model):
    kit = models.ForeignKey(AssembledKit, related_name="containers", on_delete=models.PROTECT)
    line = models.ForeignKey(KitLine, on_delete=models.PROTECT)
    code = models.CharField(max_length=13, unique=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["kit", "line"], name="kit_container_line"),
        ]


def kit_used():
    """A single linked container takes the entire kit out of stock."""
    return models.Exists(
        ContainerCode.objects.filter(kit_id=models.OuterRef("pk"), specimen__isnull=False)
    )


class CodeReservation(models.Model):
    """Database triggers claim this namespace for specimens and kits alike."""

    barcode = models.CharField(max_length=13, primary_key=True)


class Shipment(models.Model):
    """The destination is the site's address at dispatch, independent of directory edits."""

    study_site = models.ForeignKey("studies.StudySite", on_delete=models.PROTECT)
    reference = models.CharField(max_length=120)
    dispatched_at = models.DateTimeField(db_index=True)
    destination = models.TextField()
    sender = models.ForeignKey("accounts.User", related_name="+", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)


class ShipmentItem(models.Model):
    shipment = models.ForeignKey(Shipment, related_name="items", on_delete=models.PROTECT)
    kit = models.OneToOneField(AssembledKit, related_name="shipment_item", on_delete=models.PROTECT)

    class Meta:
        ordering = ["pk"]

    @property
    def status(self):
        if hasattr(self, "discard"):
            return pgettext_lazy("kit status", "Discarded")
        if not hasattr(self, "outcome"):
            return _("Sent")
        if self.outcome.state == ShipmentOutcome.State.RECEIVED:
            return _("At site")
        return self.outcome.get_state_display()


class ShipmentReceipt(models.Model):
    shipment = models.OneToOneField(Shipment, related_name="receipt", on_delete=models.PROTECT)
    received_on = models.DateField()
    confirmed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    confirmed_at = models.DateTimeField(auto_now_add=True)


class ShipmentOutcome(models.Model):
    class State(models.TextChoices):
        RECEIVED = "received", pgettext_lazy("kit condition", "Received")
        MISSING = "missing", pgettext_lazy("kit condition", "Missing")
        DAMAGED = "damaged", pgettext_lazy("kit condition", "Damaged")

    item = models.OneToOneField(ShipmentItem, related_name="outcome", on_delete=models.PROTECT)
    state = models.CharField(max_length=10, choices=State)
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state="received")
                | (models.Q(state__in=["missing", "damaged"]) & ~models.Q(note="")),
                name="kit_shipment_outcome",
            ),
        ]


class ShipmentResolution(models.Model):
    item = models.OneToOneField(ShipmentItem, related_name="resolution", on_delete=models.PROTECT)
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    resolved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~models.Q(reason=""), name="kit_shipment_resolution"),
        ]


class KitMinimum(models.Model):
    """The last entry for a site and version supersedes earlier entries."""

    study_site = models.ForeignKey("studies.StudySite", on_delete=models.PROTECT)
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~models.Q(reason=""), name="kit_minimum_reason")
        ]
        indexes = [
            models.Index(fields=["study_site", "definition", "-id"], name="kit_minimum_latest")
        ]


class KitDiscard(models.Model):
    class Kind(models.TextChoices):
        EXPIRED = "expired", _("Expired")
        DAMAGED = "damaged", pgettext_lazy("kit condition", "Damaged")
        OTHER = "other", _("Other")

    item = models.OneToOneField(ShipmentItem, related_name="discard", on_delete=models.PROTECT)
    kind = models.CharField(max_length=10, choices=Kind)
    reason = models.CharField(max_length=500)
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=["expired", "damaged", "other"]) & ~models.Q(reason=""),
                name="kit_discard_reason",
            ),
        ]


class ResupplyRequest(models.Model):
    study_site = models.ForeignKey("studies.StudySite", on_delete=models.PROTECT)
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    needed_by = models.DateField()
    note = models.CharField(max_length=500, blank=True)
    requested_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    requested_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gt=0), name="kit_resupply_quantity"
            ),
        ]


class ResupplyEvent(models.Model):
    class State(models.TextChoices):
        REQUESTED = "requested", pgettext_lazy("kit request status", "Requested")
        ACCEPTED = "accepted", pgettext_lazy("kit request status", "Accepted")
        SENT = "sent", pgettext_lazy("kit request status", "Sent")
        DECLINED = "declined", pgettext_lazy("kit request status", "Declined")
        CANCELLED = "cancelled", pgettext_lazy("kit request status", "Cancelled")

    order = models.ForeignKey(ResupplyRequest, related_name="events", on_delete=models.PROTECT)
    state = models.CharField(max_length=10, choices=State)
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500, blank=True)
    shipment = models.OneToOneField(Shipment, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["order", "state"], name="kit_resupply_transition"),
            models.UniqueConstraint(
                fields=["order"],
                condition=models.Q(state__in=["declined", "cancelled", "sent"]),
                name="kit_resupply_final",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(state="sent", shipment__isnull=False, reason="")
                    | (models.Q(state="declined", shipment__isnull=True) & ~models.Q(reason=""))
                    | models.Q(
                        state__in=["requested", "accepted", "cancelled"],
                        shipment__isnull=True,
                        reason="",
                    )
                ),
                name="kit_resupply_evidence",
            ),
        ]
