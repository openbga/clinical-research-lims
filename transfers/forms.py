"""A mapping per published test and fixed, named source columns."""

from django import forms
from django.core.validators import FileExtensionValidator
from django.views.decorators.debug import sensitive_variables

from core.forms import GroupedForm, SearchFilter, StyledForm
from studies.models import validate_code

from .acknowledgements import MAX_BYTES, MAX_ROWS
from .layout import DEFAULT_HEADERS, FIELDS, validate_header
from .models import State

PRIVATE = "Use a reference code only. Leave out names and participant details."
REASON = "Keep names, participant codes and test results out of this explanation."


class QueueFilter(SearchFilter):
    queue = forms.ChoiceField(
        required=False,
        label="Queue",
        choices=(
            ("", "All studies"),
            ("ready", "Results to prepare"),
            ("prepared", "Awaiting handoff"),
            ("sent", "Awaiting response"),
            ("setup", "No specification"),
            ("changed", "Affected deliveries"),
            ("acknowledgements", "Acknowledgements to review"),
        ),
    )


class SpecificationForm(GroupedForm, StyledForm, forms.Form):
    expected_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    reason = forms.CharField(
        label="Reason for this version",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=REASON,
    )

    def __init__(self, data, *, current, codes):
        headers = DEFAULT_HEADERS | dict(current.columns) if current else DEFAULT_HEADERS
        default_codes = current.test_codes if current else {}
        # Field names stay with the source test if the study publishes new codes
        # while a form is open. A test code may itself contain dots and slashes.
        self.codes = {code: "test_" + code.encode().hex() for code in codes}
        self.fields_by_key = {key: f"header_{key}" for key in FIELDS}
        super().__init__(data, initial={"expected_version": current.version if current else 0})
        for code, name in self.codes.items():
            self.fields[name] = forms.CharField(
                label=f"Sponsor code for {code}",
                max_length=40,
                initial=default_codes.get(code, code),
                validators=[validate_code],
                widget=forms.TextInput(attrs={"class": "form-control"}),
            )
        for key, name in self.fields_by_key.items():
            self.fields[name] = forms.CharField(
                label=FIELDS[key],
                max_length=40,
                initial=headers[key],
                validators=[validate_header],
                widget=forms.TextInput(attrs={"class": "form-control"}),
            )
        self.groups = (
            ("Sponsor test codes", [(name, "col-md-6") for name in self.codes.values()]),
            ("CSV column headings", [(name, "col-md-4") for name in self.fields_by_key.values()]),
            ("Version history", [("reason", "col-12")]),
        )

    def values(self):
        return {
            "headers": {key: self.cleaned_data[name] for key, name in self.fields_by_key.items()},
            "test_codes": {code: self.cleaned_data[name] for code, name in self.codes.items()},
            "expected_version": self.cleaned_data["expected_version"],
            "reason": self.cleaned_data["reason"],
        }


class HandoffForm(GroupedForm, StyledForm, forms.Form):
    reference = forms.CharField(
        label="Delivery reference",
        max_length=120,
        help_text=f"Confirm this file was delivered through the agreed channel. {PRIVATE}",
    )
    groups = (("Record an external delivery", (("reference", "col-12"),)),)


class PriorDeliveryForm(GroupedForm, StyledForm, forms.Form):
    occurred_at = forms.DateTimeField(
        label="Delivery time",
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": 1}, format="%Y-%m-%dT%H:%M:%S"
        ),
        help_text="Enter the actual date and time from the external delivery record.",
    )
    reference = forms.CharField(label="Delivery reference", max_length=120, help_text=PRIVATE)
    reason = forms.CharField(
        label="Reason",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"Explain why this delivery is being recorded late. {REASON}",
    )
    confirmed = forms.BooleanField(
        label="I confirm this exact file was already delivered to the sponsor",
        error_messages={"required": "Confirm that this exact file was already delivered."},
    )
    groups = (
        (
            "Evidence of prior delivery",
            (
                ("occurred_at", "col-md-6"),
                ("reference", "col-md-6"),
                ("reason", "col-12"),
                ("confirmed", "col-12"),
            ),
        ),
    )

    def clean_confirmed(self):
        # CheckboxInput treats any nonempty string except "false" as checked.
        # This attestation must be affirmative, even on a non-browser submission.
        if str(self.data.get(self.add_prefix("confirmed"))).lower() not in ("on", "true", "1"):
            raise forms.ValidationError(self.fields["confirmed"].error_messages["required"])
        return True


class ResponseForm(GroupedForm, StyledForm, forms.Form):
    decision = forms.ChoiceField(
        label="Sponsor decision",
        choices=(
            ("", "Choose a decision"),
            (State.ACCEPTED, "Accepted"),
            (State.REJECTED, "Rejected"),
        ),
        help_text="Applies to the whole file. Resolve mixed responses with the sponsor first.",
    )
    reference = forms.CharField(label="Response reference", max_length=120, help_text=PRIVATE)
    reason = forms.CharField(
        label="Reason",
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=f"Required for a rejection. {REASON}",
    )
    groups = (
        (
            "Record the sponsor’s response",
            (
                ("decision", "col-md-6"),
                ("reference", "col-md-6"),
                ("reason", "col-12"),
            ),
        ),
    )


class VoidForm(GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Reason", max_length=500, widget=forms.Textarea(attrs={"rows": 3}), help_text=REASON
    )
    groups = (("Void an unsent preparation", (("reason", "col-12"),)),)


class CompareAcknowledgementForm(GroupedForm, StyledForm, forms.Form):
    file = forms.FileField(
        label="Acknowledgement CSV",
        widget=forms.FileInput(attrs={"accept": ".csv"}),
        validators=[
            FileExtensionValidator(["csv"], message="Choose a file with the .csv extension.")
        ],
        help_text=(
            f"Use UTF-8 and the header transfer,release,status. Include 1 to {MAX_ROWS} data "
            "rows in up to 128 KiB. Use one line per frozen release ID and the status "
            "accepted or rejected. Leave out participant details and result values."
        ),
    )
    groups = (("Compare against the delivered file", (("file", "col-12"),)),)

    @sensitive_variables()
    def clean_file(self):
        if list(self.files) != ["file"] or len(self.files.getlist("file")) != 1:
            raise forms.ValidationError("Choose one CSV file at a time.")
        return self.cleaned_data["file"].read(MAX_BYTES + 1)


class AcknowledgementReviewForm(GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label="Review reason",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "Explain how you resolved these findings. Leave out names, file names, "
            "release IDs, participant details and results."
        ),
    )
    groups = (("Review this comparison", (("reason", "col-12"),)),)
