from django import forms
from django.utils import timezone

from accounts.models import User
from core.forms import SearchFilter, StyledForm
from core.lookups import staff_label
from studies.forms import StudyScopeFilter

from .models import ASSIGNMENT_REASONS, Discrepancy, Specimen, validate_barcode
from .selectors import receiving_team

CODES_ONLY = "Use codes only. Leave out names and other personal details."
DATETIME = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
SHORT_NOTE = forms.Textarea(attrs={"rows": 3})


class SpecimenFilter(SearchFilter):
    status = forms.ChoiceField(
        required=False, choices=[("", "All statuses"), *Specimen.Status.choices]
    )


class DiscrepancyFilter(StudyScopeFilter):
    state = forms.ChoiceField(
        required=False,
        choices=[
            ("", "All states"),
            ("open", "All unresolved"),
            ("answered", "Site replied"),
            ("unassigned", "Needs assignment"),
            ("mine", "Assigned to me"),
            ("resolved", "Resolved"),
        ],
    )
    kind = forms.ChoiceField(required=False, choices=[("", "All kinds"), *Discrepancy.Kind.choices])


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
        label="Manifest reference",
        help_text="Use a shipment or site reference. " + CODES_ONLY,
    )
    collected_at = forms.DateTimeField(
        label="Collection time",
        required=False,
        widget=DATETIME,
        help_text=(
            "Use laboratory local time for this visit. Leave blank if unknown. Outside the "
            "visit window, each sent item needs a timing review before result entry."
        ),
    )
    dispatched_at = forms.DateTimeField(
        label="Dispatch time",
        initial=timezone.now,
        widget=DATETIME,
        help_text="For a visit with nothing sent, use the time the site recorded the omission.",
    )
    confirm_omissions = forms.BooleanField(
        required=False,
        label="I confirm that each blank barcode means the site did not send that container.",
        help_text="Each omission opens a discrepancy. A recorded manifest cannot be edited.",
    )

    def __init__(self, data=None, *, visit):
        super().__init__(data)
        self.requirements = list(visit.requirements())
        for requirement in self.requirements:
            self.fields[f"barcode_{requirement.pk}"] = forms.CharField(
                label=f"{requirement.specimen_type} · {requirement.test_code} barcode",
                max_length=80,
                validators=[validate_barcode],
                widget=forms.TextInput(attrs={"autocomplete": "off", "class": "form-control"}),
                required=False,
                help_text="Enter the barcode as printed, or leave blank if not sent.",
            )
        self.order_fields([key for key in self.fields if key != "confirm_omissions"])

    def clean(self):
        data = super().clean()
        names = {f"barcode_{req.pk}": req.pk for req in self.requirements}
        posted = {name for name in self.data if name.startswith("barcode_")}
        if not names or posted != names.keys():
            raise forms.ValidationError("Reload the visit and review its specimen requirements.")
        if self.errors:
            return data
        barcodes = {pk: data.pop(name) for name, pk in names.items()}
        supplied = [code.upper() for code in barcodes.values() if code]
        if len(supplied) != len(set(supplied)):
            raise forms.ValidationError("Use a different barcode for each container.")
        if len(supplied) < len(barcodes) and not data["confirm_omissions"]:
            self.add_error("confirm_omissions", "Confirm the blank barcodes or complete them.")
        data["barcodes"] = barcodes
        return data


class AnswerForm(SpecimenForm):
    answer = forms.CharField(
        max_length=500,
        widget=SHORT_NOTE,
        label="Site reply",
        help_text="The laboratory will see your reply. You can reply once. " + CODES_ONLY,
    )


class RevisionForm(SpecimenForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)


class ReceiptForm(RevisionForm):
    barcode = forms.CharField(
        label="Scan or enter barcode", max_length=80, validators=[validate_barcode]
    )
    received_at = forms.DateTimeField(label="Receipt time", initial=timezone.now, widget=DATETIME)
    location = forms.CharField(label="Receipt location", max_length=120)
    decision = forms.ChoiceField(
        label="Suitability decision",
        choices=[
            ("", "Choose a decision"),
            ("accepted", "Accept"),
            ("held", "Hold as unsuitable"),
        ],
    )
    reason = forms.CharField(
        required=False,
        label="Reason for hold or late receipt",
        max_length=500,
        widget=SHORT_NOTE,
        help_text="Required for a hold or a previously missing container. " + CODES_ONLY,
    )


class MissingForm(RevisionForm):
    reason = forms.CharField(
        max_length=500, widget=SHORT_NOTE, help_text="Describe the missing item. " + CODES_ONLY
    )


class UnexpectedForm(SpecimenForm):
    barcode = forms.CharField(label="Barcode", max_length=80, validators=[validate_barcode])
    specimen_type = forms.CharField(max_length=120, label="Specimen type")
    received_at = forms.DateTimeField(label="Receipt time", initial=timezone.now, widget=DATETIME)
    location = forms.CharField(label="Receipt location", max_length=120)
    reason = forms.CharField(
        label="Reason for hold",
        max_length=500,
        widget=SHORT_NOTE,
        help_text="Explain why this container is unexpected. " + CODES_ONLY,
    )


class CustodyForm(RevisionForm):
    occurred_at = forms.DateTimeField(label="Transfer time", initial=timezone.now, widget=DATETIME)
    location = forms.CharField(label="New location", max_length=120, help_text=CODES_ONLY)


class AliquotForm(RevisionForm):
    barcode = forms.CharField(label="Aliquot barcode", max_length=80, validators=[validate_barcode])
    occurred_at = forms.DateTimeField(label="Aliquot time", initial=timezone.now, widget=DATETIME)
    location = forms.CharField(label="Location", max_length=120, help_text=CODES_ONLY)


class AssignForm(RevisionForm):
    assignee = forms.ModelChoiceField(
        label="Assign to",
        queryset=User.objects.none(),
        help_text="Choose someone on the study team who can manage discrepancies.",
    )
    reason = forms.ChoiceField(
        label="Assignment reason",
        choices=[("", "Choose a reason"), *ASSIGNMENT_REASONS.items()],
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
        label="Timing decision",
        choices=[
            ("", "Choose a decision"),
            (Specimen.Status.ACCEPTED, "Accept for result entry"),
            (Specimen.Status.REJECTED, "Reject specimen"),
        ],
        error_messages={"required": "Choose whether to accept or reject this specimen."},
    )
    reason = forms.CharField(
        label="Resolution",
        max_length=500,
        widget=SHORT_NOTE,
        help_text="Record how the issue was settled. " + CODES_ONLY,
    )

    def __init__(self, *args, timing_decision, **kwargs):
        super().__init__(*args, **kwargs)
        if not timing_decision:
            del self.fields["decision"]

    def clean(self):
        data = super().clean()
        if "decision" in self.data:
            if "decision" not in self.fields:
                raise forms.ValidationError("This question does not take a timing decision.")
            if hasattr(self.data, "getlist") and len(self.data.getlist("decision")) != 1:
                self.add_error("decision", "Choose one timing decision.")
        return data
