"""One protocol test per expected specimen. Entries and decisions are separate, immutable facts."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import pgettext, pgettext_lazy

from studies.models import validate_code
from studies.validators import validate_export_text

MAX_DECIMALS = 12
MAX_DIGITS = 24
MAX_QUALITATIVE = 100


class Quality(models.TextChoices):
    PASS = "pass", pgettext_lazy("result QC disposition", "Passed")
    HOLD = "hold", pgettext_lazy("result QC disposition", "On hold")


class Decision(models.TextChoices):
    RELEASE = "release", pgettext_lazy("result review decision", "Release")
    RETURN = "return", pgettext_lazy("result review decision", "Return for correction")


class Result(models.Model):
    """The recorded precision is part of the observation, including trailing zeroes."""

    specimen = models.ForeignKey(
        "specimens.Specimen", on_delete=models.PROTECT, related_name="results"
    )
    revision = models.PositiveIntegerField()
    test_code = models.CharField(max_length=100)
    number = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=MAX_DECIMALS, null=True, blank=True
    )
    decimal_places = models.PositiveSmallIntegerField(null=True, blank=True)
    qualitative = models.CharField(
        max_length=MAX_QUALITATIVE,
        blank=True,
        default="",
        db_default="",
        validators=[validate_export_text],
    )
    code = models.CharField(
        max_length=40,
        blank=True,
        default="",
        db_default="",
        validators=[validate_code, validate_export_text],
    )
    unit = models.CharField(max_length=100, blank=True)
    qc = models.CharField(max_length=4, choices=Quality.choices)
    reason = models.CharField(max_length=500, blank=True)
    entered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    entered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("specimen", "revision"), name="result_revision"),
            models.CheckConstraint(condition=Q(revision__gte=1), name="result_positive_revision"),
            models.CheckConstraint(
                condition=Q(decimal_places__lte=MAX_DECIMALS), name="result_places_in_range"
            ),
            models.CheckConstraint(
                condition=(
                    Q(number__isnull=False, decimal_places__isnull=False, qualitative="", code="")
                    & ~Q(unit="")
                    | Q(number__isnull=True, decimal_places__isnull=True, unit="")
                    & (Q(code="") & ~Q(qualitative="") | Q(qualitative="") & ~Q(code=""))
                ),
                name="result_one_observation",
            ),
            models.CheckConstraint(condition=Q(qc__in=Quality.values), name="result_valid_quality"),
            models.CheckConstraint(
                condition=Q(qc=Quality.PASS, revision=1) | ~Q(reason=""),
                name="result_reason_required",
            ),
        ]

    @property
    def value(self):
        if self.number is None:
            return self.qualitative or self.code
        return f"{self.number:.{self.decimal_places}f}"

    @property
    def display_value(self):
        return f"{self.value} {self.unit}" if self.unit else self.value

    @property
    def history_title(self):
        return pgettext("result history", "Revision %(revision)s · %(value)s · QC %(qc)s") % {
            "revision": self.revision,
            "value": self.display_value,
            "qc": self.get_qc_display().lower(),
        }

    @property
    def released_at(self):
        review = getattr(self, "review", None)
        if review and review.decision == Decision.RELEASE:
            return review.reviewed_at
        return None


class ResultReview(models.Model):
    """One decision by an independent reviewer, tied to one revision forever."""

    result = models.OneToOneField(Result, on_delete=models.PROTECT, related_name="review")
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField(auto_now_add=True)
    decision = models.CharField(max_length=8, choices=Decision.choices)
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(decision=Decision.RELEASE)
                | (Q(decision=Decision.RETURN) & ~Q(reason="")),
                name="result_review_decision",
            )
        ]
