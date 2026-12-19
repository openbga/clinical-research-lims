from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from core.forms import SearchFilter, StyledForm
from core.lookups import RemoteSelect, staff_label
from studies.forms import StudyScopeFilter

from .models import (
    ASSIGNMENT_REASONS,
    Condition,
    Discrepancy,
    Specimen,
    StorageBox,
    StorageUnit,
    Temperature,
    validate_barcode,
)
from .selectors import receiving_team
from .templatetags.specimen_ui import container_codes

CODES_ONLY = _("Use codes only. Leave out names and other personal details.")
DATETIME = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
SHORT_NOTE = forms.Textarea(attrs={"rows": 3})


class SpecimenFilter(SearchFilter):
    status = forms.ChoiceField(
        label=_("Status"),
        required=False,
        choices=[("", _("All statuses")), *Specimen.Status.choices],
    )


class DiscrepancyFilter(StudyScopeFilter):
    state = forms.ChoiceField(
        label=_("State"),
        required=False,
        choices=[
            ("", _("All states")),
            ("open", _("All unresolved")),
            ("answered", _("Site replied")),
            ("unassigned", _("Needs assignment")),
            ("mine", _("Assigned to me")),
            ("resolved", _("Resolved")),
        ],
    )
    kind = forms.ChoiceField(
        label=_("Kind"),
        required=False,
        choices=[("", _("All kinds")), ("kit", _("Kit problems")), *Discrepancy.Kind.choices],
    )


class SpecimenForm(StyledForm, forms.Form):
    """Exclude the whole declaration, including generated barcodes, from kept typing."""

    @property
    def patient_information_fields(self):
        return frozenset(self.fields)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, (forms.TextInput, forms.Textarea, forms.DateTimeInput)):
                field.widget.attrs["autocomplete"] = "off"


class DispatchForm(SpecimenForm):
    """The published requirements determine the submitted set, on GET and POST."""

    reference = forms.CharField(
        max_length=80,
        label=_("Manifest reference"),
        help_text=_(
            "Use a shipment or site reference. "
            "Use codes only. Leave out names and other personal details."
        ),
    )
    collected_at = forms.DateTimeField(
        label=_("Collection time"),
        required=False,
        widget=DATETIME,
        help_text=_(
            "Use laboratory local time for this visit. Leave blank if unknown. Outside the "
            "visit window, each sent item needs a timing review before result entry."
        ),
    )
    dispatched_at = forms.DateTimeField(
        label=_("Dispatch time"),
        initial=timezone.now,
        widget=DATETIME,
        help_text=_("For a visit with nothing sent, use the time the site recorded the omission."),
    )
    confirm_omissions = forms.BooleanField(
        required=False,
        label=_("I confirm that each blank barcode means the site did not send that container."),
        help_text=_("Each omission opens a discrepancy. A recorded manifest cannot be edited."),
    )

    def __init__(self, data=None, *, visit):
        super().__init__(data)
        self.requirements = list(visit.requirements().prefetch_related("additional_tests"))
        for requirement in self.requirements:
            self.fields[f"barcode_{requirement.pk}"] = forms.CharField(
                label=_("%(specimen_type)s · %(test_code)s barcode")
                % {
                    "specimen_type": requirement.specimen_type,
                    "test_code": container_codes(requirement),
                },
                max_length=80,
                validators=[validate_barcode],
                widget=forms.TextInput(attrs={"autocomplete": "off", "class": "form-control"}),
                required=False,
                help_text=_("Enter the barcode as printed, or leave blank if not sent."),
            )
        self.order_fields([key for key in self.fields if key != "confirm_omissions"])

    def clean(self):
        data = super().clean()
        names = {f"barcode_{req.pk}": req.pk for req in self.requirements}
        posted = {name for name in self.data if name.startswith("barcode_")}
        repeated = hasattr(self.data, "getlist") and any(
            len(self.data.getlist(name)) != 1 for name in posted
        )
        if not names or posted != names.keys() or repeated:
            raise forms.ValidationError(_("Reload the visit and review its specimen requirements."))
        if self.errors:
            return data
        barcodes = {pk: data.pop(name) for name, pk in names.items()}
        supplied = [code.upper() for code in barcodes.values() if code]
        if len(supplied) != len(set(supplied)):
            raise forms.ValidationError(_("Use a different barcode for each container."))
        if len(supplied) < len(barcodes) and not data["confirm_omissions"]:
            self.add_error("confirm_omissions", _("Confirm the blank barcodes or complete them."))
        data["barcodes"] = barcodes
        return data


class AnswerForm(SpecimenForm):
    expected_arrival = forms.IntegerField(required=False, widget=forms.HiddenInput)
    answer = forms.CharField(
        max_length=500,
        widget=SHORT_NOTE,
        label=_("Site reply"),
        help_text=_(
            "The laboratory will see your reply. You can reply once. "
            "Use codes only. Leave out names and other personal details."
        ),
    )


class RevisionForm(SpecimenForm):
    expected_revision = forms.IntegerField(
        label=_("Expected revision"), min_value=1, widget=forms.HiddenInput
    )


class ArrivalForm(SpecimenForm):
    temperature = forms.ChoiceField(
        label=_("Temperature on arrival"),
        choices=[("", _("Choose a temperature state.")), *Temperature.choices],
    )
    logger_reference = forms.CharField(
        label=_("Temperature logger reference"), max_length=80, required=False, help_text=CODES_ONLY
    )
    conditions = forms.MultipleChoiceField(
        label=_("Specimen condition"),
        choices=Condition.choices,
        required=False,
        help_text=_(
            "Choose all that apply. The site sees these conditions and the temperature state."
        ),
    )
    note = forms.CharField(
        label=_("Note for Other"),
        max_length=240,
        required=False,
        help_text=_("Required only for Other. Use codes only. Laboratory staff only."),
    )

    def __init__(self, *args, required_condition=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not required_condition:
            self.fields["temperature"].initial = Temperature.UNKNOWN
            self.fields["temperature"].disabled = True
            self.fields["temperature"].help_text = _("No required condition was specified.")


class CorrectionForm(RevisionForm, ArrivalForm):
    reason = forms.CharField(
        label=_("Reason for correction"), max_length=500, widget=SHORT_NOTE, help_text=CODES_ONLY
    )


class ReceiptForm(RevisionForm, ArrivalForm):
    field_order = [
        "barcode",
        "received_at",
        "location",
        "temperature",
        "logger_reference",
        "conditions",
        "note",
    ]
    barcode = forms.CharField(
        label=_("Scan or enter barcode"), max_length=80, validators=[validate_barcode]
    )
    received_at = forms.DateTimeField(
        label=_("Receipt time"), initial=timezone.now, widget=DATETIME
    )
    location = forms.CharField(label=_("Receipt location"), max_length=120)
    decision = forms.ChoiceField(
        label=_("Suitability decision"),
        help_text=_("A hold needs a condition or a temperature outside the requirement."),
        choices=[
            ("", _("Choose a decision")),
            ("accepted", _("Accept")),
            ("held", _("Hold as unsuitable")),
        ],
    )
    reason = forms.CharField(
        required=False,
        label=_("Reason for hold or late receipt"),
        max_length=500,
        widget=SHORT_NOTE,
        help_text=_(
            "Required for a hold or a previously missing container. "
            "Use codes only. Leave out names and other personal details."
        ),
    )


class MissingForm(RevisionForm):
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=SHORT_NOTE,
        help_text=_(
            "Describe the missing item. Use codes only. Leave out names and other personal details."
        ),
    )


class UnexpectedForm(ArrivalForm):
    field_order = ["barcode", "specimen_type", "received_at", "location"]
    barcode = forms.CharField(label=_("Barcode"), max_length=80, validators=[validate_barcode])
    specimen_type = forms.CharField(max_length=120, label=_("Specimen type"))
    received_at = forms.DateTimeField(
        label=_("Receipt time"), initial=timezone.now, widget=DATETIME
    )
    location = forms.CharField(label=_("Receipt location"), max_length=120)
    reason = forms.CharField(
        label=_("Reason for hold"),
        max_length=500,
        widget=SHORT_NOTE,
        help_text=_(
            "Explain why this container is unexpected. "
            "Use codes only. Leave out names and other personal details."
        ),
    )


class CustodyForm(RevisionForm):
    occurred_at = forms.DateTimeField(
        label=_("Transfer time"), initial=timezone.now, widget=DATETIME
    )
    location = forms.CharField(label=_("New location"), max_length=120, help_text=CODES_ONLY)


class StoreForm(RevisionForm):
    occurred_at = forms.DateTimeField(
        label=_("Transfer time"), initial=timezone.now, widget=DATETIME
    )
    unit_id = forms.ModelChoiceField(
        label=_("Storage unit"),
        queryset=StorageUnit.objects.filter(retired=False),
        widget=RemoteSelect("storage-units"),
    )
    box_id = forms.ModelChoiceField(
        label=_("Box"),
        required=False,
        widget=RemoteSelect("storage-boxes"),
        queryset=StorageBox.objects.select_related("unit").filter(
            retired=False, unit__retired=False
        ),
        help_text=_(
            "Choose a box in this unit and enter a row and column, or leave all three blank."
        ),
    )
    row = forms.IntegerField(label=_("Row"), min_value=1, max_value=100, required=False)
    column = forms.IntegerField(label=_("Column"), min_value=1, max_value=100, required=False)
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        required=False,
        widget=SHORT_NOTE,
        help_text=_("Required if the condition differs. Use codes only."),
    )

    def clean_unit_id(self):
        return self.cleaned_data["unit_id"].pk

    def clean_box_id(self):
        box = self.cleaned_data["box_id"]
        return box.pk if box else None


class AliquotForm(RevisionForm):
    barcode = forms.CharField(
        label=_("Aliquot barcode"), max_length=80, validators=[validate_barcode]
    )
    occurred_at = forms.DateTimeField(
        label=_("Aliquot time"), initial=timezone.now, widget=DATETIME
    )
    location = forms.CharField(label=_("Location"), max_length=120, help_text=CODES_ONLY)


class AssignForm(RevisionForm):
    assignee = forms.ModelChoiceField(
        label=_("Assign to"),
        queryset=User.objects.none(),
        help_text=_("Choose someone on the study team who can manage discrepancies."),
    )
    reason = forms.ChoiceField(
        label=_("Assignment reason"),
        choices=[
            ("", _("Choose a reason")),
            *[(code, _(label)) for code, label in ASSIGNMENT_REASONS.items()],
        ],
    )

    def __init__(self, *args, study, **kwargs):
        super().__init__(*args, **kwargs)
        # Only the assigned team for this study, never the laboratory-wide staff lookup.
        self.fields["assignee"].queryset = receiving_team(study.pk).order_by(
            "first_name", "last_name", "username"
        )
        self.fields["assignee"].label_from_instance = staff_label


class ResolveForm(RevisionForm):
    decision = forms.ChoiceField(
        label=_("Timing decision"),
        choices=[
            ("", _("Choose a decision")),
            (Specimen.Status.ACCEPTED, _("Accept for result entry")),
            (Specimen.Status.REJECTED, _("Reject specimen")),
        ],
        error_messages={"required": _("Choose whether to accept or reject this specimen.")},
    )
    reason = forms.CharField(
        label=_("Resolution"),
        max_length=500,
        widget=SHORT_NOTE,
        help_text=_(
            "Record how the issue was settled. "
            "Use codes only. Leave out names and other personal details."
        ),
    )

    def __init__(self, *args, needs_decision, kit_problem, **kwargs):
        super().__init__(*args, **kwargs)
        if not needs_decision:
            del self.fields["decision"]
        elif kit_problem:
            self.fields["decision"].label = _("Kit decision")

    def clean(self):
        data = super().clean()
        if "decision" in self.data:
            if "decision" not in self.fields:
                raise forms.ValidationError(_("This question does not require a decision."))
            if hasattr(self.data, "getlist") and len(self.data.getlist("decision")) != 1:
                self.add_error("decision", _("Choose one decision."))
        return data
