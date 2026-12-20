"""Site notifications and the laboratory's recorded responses, separate from consent records."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class WithdrawalNotice(models.Model):
    participant = models.ForeignKey(
        "studies.Participant", on_delete=models.PROTECT, related_name="withdrawal_notices"
    )
    withdrawn_on = models.DateField()
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)
        constraints = [
            models.UniqueConstraint(
                fields=("participant", "withdrawn_on"), name="withdrawal_participant_date"
            )
        ]


class WithdrawalResolution(models.Model):
    notice = models.OneToOneField(
        WithdrawalNotice, related_name="resolution", on_delete=models.PROTECT
    )
    instruction = models.OneToOneField(
        "specimens.DispositionInstruction",
        related_name="withdrawal_resolution",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    reason = models.CharField(max_length=500, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(instruction__isnull=False, reason="")
                | (Q(instruction__isnull=True) & ~Q(reason="")),
                name="withdrawal_instruction_or_reason",
            )
        ]
