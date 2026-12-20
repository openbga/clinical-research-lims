"""A mapping per published test and fixed, named source columns."""

from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts.confirmation import password_field
from core.forms import GroupedForm, SearchFilter, StyledForm
from studies.models import validate_code

from .acknowledgements import EDC_HEADER, MAX_BYTES, MAX_ROWS
from .layout import DEFAULT_HEADERS, FIELDS, OPTIONAL_FIELDS, REQUIRED_FIELDS, validate_header
from .models import State

PRIVATE = _("Use a reference code only. Leave out names and participant details.")
REASON = _("Keep names, participant codes and test results out of this explanation.")


class QueueFilter(SearchFilter):
    queue = forms.ChoiceField(
        required=False,
        label=_("Queue"),
        choices=(
            ("", _("All studies")),
            ("ready", _("Results to prepare")),
            ("prepared", _("Awaiting handoff")),
            ("sent", _("Awaiting response")),
            ("setup", _("No specification")),
            ("changed", _("Affected deliveries")),
            ("acknowledgements", _("Acknowledgements to review")),
        ),
    )


class SpecificationForm(GroupedForm, StyledForm, forms.Form):
    expected_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason for this version"),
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
                label=_("Sponsor code for %(code)s") % {"code": code},
                max_length=40,
                initial=default_codes.get(code, code),
                validators=[validate_code],
                widget=forms.TextInput(attrs={"class": "form-control"}),
            )
        for key, name in self.fields_by_key.items():
            self.fields[name] = forms.CharField(
                label=FIELDS[key],
                max_length=40,
                initial=headers.get(key, ""),
                required=key in REQUIRED_FIELDS,
                validators=[validate_header],
                widget=forms.TextInput(attrs={"class": "form-control"}),
            )
        self.groups = (
            (_("Sponsor test codes"), [(name, "col-md-6") for name in self.codes.values()]),
            (
                _("CSV column headings"),
                [(self.fields_by_key[key], "col-md-4") for key in REQUIRED_FIELDS],
            ),
            (
                _("Optional column headings"),
                [(self.fields_by_key[key], "col-md-4") for key in OPTIONAL_FIELDS],
            ),
            (_("Version history"), [("reason", "col-12")]),
        )

    def values(self):
        return {
            "headers": {
                key: self.cleaned_data[name]
                for key, name in self.fields_by_key.items()
                if self.cleaned_data[name]
            },
            "test_codes": {code: self.cleaned_data[name] for code, name in self.codes.items()},
            "expected_version": self.cleaned_data["expected_version"],
            "reason": self.cleaned_data["reason"],
        }


class DeliveryForm(GroupedForm, StyledForm, forms.Form):
    token = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, token="", **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["token"] = token
        if token:
            password = password_field()
            password.help_text = _("Enter your password again to sign this handoff as Approved.")
            self.fields["confirm_password"] = password


class HandoffForm(DeliveryForm):
    reference = forms.CharField(
        label=_("Delivery reference"),
        max_length=120,
        help_text=format_lazy(
            "{instruction} {privacy}",
            instruction=_("Confirm this file was delivered through the agreed channel."),
            privacy=PRIVATE,
        ),
    )
    groups = (
        (
            _("Record an external delivery"),
            (("reference", "col-12"), ("confirm_password", "col-12")),
        ),
    )


class PriorDeliveryForm(DeliveryForm):
    occurred_at = forms.DateTimeField(
        label=_("Delivery time"),
        widget=forms.DateTimeInput(
            attrs={"type": "datetime-local", "step": 1}, format="%Y-%m-%dT%H:%M:%S"
        ),
        help_text=_("Enter the actual date and time from the external delivery record."),
    )
    reference = forms.CharField(label=_("Delivery reference"), max_length=120, help_text=PRIVATE)
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=format_lazy(
            "{instruction} {privacy}",
            instruction=_("Explain why this delivery is being recorded late."),
            privacy=REASON,
        ),
    )
    confirmed = forms.BooleanField(
        label=_("I confirm this exact file was already delivered to the sponsor"),
        error_messages={"required": _("Confirm that this exact file was already delivered.")},
    )
    groups = (
        (
            _("Evidence of prior delivery"),
            (
                ("occurred_at", "col-md-6"),
                ("reference", "col-md-6"),
                ("reason", "col-12"),
                ("confirmed", "col-12"),
                ("confirm_password", "col-12"),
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
        label=_("Sponsor decision"),
        choices=(
            ("", _("Choose a decision")),
            (State.ACCEPTED, State.ACCEPTED.label),
            (State.REJECTED, State.REJECTED.label),
        ),
        help_text=_("Applies to the whole file. Resolve mixed responses with the sponsor first."),
    )
    reference = forms.CharField(label=_("Response reference"), max_length=120, help_text=PRIVATE)
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=format_lazy(
            "{instruction} {privacy}", instruction=_("Required for a rejection."), privacy=REASON
        ),
    )
    groups = (
        (
            _("Record the sponsor’s response"),
            (
                ("decision", "col-md-6"),
                ("reference", "col-md-6"),
                ("reason", "col-12"),
            ),
        ),
    )


class VoidForm(GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=REASON,
    )
    groups = ((_("Void an unsent preparation"), (("reason", "col-12"),)),)


class CompareAcknowledgementForm(GroupedForm, StyledForm, forms.Form):
    file = forms.FileField(
        label=_("Acknowledgement CSV"),
        widget=forms.FileInput(attrs={"accept": ".csv"}),
        validators=[
            FileExtensionValidator(["csv"], message=_("Choose a file with the .csv extension."))
        ],
        # Translators: Keep the CSV header and the accepted and rejected values literal.
        help_text=format_lazy(
            _(
                "Use UTF-8 and the header transfer,release,status. Include 1 to {max_rows} data "
                "rows in up to 128 KiB. Use one line per frozen release ID and the status "
                "accepted or rejected. Leave out participant details and result values."
            ),
            max_rows=MAX_ROWS,
        ),
    )
    groups = ((_("Compare against the delivered file"), (("file", "col-12"),)),)

    def __init__(self, *args, edc=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.edc_header = ",".join(EDC_HEADER) if edc else ""
        if edc:
            self.fields["file"].label = _("EDC receipt CSV")
            # Translators: Keep EDC1, accepted and rejected literal.
            self.fields["file"].help_text = format_lazy(
                _(
                    "Use UTF-8 and 1 to {max_rows} data rows in up to 128 KiB. Repeat EDC1, "
                    "the transfer ID, the receipt number and the full package SHA-256 on each "
                    "line. Use one line per frozen release ID with accepted or rejected. "
                    "Leave out participant details and results."
                ),
                max_rows=MAX_ROWS,
            )

    @sensitive_variables()
    def clean_file(self):
        if list(self.files) != ["file"] or len(self.files.getlist("file")) != 1:
            raise forms.ValidationError(_("Choose one CSV file at a time."))
        return self.cleaned_data["file"].read(MAX_BYTES + 1)


class AcknowledgementReviewForm(GroupedForm, StyledForm, forms.Form):
    reason = forms.CharField(
        label=_("Review reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "Explain how you resolved these findings. Leave out names, file names, "
            "release IDs, participant details and results."
        ),
    )
    groups = ((_("Review this comparison"), (("reason", "col-12"),)),)
