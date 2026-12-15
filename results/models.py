"""One protocol test per expected specimen. Entries and decisions are separate, immutable facts."""

from django.conf import settings
from django.db import models
from django.db.models import Q

MAX_DECIMALS = 12
MAX_DIGITS = 24


class Quality(models.TextChoices):
    PASS = "pass", "Passed"
    HOLD = "hold", "On hold"


class Decision(models.TextChoices):
    RELEASE = "release", "Release"
    RETURN = "return", "Return for correction"


class Result(models.Model):
    """The recorded precision is part of the observation, including trailing zeroes."""

    specimen = models.ForeignKey(
        "specimens.Specimen", on_delete=models.PROTECT, related_name="results"
    )
    revision = models.PositiveIntegerField()
    test_code = models.CharField(max_length=100)
    number = models.DecimalField(max_digits=MAX_DIGITS, decimal_places=MAX_DECIMALS)
    decimal_places = models.PositiveSmallIntegerField()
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
            models.CheckConstraint(condition=Q(qc__in=Quality.values), name="result_valid_quality"),
            models.CheckConstraint(
                condition=Q(qc=Quality.PASS, revision=1) | ~Q(reason=""),
                name="result_reason_required",
            ),
        ]

    @property
    def value(self):
        return f"{self.number:.{self.decimal_places}f}"

    @property
    def history_title(self):
        qc = self.get_qc_display().lower()
        return f"Revision {self.revision} · {self.value} {self.unit} · QC {qc}"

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
