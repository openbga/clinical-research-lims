"""Each requested test on a specimen has its own immutable entries and decisions."""

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext, pgettext_lazy

from studies.models import validate_code
from studies.validators import MAX_DECIMALS, MAX_DIGITS, validate_export_text

MAX_QUALITATIVE = 100


class RangeIndicator(models.TextChoices):
    LOW = "low", pgettext_lazy("reference range", "Low")
    HIGH = "high", pgettext_lazy("reference range", "High")
    WITHIN = "within", pgettext_lazy("reference range", "Within range")
    NONE = "none", pgettext_lazy("reference range", "No range")


class Quality(models.TextChoices):
    PASS = "pass", pgettext_lazy("result QC disposition", "Passed")
    HOLD = "hold", pgettext_lazy("result QC disposition", "On hold")


class Decision(models.TextChoices):
    RELEASE = "release", pgettext_lazy("result review decision", "Release")
    RETURN = "return", pgettext_lazy("result review decision", "Return for correction")


class RepeatReason(models.TextChoices):
    QC = "qc", pgettext_lazy("repeat reason", "QC failure")
    INSTRUMENT = "instrument", pgettext_lazy("repeat reason", "Instrument fault")
    RANGE = "range", pgettext_lazy("repeat reason", "Outside the measuring range")
    SPECIMEN = "specimen", pgettext_lazy("repeat reason", "Specimen problem")
    SPONSOR = "sponsor", pgettext_lazy("repeat reason", "Sponsor request")
    OTHER = "other", pgettext_lazy("repeat reason", "Other")


class Disposition(models.TextChoices):
    CLOSE = "close", pgettext_lazy("test request", "Close without result")
    REOPEN = "reopen", pgettext_lazy("test request", "Reopen request")


class TestRequest(models.Model):
    """One published test on an expected specimen, including a line declared absent."""

    specimen = models.ForeignKey(
        "specimens.Specimen", on_delete=models.PROTECT, related_name="test_requests"
    )
    requirement = models.ForeignKey(
        "studies.Requirement", on_delete=models.PROTECT, related_name="test_requests"
    )

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("specimen", "requirement"), name="result_test_request")
        ]

    def results(self) -> models.QuerySet[Result]:
        """Use after an access check. The original code is unique in this specimen's plan."""
        return Result.objects.filter(
            specimen_id=self.specimen_id, test_code=self.requirement.test_code
        )


class Result(models.Model):
    """The recorded precision is part of the observation, including trailing zeroes."""

    specimen = models.ForeignKey(
        "specimens.Specimen", on_delete=models.PROTECT, related_name="results"
    )
    # Revisions still advance across the whole request. An amendment can return
    # to observation 1 even after several repeats.
    revision = models.PositiveIntegerField()
    observation = models.PositiveIntegerField(default=1, db_default=1)
    repeat_count = models.PositiveIntegerField(default=0, db_default=0)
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
    # A null date distinguishes pre-upgrade revisions from a recorded "No range".
    range_on = models.DateField(null=True, blank=True)
    reference_range = models.ForeignKey(
        "studies.ReferenceRange", on_delete=models.PROTECT, null=True, blank=True
    )
    alert_limit = models.ForeignKey(
        "studies.AlertLimit", on_delete=models.PROTECT, null=True, blank=True
    )
    is_alert = models.BooleanField(default=False, db_default=False)
    range_indicator = models.CharField(
        max_length=6, choices=RangeIndicator, blank=True, default="", db_default=""
    )
    qc = models.CharField(max_length=4, choices=Quality.choices)
    reason = models.CharField(max_length=500, blank=True)
    entered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    entered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("specimen", "test_code", "revision"), name="result_test_revision"
            ),
            models.CheckConstraint(
                condition=Q(
                    observation__gte=1,
                    observation__lte=models.F("repeat_count") + 1,
                    repeat_count__lt=models.F("revision"),
                ),
                name="result_observation_order",
            ),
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
            models.CheckConstraint(
                condition=(
                    Q(range_on__isnull=True, reference_range__isnull=True, range_indicator="")
                    | Q(number__isnull=False, range_on__isnull=False)
                    & (
                        Q(reference_range__isnull=True, range_indicator=RangeIndicator.NONE)
                        | Q(
                            reference_range__isnull=False,
                            range_indicator__in=[
                                RangeIndicator.LOW,
                                RangeIndicator.HIGH,
                                RangeIndicator.WITHIN,
                            ],
                        )
                    )
                ),
                name="result_range_snapshot",
            ),
            models.CheckConstraint(
                condition=Q(alert_limit__isnull=True, is_alert=False)
                | Q(alert_limit__isnull=False, number__isnull=False, range_on__isnull=False),
                name="result_alert_snapshot",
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
    def reported(self):
        """The exact measurement chosen at release, otherwise the entry itself."""
        review = getattr(self, "review", None)
        return review.reported if review and review.reported_id else self

    @property
    def observation_label(self):
        return _("Observation %(number)s · Revision %(revision)s · %(value)s") % {
            "number": self.observation,
            "revision": self.revision,
            "value": self.display_value,
        }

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


class RepeatRequest(models.Model):
    """Open while the triggering revision remains the latest on this request."""

    after = models.OneToOneField(Result, on_delete=models.PROTECT, related_name="repeat")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    requested_at = models.DateTimeField(auto_now_add=True)
    category = models.CharField(max_length=10, choices=RepeatReason)
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(category__in=RepeatReason.values)
                & (
                    ~Q(category__in=[RepeatReason.SPONSOR, RepeatReason.OTHER])
                    | Q(note__regex=r"\S")
                ),
                name="result_repeat_reason",
            )
        ]


class ResultReview(models.Model):
    """One decision by an independent reviewer, tied to one revision forever."""

    result = models.OneToOneField(Result, on_delete=models.PROTECT, related_name="review")
    reported = models.ForeignKey(
        Result, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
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
            ),
            models.CheckConstraint(
                condition=Q(reported__isnull=True)
                | Q(decision=Decision.RELEASE, reason__regex=r"\S"),
                name="result_reported_justification",
            ),
        ]


class RequestDisposition(models.Model):
    """A reasoned closure or reopening, tied to the latest revision if one exists."""

    request = models.ForeignKey(TestRequest, on_delete=models.PROTECT, related_name="dispositions")
    sequence = models.PositiveBigIntegerField()
    action = models.CharField(max_length=6, choices=Disposition.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)
    result = models.ForeignKey(
        Result, null=True, blank=True, on_delete=models.PROTECT, related_name="dispositions"
    )

    class Meta:
        default_permissions = ()
        ordering = ("sequence",)
        constraints = [
            models.UniqueConstraint(
                fields=("request", "sequence"), name="result_disposition_sequence"
            ),
            models.CheckConstraint(
                condition=Q(sequence__gt=0, action__in=Disposition.values, reason__regex=r"\S"),
                name="result_disposition_evidence",
            ),
        ]


class InstrumentStatus(models.TextChoices):
    ACCEPTED = "accepted", pgettext_lazy("instrument receipt", "Accepted")
    REJECTED = "rejected", pgettext_lazy("instrument receipt", "Rejected")
    WITHHELD = "withheld", pgettext_lazy("instrument receipt", "Withheld")

    @property
    def tone(self):
        return {self.ACCEPTED: "success", self.REJECTED: "danger", self.WITHHELD: "neutral"}[self]


class InstrumentReason(models.TextChoices):
    DUPLICATE = "duplicate", pgettext_lazy("instrument receipt", "Repeated barcode")
    UNAVAILABLE = "unavailable", pgettext_lazy("instrument receipt", "No specimen awaiting entry")
    PROTOCOL = "protocol", pgettext_lazy("instrument receipt", "Check the test code and unit")
    VALUE = "value", pgettext_lazy("instrument receipt", "Check the result value")
    QC = "qc", pgettext_lazy("instrument receipt", "Use pass or hold")
    REASON = "reason", pgettext_lazy("instrument receipt", "Check the reason for this result")


ATTEMPT_CHOICES = [
    (status.value, status.label)
    for status in (InstrumentStatus.ACCEPTED, InstrumentStatus.REJECTED)
]


class InstrumentAttempt(models.Model):
    """One complete, immutable receipt. The laboratory keeps the original source file."""

    study = models.ForeignKey("studies.Study", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    profile = models.CharField(max_length=16)
    source = models.CharField(max_length=16)
    run = models.PositiveIntegerField()
    attempt = models.PositiveSmallIntegerField()
    checksum = models.CharField(max_length=64)
    status = models.CharField(max_length=8, choices=ATTEMPT_CHOICES)
    line_count = models.PositiveSmallIntegerField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("study", "source", "run", "attempt"), name="instrument_attempt_key"
            ),
            models.UniqueConstraint(
                fields=("study", "source", "run"),
                condition=Q(status=InstrumentStatus.ACCEPTED),
                name="instrument_run_accepted_once",
            ),
            models.CheckConstraint(
                condition=Q(
                    profile="INS1",
                    source="SIM01",
                    run__range=(1, 999999999),
                    attempt__range=(1, 9999),
                    checksum__regex=r"^[0-9a-f]{64}$",
                    line_count__range=(1, 100),
                    status__in=(InstrumentStatus.ACCEPTED, InstrumentStatus.REJECTED),
                ),
                name="instrument_attempt_valid",
            ),
        ]


class InstrumentLine(models.Model):
    """No submitted identifiers, values or explanations survive a rejected attempt."""

    attempt = models.ForeignKey(InstrumentAttempt, on_delete=models.PROTECT, related_name="lines")
    line = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=8, choices=InstrumentStatus.choices)
    reason_code = models.CharField(max_length=16, blank=True, choices=InstrumentReason.choices)
    result = models.OneToOneField(
        Result, null=True, blank=True, on_delete=models.PROTECT, related_name="instrument_line"
    )

    class Meta:
        default_permissions = ()
        ordering = ("line",)
        constraints = [
            models.UniqueConstraint(fields=("attempt", "line"), name="instrument_attempt_line"),
            models.CheckConstraint(
                condition=Q(line__range=(2, 101))
                & (
                    Q(status=InstrumentStatus.ACCEPTED, result__isnull=False, reason_code="")
                    | Q(status=InstrumentStatus.WITHHELD, result__isnull=True, reason_code="")
                    | Q(
                        status=InstrumentStatus.REJECTED,
                        result__isnull=True,
                        reason_code__in=InstrumentReason.values,
                    )
                ),
                name="instrument_line_disposition",
            ),
        ]


class CorrectionAcknowledgement(models.Model):
    """The release the recipient saw, even when it reports an earlier observation."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    release = models.ForeignKey(Result, on_delete=models.PROTECT)
    seen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=("user", "release"), name="result_seen_once")]


class NotificationChannel(models.TextChoices):
    TELEPHONE = "telephone", gettext_lazy("Telephone")
    FAX = "fax", gettext_lazy("Fax")
    SECURE = "secure", gettext_lazy("Secure message")
    PERSON = "person", gettext_lazy("In person")


class AlertNotification(models.Model):
    """One decision or correction on a submitted measurement. Values stay on Result."""

    result = models.ForeignKey(Result, on_delete=models.PROTECT, related_name="alert_notifications")
    site = models.ForeignKey("clients.ClientSite", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    recorded_at = models.DateTimeField(auto_now_add=True)
    contact = models.ForeignKey(
        "clients.ClientContact", on_delete=models.PROTECT, null=True, blank=True
    )
    contact_name = models.CharField(max_length=160, blank=True)
    contact_role = models.CharField(max_length=80, blank=True)
    channel = models.CharField(max_length=10, choices=NotificationChannel, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    read_back = models.BooleanField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    correction_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=("result", "version"), name="alert_notification_version"
            ),
            models.CheckConstraint(
                condition=Q(version=1, correction_reason="")
                | Q(version__gt=1) & ~Q(correction_reason=""),
                name="alert_correction_reason",
            ),
            models.CheckConstraint(
                condition=Q(
                    notified_at__isnull=True,
                    channel="",
                    read_back__isnull=True,
                    contact__isnull=True,
                    contact_name="",
                    contact_role="",
                )
                & ~Q(reason="")
                | Q(
                    notified_at__isnull=False,
                    channel__in=NotificationChannel.values,
                    read_back__isnull=False,
                    reason="",
                )
                & (
                    Q(contact__isnull=False, contact_role="") & ~Q(contact_name="")
                    | Q(contact__isnull=True, contact_name="") & ~Q(contact_role="")
                ),
                name="alert_notification_evidence",
            ),
        ]


class SiteReport(models.Model):
    """One issue to a named recipient. The printable view reads the saved CSV."""

    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    participant = models.ForeignKey("studies.Participant", on_delete=models.PROTECT)
    # A cumulative report covers the participant rather than a particular visit.
    visit = models.ForeignKey("studies.Visit", null=True, on_delete=models.PROTECT)
    issued_at = models.DateTimeField()
    content = models.BinaryField()
    sha256 = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()


class SiteReportLine(models.Model):
    """The release identifies the review and, for repeats, its selected observation."""

    report = models.ForeignKey(SiteReport, related_name="lines", on_delete=models.PROTECT)
    request = models.ForeignKey(TestRequest, on_delete=models.PROTECT)
    release = models.ForeignKey(Result, on_delete=models.PROTECT)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("report", "request"), name="site_report_request")
        ]
