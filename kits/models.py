"""Laboratory stock, independent of any study or site."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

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
