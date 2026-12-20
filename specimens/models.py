"""A dispatch is the site's declaration. Receipt and subsequent custody are separate facts."""

import re
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, gettext_noop, pgettext, pgettext_lazy

from studies.models import Requirement, validate_code

# Keep automatically generated record text in its original form. Only translate it for display.
DISPATCH_LOCATION = gettext_noop("In transit")
NO_BARCODE_FINDING = gettext_noop("The dispatch listed no barcode for this item.")
WINDOW_FINDING = gettext_noop(
    "Collection on %(date)s (%(zone)s) falls outside %(start)s through %(end)s."
)
# Read the dates and time zone from the original finding, including for earlier records.
_ISO_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_WINDOW_FINDING_PATTERN = re.compile(
    rf"Collection on (?P<date>{_ISO_DATE}) \((?P<zone>[A-Za-z0-9_+/-]+)\) "
    rf"falls outside (?P<start>{_ISO_DATE}) through (?P<end>{_ISO_DATE})\."
)


validate_barcode = RegexValidator(
    r"\A[A-Za-z0-9][A-Za-z0-9._:/+-]*\Z",
    gettext_lazy(
        "Start with a letter or digit. Use A–Z, a–z, digits, dot, underscore, colon, /, + or -."
    ),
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
    """One line per expected container, plus separately identified extras and aliquots.

    The first scheduled test identifies the whole container throughout custody.
    A missing barcode on a line means the site did not send the expected container. Never
    infer a dispatch from an extra arrival, or count child containers as protocol receipts.
    """

    class Status(models.TextChoices):
        DECLARED = "declared", gettext_lazy("Awaiting receipt")
        NOT_SENT = "not_sent", gettext_lazy("Not sent")
        MISSING = "missing", pgettext_lazy("specimen status", "Missing")
        ACCEPTED = "accepted", pgettext_lazy("specimen status", "Accepted")
        KIT = "kit", gettext_lazy("Kit hold")
        TIMING = "timing", gettext_lazy("Timing hold")
        HELD = "held", pgettext_lazy("specimen status", "On hold")
        REJECTED = "rejected", pgettext_lazy("specimen status", "Rejected")
        ALIQUOT = "aliquot", gettext_lazy("Aliquot")

    visit = models.ForeignKey("studies.Visit", on_delete=models.PROTECT, related_name="specimens")
    requirement = models.ForeignKey(
        "studies.Requirement", on_delete=models.PROTECT, null=True, blank=True
    )
    parent = models.ForeignKey(
        "self", on_delete=models.PROTECT, related_name="aliquots", null=True, blank=True
    )
    kit_container = models.OneToOneField(
        "kits.ContainerCode",
        related_name="specimen",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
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
                violation_error_message=gettext_lazy(
                    "Use another barcode. This one is unavailable."
                ),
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
                        status__in=("accepted", "timing", "kit"),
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
    def display_identifier(self):
        return self.barcode or _("Line %(number)s") % {"number": self.pk}

    @property
    def tone(self):
        return {
            self.Status.DECLARED: "progress",
            self.Status.NOT_SENT: "warning",
            self.Status.MISSING: "warning",
            self.Status.ACCEPTED: "success",
            self.Status.KIT: "hold",
            self.Status.TIMING: "hold",
            self.Status.HELD: "hold",
            self.Status.REJECTED: "danger",
            self.Status.ALIQUOT: "info",
        }[self.status]

    @property
    def arrival(self):
        if hasattr(self, "current_arrivals"):
            return next(iter(self.current_arrivals), None)
        return self.arrivals.first()

    @property
    def can_store(self):
        return self.status in (self.Status.ACCEPTED, self.Status.ALIQUOT)

    @property
    def storage_requirement(self):
        return self.parent.requirement if self.parent_id else self.requirement

    @property
    def can_move(self):
        return self.status in (
            self.Status.ACCEPTED,
            self.Status.KIT,
            self.Status.TIMING,
            self.Status.HELD,
            self.Status.ALIQUOT,
        )

    @property
    def can_receive(self):
        return self.status in (self.Status.DECLARED, self.Status.MISSING)

    def __str__(self):
        return self.identifier


class Temperature(models.TextChoices):
    AS_REQUIRED = "as_required", gettext_lazy("As required")
    OUTSIDE = "outside", gettext_lazy("Outside the requirement")
    UNKNOWN = "unknown", gettext_lazy("Not known")


class Condition(models.TextChoices):
    HAEMOLYSED = "haemolysed", gettext_lazy("Haemolysed")
    LIPAEMIC = "lipaemic", gettext_lazy("Lipaemic")
    ICTERIC = "icteric", gettext_lazy("Icteric")
    CLOTTED = "clotted", gettext_lazy("Clotted")
    LEAKED = "leaked", gettext_lazy("Leaked")
    INSUFFICIENT = "insufficient_volume", gettext_lazy("Insufficient volume")
    LABEL = "label_damaged", gettext_lazy("Label damaged")
    OTHER = "other", gettext_lazy("Other")


class Arrival(models.Model):
    """One receipt observation followed by any corrections, newest first."""

    specimen = models.ForeignKey(Specimen, on_delete=models.PROTECT, related_name="arrivals")
    temperature = models.CharField(max_length=12, choices=Temperature)
    logger_reference = models.CharField(max_length=80, blank=True)
    conditions = ArrayField(models.CharField(max_length=20, choices=Condition), blank=True)
    note = models.CharField(max_length=240, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(temperature__in=Temperature.values),
                name="specimens_arrival_temperature",
            ),
            models.CheckConstraint(
                condition=Q(conditions__contained_by=Condition.values),
                name="specimens_arrival_condition_codes",
            ),
            models.CheckConstraint(
                condition=Q(conditions__contains=[Condition.OTHER]) ^ Q(note=""),
                name="specimens_arrival_other_note",
            ),
        ]

    @property
    def summary(self):
        """Only the state and controlled labels may accompany a site question."""
        labels = [str(Condition(code).label) for code in self.conditions]
        return " · ".join([self.get_temperature_display(), *labels])


ASSIGNMENT_REASONS = {
    "follow_up": gettext_noop("Follow up with the site"),
    "review": gettext_noop("Review site reply"),
    "handover": gettext_noop("Hand over responsibility"),
    "reassign": gettext_noop("Correct assignment"),
}


KIT_KINDS = ("kit_expired", "kit_mismatch", "kit_site", "kit_unknown")


class Discrepancy(models.Model):
    """One site-facing question with a separate, staff-only finding and resolution."""

    class Kind(models.TextChoices):
        NOT_SENT = "not_sent", gettext_lazy("Not sent")
        MISSING = "missing", gettext_lazy("Missing on arrival")
        UNEXPECTED = "unexpected", gettext_lazy("Unexpected arrival")
        UNSUITABLE = "unsuitable", gettext_lazy("Unsuitable on arrival")
        KIT_EXPIRED = "kit_expired", gettext_lazy("Expired kit")
        KIT_MISMATCH = "kit_mismatch", gettext_lazy("Kit for another visit or container")
        KIT_SITE = "kit_site", gettext_lazy("Kit not sent to this site")
        KIT_UNKNOWN = "kit_unknown", gettext_lazy("Unrecognized kit barcode")
        WINDOW = "window", gettext_lazy("Collection outside visit window")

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
                condition=Q(resolved_at__isnull=True) & ~Q(kind__in=("window", *KIT_KINDS)),
                name="specimens_one_open_receipt_query",
            ),
            models.UniqueConstraint(
                fields=["specimen", "kind"],
                condition=Q(kind__in=KIT_KINDS),
                name="specimens_one_query_per_kit_problem",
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
    def kit_problem(self):
        return self.kind in KIT_KINDS

    @property
    def display_question(self):
        question = _(self.question) if self.question == QUESTIONS.get(self.kind) else self.question
        if self.kind in (self.Kind.UNSUITABLE, self.Kind.UNEXPECTED, self.Kind.WINDOW):
            if entry := self.specimen.arrival:
                return _("%(question)s Current arrival record · %(summary)s") % {
                    "question": question,
                    "summary": entry.summary,
                }
        return question

    @property
    def display_finding(self):
        if self.kit_problem and self.finding == KIT_FINDINGS[self.kind]:
            return _(self.finding)
        if self.kind == self.Kind.NOT_SENT and self.finding == NO_BARCODE_FINDING:
            return _(NO_BARCODE_FINDING)
        if self.kind == self.Kind.WINDOW and (
            match := _WINDOW_FINDING_PATTERN.fullmatch(self.finding)
        ):
            return _(WINDOW_FINDING) % match.groupdict()
        return self.finding

    @property
    def tone(self):
        if self.resolved_at:
            return "success"
        return "info" if self.answered_at else "warning"

    @property
    def state_label(self):
        if self.resolved_at:
            return _("Resolved")
        if self.answered_at:
            return _("Site replied")
        return pgettext("specimen discrepancy state", "Open")


KIT_FINDINGS = {
    Discrepancy.Kind.KIT_EXPIRED: gettext_noop(
        "The kit expired before collection or, if unknown, dispatch."
    ),
    Discrepancy.Kind.KIT_MISMATCH: gettext_noop(
        "The kit line does not match the visit plan or expected container."
    ),
    Discrepancy.Kind.KIT_SITE: gettext_noop(
        "There is no kit shipment to this site by the time of dispatch."
    ),
    Discrepancy.Kind.KIT_UNKNOWN: gettext_noop(
        "This study uses laboratory kits. The barcode has no matching kit container."
    ),
}

QUESTIONS = {
    Discrepancy.Kind.KIT_EXPIRED: gettext_noop(
        "The kit appears to have expired. Can you confirm the collection date and kit used?"
    ),
    Discrepancy.Kind.KIT_MISMATCH: gettext_noop(
        "Can you confirm which kit and container you used for this visit?"
    ),
    Discrepancy.Kind.KIT_SITE: gettext_noop("Can you confirm how your site received this kit?"),
    Discrepancy.Kind.KIT_UNKNOWN: gettext_noop(
        "Can you confirm the container barcode and the source of the kit?"
    ),
    Discrepancy.Kind.NOT_SENT: gettext_noop(
        "Why was this expected container omitted from the dispatch?"
    ),
    Discrepancy.Kind.MISSING: gettext_noop(
        "This declared container did not arrive. Can you confirm what was sent?"
    ),
    Discrepancy.Kind.UNEXPECTED: gettext_noop(
        "This container was absent from the manifest. Can you explain its arrival?"
    ),
    Discrepancy.Kind.UNSUITABLE: gettext_noop(
        "The laboratory placed this container on hold. Can you clarify its history?"
    ),
    Discrepancy.Kind.WINDOW: gettext_noop(
        "Collection was outside the visit window. Can you confirm the collection time and "
        "explain the timing?"
    ),
}


class StorageUnit(models.Model):
    code = models.CharField(max_length=32, validators=[validate_code])
    name = models.CharField(max_length=80)
    condition = models.CharField(max_length=12, choices=Requirement.StorageCondition)
    retired = models.BooleanField(default=False)

    class Meta:
        ordering = ("code",)
        constraints = [
            models.UniqueConstraint(Upper("code"), name="storage_unit_code"),
            models.CheckConstraint(
                condition=Q(condition__in=Requirement.StorageCondition.values),
                name="storage_unit_condition",
            ),
        ]

    def __str__(self):
        return f"{self.code} · {self.name} · {self.get_condition_display()}"


class StorageBox(models.Model):
    unit = models.ForeignKey(StorageUnit, on_delete=models.PROTECT, related_name="boxes")
    code = models.CharField(max_length=32, validators=[validate_code])
    rows = models.PositiveSmallIntegerField()
    columns = models.PositiveSmallIntegerField()
    retired = models.BooleanField(default=False)

    class Meta:
        ordering = ("code",)
        constraints = [
            models.UniqueConstraint("unit", Upper("code"), name="storage_box_code"),
            models.CheckConstraint(
                condition=Q(rows__range=(1, 100), columns__range=(1, 100)),
                name="storage_box_dimensions",
            ),
        ]

    def __str__(self):
        return f"{self.unit.code} · {self.code} ({self.rows} × {self.columns})"


class StoragePlacement(models.Model):
    """Current occupancy only. The custody events retain every previous position."""

    specimen = models.OneToOneField(Specimen, on_delete=models.PROTECT, related_name="placement")
    unit = models.ForeignKey(StorageUnit, on_delete=models.PROTECT, related_name="placements")
    box = models.ForeignKey(
        StorageBox, on_delete=models.PROTECT, related_name="placements", null=True
    )
    row = models.PositiveSmallIntegerField(null=True)
    column = models.PositiveSmallIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("box", "row", "column"), name="storage_position"),
            models.CheckConstraint(
                condition=Q(box__isnull=True, row__isnull=True, column__isnull=True)
                | Q(
                    box__isnull=False,
                    row__isnull=False,
                    column__isnull=False,
                    row__gte=1,
                    column__gte=1,
                ),
                name="storage_coordinates",
            ),
        ]

    @property
    def location(self):
        if self.box_id:
            return f"{self.unit.code} · {self.box.code} · {self.row},{self.column}"
        return self.unit.code


class CustodyEvent(models.Model):
    """Append-only movements with the event time and the time it was recorded."""

    class Kind(models.TextChoices):
        DISPATCH = "dispatch", gettext_lazy("Dispatch")
        RECEIPT = "receipt", gettext_lazy("Receipt")
        STORE = "store", gettext_lazy("Placed in storage")
        MOVE = "move", gettext_lazy("Moved in storage")
        TAKE_OUT = "take_out", gettext_lazy("Taken out for analysis")
        DISPOSE = "dispose", gettext_lazy("Disposition")
        TRANSFER = "transfer", gettext_lazy("Custody transfer")
        ALIQUOT = "aliquot", gettext_lazy("Aliquot recorded")

    specimen = models.ForeignKey(Specimen, on_delete=models.PROTECT, related_name="custody_events")
    kind = models.CharField(max_length=12, choices=Kind)
    occurred_at = models.DateTimeField()
    location = models.CharField(max_length=120)
    unit = models.ForeignKey(StorageUnit, on_delete=models.PROTECT, null=True, blank=True)
    box = models.ForeignKey(StorageBox, on_delete=models.PROTECT, null=True, blank=True)
    row = models.PositiveSmallIntegerField(null=True, blank=True)
    column = models.PositiveSmallIntegerField(null=True, blank=True)
    storage_reason = models.CharField(max_length=500, blank=True, db_default="")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("occurred_at", "pk")

    @property
    def display_location(self):
        if self.kind == self.Kind.DISPATCH and self.location == DISPATCH_LOCATION:
            return _(DISPATCH_LOCATION)
        if self.kind == self.Kind.DISPOSE:
            return _(self.location)
        return self.location


class RetentionRule(models.Model):
    """A correction adds a rule. The last one recorded is the current agreement."""

    class Kind(models.TextChoices):
        DATE = "date", gettext_lazy("Until a date")
        INSTRUCTION = "instruction", gettext_lazy("Until a sponsor instruction")
        YEARS = "years", gettext_lazy("Years after study lock")

    study = models.ForeignKey(
        "studies.Study", on_delete=models.PROTECT, related_name="retention_rules"
    )
    kind = models.CharField(max_length=12, choices=Kind)
    until = models.DateField(null=True, blank=True)
    years = models.PositiveSmallIntegerField(null=True, blank=True)
    agreement = models.CharField(max_length=120)
    reason = models.CharField(max_length=500, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)
        constraints = [
            models.CheckConstraint(
                condition=~Q(agreement="")
                & (
                    Q(kind="date", until__isnull=False, years__isnull=True)
                    | Q(kind="instruction", until__isnull=True, years__isnull=True)
                    | Q(kind="years", until__isnull=True, years__isnull=False, years__gt=0)
                ),
                name="specimens_retention_terms",
            ),
        ]


class DispositionInstruction(models.Model):
    """Both scope fields empty means the whole study. The items freeze the actual barcodes."""

    class Source(models.TextChoices):
        SPONSOR = "sponsor", gettext_lazy("Sponsor instruction")
        WITHDRAWAL = "withdrawal", gettext_lazy("Consent withdrawal reported by site")
        EXPIRY = "expiry", gettext_lazy("End of retention period")

    class Action(models.TextChoices):
        DESTROY = "destroy", gettext_lazy("Destroy")
        RETURN = "return", gettext_lazy("Return to site")
        SHIP = "ship", gettext_lazy("Ship to destination")

    study = models.ForeignKey(
        "studies.Study", on_delete=models.PROTECT, related_name="disposition_instructions"
    )
    source = models.CharField(max_length=12, choices=Source)
    reference = models.CharField(max_length=120)
    site = models.ForeignKey("studies.StudySite", on_delete=models.PROTECT, null=True, blank=True)
    participant = models.ForeignKey(
        "studies.Participant", on_delete=models.PROTECT, null=True, blank=True
    )
    specimen_types = ArrayField(models.CharField(max_length=120), default=list, blank=True)
    action = models.CharField(max_length=12, choices=Action)
    destination = models.CharField(max_length=120, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ("-pk",)
        constraints = [
            models.CheckConstraint(
                condition=~Q(reference="")
                & (Q(site__isnull=True) | Q(participant__isnull=True))
                & (
                    Q(source__in=["sponsor", "expiry"])
                    | Q(source="withdrawal", participant__isnull=False)
                )
                & (
                    Q(action__in=["destroy", "return"], destination="")
                    | Q(action="ship") & ~Q(destination="")
                ),
                name="specimens_disposition_terms",
            ),
        ]


class DispositionItem(models.Model):
    instruction = models.ForeignKey(
        DispositionInstruction, on_delete=models.PROTECT, related_name="items"
    )
    specimen = models.OneToOneField(
        Specimen, on_delete=models.PROTECT, related_name="disposition_item"
    )

    class Meta:
        default_permissions = ()


class DispositionApproval(models.Model):
    instruction = models.OneToOneField(
        DispositionInstruction, on_delete=models.PROTECT, related_name="approval"
    )
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    approved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()


class DispositionExecution(models.Model):
    """The custody event holds the actor and both event and recording times."""

    item = models.OneToOneField(DispositionItem, on_delete=models.PROTECT, related_name="execution")
    custody = models.OneToOneField(CustodyEvent, on_delete=models.PROTECT)
    witness = models.CharField(max_length=120, blank=True)
    method = models.CharField(max_length=120, blank=True)

    class Meta:
        default_permissions = ()

    @property
    def occurred_at(self):
        return self.custody.occurred_at

    @property
    def recorded_by(self):
        return self.custody.recorded_by

    @property
    def recorded_at(self):
        return self.custody.recorded_at


class RetainedShipment(models.Model):
    """An immutable pick list. Cancellation releases the items for a new list."""

    instruction = models.ForeignKey(
        DispositionInstruction, on_delete=models.PROTECT, related_name="shipments"
    )
    destination = models.CharField(max_length=120)
    condition = models.CharField(max_length=12, choices=Requirement.StorageCondition)
    packed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    packed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=Q(condition__in=Requirement.StorageCondition.values) & ~Q(destination=""),
                name="retained_shipment_terms",
            )
        ]

    @property
    def packing(self):
        return not hasattr(self, "dispatch") and not hasattr(self, "cancellation")

    @property
    def status(self):
        if hasattr(self, "cancellation"):
            return pgettext("retained shipment", "Cancelled")
        if not hasattr(self, "dispatch"):
            return _("Being packed")
        if not hasattr(self.dispatch, "receipt"):
            return _("Dispatched")
        if self.dispatch.receipt.discrepancies:
            return _("With discrepancies")
        return _("Receipt confirmed")

    def __str__(self):
        return _("Shipment #%(number)s") % {"number": self.pk}


class RetainedLine(models.Model):
    shipment = models.ForeignKey(RetainedShipment, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey(
        DispositionItem, on_delete=models.PROTECT, related_name="shipment_lines"
    )
    revision = models.PositiveIntegerField()
    location = models.CharField(max_length=120, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=["shipment", "item"], name="retained_shipment_item")
        ]


class RetainedCancellation(models.Model):
    shipment = models.OneToOneField(
        RetainedShipment, on_delete=models.PROTECT, related_name="cancellation"
    )
    reason = models.CharField(max_length=500)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()


class RetainedDispatch(models.Model):
    shipment = models.OneToOneField(
        RetainedShipment, on_delete=models.PROTECT, related_name="dispatch"
    )
    courier_reference = models.CharField(max_length=120)
    occurred_at = models.DateTimeField()
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)
    manifest = models.BinaryField()
    checksum = models.CharField(max_length=64)

    class Meta:
        default_permissions = ()


class RetainedReceipt(models.Model):
    """Record the reply once. Unlisted barcodes were received intact."""

    dispatch = models.OneToOneField(
        RetainedDispatch, on_delete=models.PROTECT, related_name="receipt"
    )
    reference = models.CharField(max_length=120)
    missing = ArrayField(models.CharField(max_length=80), blank=True)
    damaged = ArrayField(models.CharField(max_length=80), blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()

    @property
    def discrepancies(self):
        return bool(self.missing or self.damaged)

    @property
    def needs_follow_up(self):
        return self.discrepancies and not hasattr(self, "resolution")


class RetainedResolution(models.Model):
    receipt = models.OneToOneField(
        RetainedReceipt, on_delete=models.PROTECT, related_name="resolution"
    )
    reason = models.CharField(max_length=500)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
