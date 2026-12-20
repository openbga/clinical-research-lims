"""A laboratory's study schedule and the visits planned for coded participants.

The laboratory never stores the key linking a participant code to a person. A visit points to
one plan in a published protocol. Amendments make a new plan, leaving earlier visits and their
specimen requirements in place.
"""

from datetime import timedelta

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper
from django.utils.translation import gettext_lazy as _

from .validators import MAX_DECIMALS, MAX_DIGITS, validate_export_text

validate_code = RegexValidator(
    r"\A[^\W_][\w./-]*\Z",
    _(
        "Use letters, numbers, periods, hyphens, slashes or underscores. "
        "Start with a letter or digit."
    ),
)


class Study(models.Model):
    code = models.CharField(_("study code"), max_length=40, validators=[validate_code])
    title = models.CharField(_("study title"), max_length=160)
    sponsor = models.CharField(max_length=160)
    sites = models.ManyToManyField(
        "clients.ClientSite", through="StudySite", related_name="studies"
    )

    class Meta:
        ordering = ["code", "pk"]
        verbose_name_plural = "studies"
        constraints = [
            models.UniqueConstraint(
                Upper("code"),
                name="study_code",
                violation_error_message=_("This study code is already in use."),
            )
        ]

    def __str__(self):
        return self.code

    def current_protocol(self):
        return self.protocols.filter(published_at__isnull=False).order_by("-number").first()

    @property
    def uses_lab_kits(self):
        return LabKitUse.objects.filter(study_id=self.pk).exists()


class LabKitUse(models.Model):
    """A single activation, separate from the study's immutable identity."""

    study = models.OneToOneField(Study, primary_key=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(condition=~Q(reason=""), name="study_lab_kit_reason"),
        ]


class StudyActivity(models.Model):
    """Invalidate a closeout confirmation on any study write, even with equal counts."""

    study = models.OneToOneField(Study, primary_key=True, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        default_permissions = ()


class StudyCloseout(models.Model):
    """The newest decision determines the lock. Earlier decisions remain on file."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="closeouts")
    revision = models.PositiveBigIntegerField()
    locked = models.BooleanField()
    checklist = models.JSONField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)
    approval_reference = models.CharField(max_length=120, blank=True)

    class Meta:
        default_permissions = ()
        ordering = ("revision",)
        constraints = [
            models.UniqueConstraint(fields=("study", "revision"), name="study_closeout_revision"),
            models.CheckConstraint(
                condition=~Q(reason="")
                & (
                    Q(locked=True, approval_reference="")
                    | Q(locked=False) & ~Q(approval_reference="")
                ),
                name="study_closeout_evidence",
            ),
        ]


class ProtectedTest(models.Model):
    """A permanent study-wide selection across published versions of a local code."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="protected_tests")
    test_code = models.CharField(max_length=40, validators=[validate_code])
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(F("study"), Upper("test_code"), name="study_protected_test"),
            models.CheckConstraint(
                condition=~Q(reason="") & ~Q(test_code=""), name="study_protection_evidence"
            ),
        ]


class ResultAccessDecision(models.Model):
    """Only the latest decision for a person can grant access to a study's protected results."""

    study = models.ForeignKey(
        Study, on_delete=models.PROTECT, related_name="result_access_decisions"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    granted = models.BooleanField()
    # Grant markers are historical IDs. Removing a role must leave its membership ID here.
    member_revision = models.PositiveIntegerField(default=0)
    deactivation_id = models.PositiveBigIntegerField(default=0)
    role_memberships = ArrayField(models.PositiveBigIntegerField(), default=list, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("study", "user", "revision"), name="study_result_access_revision"
            ),
            models.CheckConstraint(
                condition=~Q(reason="")
                & Q(revision__gt=0)
                & (
                    Q(granted=True, role_memberships__len__gt=0) & ~Q(actor=F("user"))
                    | Q(
                        granted=False, role_memberships__len=0, member_revision=0, deactivation_id=0
                    )
                ),
                name="study_result_access_evidence",
            ),
        ]


class StudyMember(models.Model):
    """An assignment narrows a laboratory role. It never gives anyone a role."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["study", "user"],
                name="study_member",
                violation_error_message=_("This account already has a study assignment."),
            ),
        ]

    def __str__(self):
        return self.user.get_full_name() or self.user.username


class StudySite(models.Model):
    """The sponsor's stable site identifier, independent of the client directory's site code."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="study_sites")
    site = models.ForeignKey("clients.ClientSite", on_delete=models.PROTECT)
    code = models.CharField(_("study site code"), max_length=40, validators=[validate_code])
    is_active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["code", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["study", "site"],
                name="study_site",
                violation_error_message=_("This site is already linked to the study."),
            ),
            models.UniqueConstraint(
                F("study"),
                Upper("code"),
                name="study_site_code",
                violation_error_message=_("The study already uses this site code."),
            ),
        ]

    def __str__(self):
        return f"{self.code} · {self.site}"


class Protocol(models.Model):
    """The most recently published version schedules new visits. Only one draft per study."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="protocols")
    number = models.PositiveIntegerField()
    label = models.CharField(
        _("protocol version"), max_length=60, validators=[validate_export_text]
    )
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT
    )
    # Every change to the draft, including the schedule underneath it, advances this number.
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["study", "number"], name="study_protocol_number"),
            models.UniqueConstraint(
                F("study"),
                Upper("label"),
                name="study_protocol_label",
                violation_error_message=_("Use a different version label for each amendment."),
            ),
            models.UniqueConstraint(
                fields=["study"],
                condition=Q(published_at__isnull=True),
                name="study_single_draft",
                violation_error_message=_(
                    "Finish the existing draft before creating an amendment."
                ),
            ),
            models.CheckConstraint(
                condition=(Q(published_at__isnull=True) & Q(published_by__isnull=True))
                | (Q(published_at__isnull=False) & Q(published_by__isnull=False)),
                name="study_protocol_attribution",
            ),
        ]

    def __str__(self):
        return self.label


class VisitPlan(models.Model):
    protocol = models.ForeignKey(Protocol, on_delete=models.PROTECT, related_name="plans")
    name = models.CharField(_("visit name"), max_length=80, validators=[validate_export_text])
    timepoint = models.CharField(
        _("time point"), max_length=60, blank=True, validators=[validate_export_text]
    )
    day = models.IntegerField(
        _("study day"), validators=[MinValueValidator(-36500), MaxValueValidator(36500)]
    )
    early_days = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(3650)])
    late_days = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(3650)])

    class Meta:
        ordering = ["day", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(day=0),
                name="study_plan_no_day_zero",
                violation_error_message=_("Day 1 is the reference day. The day before is day −1."),
            ),
            models.UniqueConstraint(
                F("protocol"),
                Upper("name"),
                Upper("timepoint"),
                name="study_plan_name",
                violation_error_message=_("This visit and time point are already in the version."),
            ),
        ]

    def __str__(self):
        return f"{self.name} · {self.timepoint}" if self.timepoint else self.name

    def target_on(self, reference_on):
        # There is no day zero in the relative study-day convention.
        return reference_on + timedelta(days=self.day - 1 if self.day > 0 else self.day)


class ResultFormat(models.TextChoices):
    NUMERIC = "numeric", _("Numeric")
    QUALITATIVE = "qualitative", _("Qualitative")
    CODED = "coded", _("Coded")


class Requirement(models.Model):
    """One scheduled test. The first test also identifies its expected container."""

    class StorageCondition(models.TextChoices):
        AMBIENT = "ambient", _("Ambient")
        REFRIGERATED = "refrigerated", _("Refrigerated")
        FROZEN = "frozen", _("Frozen")
        DEEP_FROZEN = "deep_frozen", _("Deep frozen")

    plan = models.ForeignKey(VisitPlan, on_delete=models.PROTECT, related_name="requirements")
    container = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="additional_tests"
    )
    specimen_type = models.CharField(max_length=80, validators=[validate_export_text])
    # Keep earlier schedules truthful. New drafts require a choice before publication.
    storage_condition = models.CharField(
        max_length=12, choices=StorageCondition, default="", db_default=""
    )
    test_code = models.CharField(max_length=40, validators=[validate_code])
    result_format = models.CharField(
        max_length=11,
        choices=ResultFormat,
        default=ResultFormat.NUMERIC,
        db_default=ResultFormat.NUMERIC,
    )
    unit = models.CharField(max_length=30, blank=True, validators=[validate_export_text])
    allowed_codes = ArrayField(
        models.CharField(max_length=40, validators=[validate_code, validate_export_text]),
        size=100,
        blank=True,
        default=list,
        db_default=[],
        error_messages={"item_invalid": _("Check the code on line %(nth)s.")},
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                F("plan"),
                Upper("test_code"),
                name="study_plan_test",
                violation_error_message=_("This visit already expects that test code."),
            ),
            models.CheckConstraint(
                condition=(
                    Q(result_format=ResultFormat.NUMERIC, allowed_codes__len=0) & ~Q(unit="")
                    | Q(result_format=ResultFormat.QUALITATIVE, unit="", allowed_codes__len=0)
                    | Q(
                        result_format=ResultFormat.CODED,
                        unit="",
                        allowed_codes__len__range=(1, 100),
                    )
                ),
                name="study_requirement_result_format",
            ),
        ]

    def clean(self):
        errors = {}
        if self.container_id is not None:
            try:
                first = self.container
            except Requirement.DoesNotExist:
                first = None
            if (
                first is None
                or first.pk == self.pk
                or first.container_id is not None
                or first.plan_id != self.plan_id
                or first.specimen_type != self.specimen_type
            ):
                errors["container"] = _(
                    "Choose a container of the same specimen type in this planned visit."
                )
            elif first.storage_condition != self.storage_condition:
                errors["storage_condition"] = _(
                    "All tests on a container must share the same required condition."
                )
        if self.result_format == ResultFormat.NUMERIC:
            if not self.unit or not self.unit.strip():
                errors["unit"] = _("Enter the unit for a numeric result.")
        elif self.unit:
            errors["unit"] = _("Leave the unit blank for a qualitative or coded result.")
        if self.result_format == ResultFormat.CODED:
            if not self.allowed_codes:
                errors["allowed_codes"] = _("Enter at least one allowed code.")
            elif len({code.casefold() for code in self.allowed_codes}) != len(self.allowed_codes):
                errors["allowed_codes"] = _(
                    "Use distinct codes. Letter case alone cannot distinguish them."
                )
        elif self.allowed_codes:
            errors["allowed_codes"] = _("Leave the code list blank unless the result is coded.")
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.specimen_type} · {self.test_code}"


class Participant(models.Model):
    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="participants")
    site = models.ForeignKey("clients.ClientSite", on_delete=models.PROTECT)
    code = models.CharField(_("participant code"), max_length=40, validators=[validate_code])
    reference_on = models.DateField(_("day 1"))

    class Meta:
        ordering = ["code", "pk"]
        constraints = [
            models.UniqueConstraint(
                F("study"),
                Upper("code"),
                name="study_participant_code",
                violation_error_message=_("This participant code is already in the study."),
            )
        ]

    def __str__(self):
        return self.code


class Visit(models.Model):
    class Status(models.TextChoices):
        SCHEDULED = "scheduled", _("Scheduled")
        MISSED = "missed", _("Missed")
        CANCELLED = "cancelled", _("Cancelled")

    participant = models.ForeignKey(Participant, on_delete=models.PROTECT, related_name="visits")
    plan = models.ForeignKey(VisitPlan, on_delete=models.PROTECT, related_name="visits")
    scheduled_on = models.DateField()
    status = models.CharField(max_length=12, choices=Status, default=Status.SCHEDULED)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["scheduled_on", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["scheduled", "missed", "cancelled"]),
                name="study_visit_status",
            ),
            models.UniqueConstraint(
                fields=["participant", "plan"],
                name="study_visit_plan",
                violation_error_message=_("This participant already has this visit."),
            ),
        ]

    def __str__(self):
        return self.label

    @property
    def label(self):
        return str(self.plan)

    @property
    def window_from(self):
        return self.scheduled_on - timedelta(days=self.plan.early_days)

    @property
    def window_to(self):
        return self.scheduled_on + timedelta(days=self.plan.late_days)

    def requirements(self):
        """One row per expected container. The plan itself lists every test."""
        return self.plan.requirements.filter(container__isnull=True)


class RangeSource(models.TextChoices):
    LABORATORY = "laboratory", _("Laboratory")
    SPONSOR = "sponsor", _("Sponsor")


class NumericLimits(models.Model):
    """A dated decision for one published test and unit. Replacements preserve the original."""

    test_code = models.CharField(max_length=40)
    unit = models.CharField(max_length=30)
    version = models.PositiveIntegerField()
    replaces = models.OneToOneField(
        "self", related_name="replacement", on_delete=models.PROTECT, null=True, blank=True
    )
    effective_on = models.DateField()
    lower = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=MAX_DECIMALS, null=True, blank=True
    )
    upper = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=MAX_DECIMALS, null=True, blank=True
    )
    lower_places = models.PositiveSmallIntegerField(default=0)
    upper_places = models.PositiveSmallIntegerField(default=0)
    source = models.CharField(max_length=10, choices=RangeSource)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        abstract = True

    @property
    def lower_text(self):
        return "" if self.lower is None else f"{self.lower:.{self.lower_places}f}"

    @property
    def upper_text(self):
        return "" if self.upper is None else f"{self.upper:.{self.upper_places}f}"


def _limit_constraints(kind):
    return [
        models.UniqueConstraint(
            fields=("study", "test_code", "unit", "version"), name=f"study_{kind}_version"
        ),
        models.CheckConstraint(
            condition=(Q(lower__isnull=False) | Q(upper__isnull=False))
            & Q(
                lower__lte=F("upper"),
                lower_places__lte=MAX_DECIMALS,
                upper_places__lte=MAX_DECIMALS,
            ),
            name=f"study_{kind}_limits",
        ),
        models.CheckConstraint(
            condition=Q(version__gt=0, source__in=RangeSource.values)
            & ~Q(reason="")
            & ~Q(unit="")
            & ~Q(test_code=""),
            name=f"study_{kind}_evidence",
        ),
    ]


class ReferenceRange(NumericLimits):
    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="reference_ranges")

    class Meta:
        default_permissions = ()
        constraints = _limit_constraints("range")


class AlertLimit(NumericLimits):
    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="alert_limits")

    class Meta:
        default_permissions = ()
        constraints = _limit_constraints("alert_limit")


class SiteTestDecision(models.Model):
    """One decision per change, across all published spellings of a local test code."""

    study = models.ForeignKey(Study, on_delete=models.PROTECT)
    test_code = models.CharField(max_length=40, validators=[validate_code])
    revision = models.PositiveBigIntegerField()
    shown = models.BooleanField()
    protection = models.OneToOneField(ProtectedTest, null=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                "study", Upper("test_code"), "revision", name="site_test_revision"
            ),
            models.CheckConstraint(
                condition=~Q(reason="") & Q(revision__gt=0), name="site_test_evidence"
            ),
        ]


class SiteRecipientDecision(models.Model):
    """Named access to releases for exactly one study and investigator site."""

    study_site = models.ForeignKey(StudySite, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    granted = models.BooleanField()
    ends_at = models.DateTimeField(null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)

    @property
    def last_day(self):
        from accounts.grant_ends import last_day_of

        return last_day_of(self.ends_at)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("study_site", "user", "revision"), name="site_recipient_revision"
            ),
            models.CheckConstraint(
                condition=~Q(reason="") & Q(revision__gt=0) & (Q(granted=True) | Q(ends_at=None)),
                name="site_recipient_evidence",
            ),
        ]


class StudyHistoryReview(models.Model):
    """One decision about the changes visible to this reviewer with these filters."""

    class Outcome(models.TextChoices):
        CLEAR = "clear", _("No findings")
        FINDINGS = "findings", _("Findings")

    study = models.ForeignKey(Study, on_delete=models.PROTECT, related_name="history_reviews")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    date_from = models.DateField()
    date_to = models.DateField()
    timezone = models.CharField(max_length=64)
    filters = models.JSONField(blank=True)
    event_count = models.PositiveBigIntegerField()
    outcome = models.CharField(max_length=8, choices=Outcome)
    reference = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=500)

    class Meta:
        default_permissions = ()
        ordering = ["-recorded_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(date_from__lte=F("date_to"), event_count__gt=0, note__regex=r"\S")
                & (
                    Q(outcome="clear", reference="") | Q(outcome="findings", reference__regex=r"\S")
                ),
                name="study_history_review_evidence",
            )
        ]
