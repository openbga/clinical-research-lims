from django import forms
from django.core.validators import FileExtensionValidator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.debug import sensitive_variables

from accounts.confirmation import password_field
from core.forms import StyledForm
from core.lookups import RemoteSelect
from studies.forms import StudyScopeFilter
from studies.models import ResultFormat, Study

from . import csv_entry
from .models import ATTEMPT_CHOICES, MAX_QUALITATIVE, Decision, Quality, RepeatReason
from .selectors import State


class WorklistFilter(StudyScopeFilter):
    state = forms.ChoiceField(
        label=_("Status"), choices=[("", _("All statuses")), *State.choices], required=False
    )


class InstrumentFilter(StudyScopeFilter):
    study = forms.ModelChoiceField(
        label=_("Study"),
        queryset=Study.objects.none(),
        required=False,
        empty_label=_("All studies"),
        widget=RemoteSelect("instrument-history-studies"),
    )
    status = forms.ChoiceField(
        label=_("Status"), choices=[("", _("All statuses")), *ATTEMPT_CHOICES], required=False
    )


class RequestForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    expected_sequence = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    token = forms.CharField(widget=forms.HiddenInput, max_length=64, strip=False)

    def __init__(self, *args, legacy_post=False, **kwargs):
        super().__init__(*args, **kwargs)
        if legacy_post:
            # The original singleton form submitted only the revision. The service
            # still checks that the disposition sequence is zero under lock.
            del self.fields["expected_sequence"], self.fields["token"]

    @sensitive_variables()
    def submitted_text(self):
        """Only the visible input, with the original precision and translated choices."""
        submitted = []
        for field in self.visible_fields():
            if isinstance(field.field.widget, forms.PasswordInput):
                continue
            text = self.data.get(field.html_name)
            if text:
                if isinstance(field.field, forms.ChoiceField):
                    text = dict(field.field.choices).get(text, text)
                submitted.append((field.label, text))
        return submitted


class EntryForm(RequestForm):
    value = forms.CharField(
        label=_("Result value"),
        widget=forms.NumberInput,
        max_length=26,
        help_text=_(
            "Use a decimal point. Include trailing zeros to record the reported precision."
        ),
    )
    qc = forms.ChoiceField(
        label=_("Quality control"),
        choices=[("", _("Choose a disposition")), *Quality.choices],
        help_text=_("Only a passed result goes to independent review."),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("Required for a hold or a new revision. Leave out identifying details."),
    )

    def __init__(self, *args, requirement, latest, restricted_repeat=False, **kwargs):
        super().__init__(*args, **kwargs)
        if requirement.result_format == ResultFormat.CODED:
            self.fields["value"] = forms.ChoiceField(
                label=_("Result value"),
                widget=forms.Select(attrs={"class": "vr-break-anywhere"}),
                choices=[
                    ("", _("Choose a code")),
                    *((code, code) for code in requirement.allowed_codes),
                ],
                error_messages={"invalid_choice": _("Choose a code from this test’s list.")},
                help_text=_("Choose the exact code from this protocol version."),
            )
        elif requirement.result_format == ResultFormat.QUALITATIVE:
            # A textarea preserves line breaks in pasted input for server validation.
            self.fields["value"] = forms.CharField(
                label=_("Result value"),
                strip=False,
                max_length=MAX_QUALITATIVE,
                widget=forms.Textarea(
                    attrs={"rows": 2, "autocomplete": "off", "spellcheck": "false"}
                ),
                help_text=_(
                    "Use one line of up to 100 characters. Leave out identifying details and "
                    "treatment assignments. Do not start with =, +, - or @."
                ),
            )
        else:
            self.fields["value"].widget.attrs["unit"] = requirement.unit
        self.fields["reason"].required = latest is not None
        if restricted_repeat:
            self.fields["measured_before_instruction"] = forms.BooleanField(
                label=_(
                    "I confirm the repeat measurement was completed "
                    "before the disposition instruction."
                )
            )


class RepeatForm(RequestForm):
    category = forms.ChoiceField(
        label=_("Repeat reason"),
        choices=[("", _("Choose a repeat reason.")), *RepeatReason.choices],
    )
    note = forms.CharField(
        label=_("Reference or note"),
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off", "spellcheck": "false"}),
        help_text=_(
            "For a sponsor request, give the reference. For Other, explain why. "
            "Leave out identifying details."
        ),
    )


class ReviewForm(RequestForm):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    decision = forms.ChoiceField(
        label=_("Decision"),
        choices=[("", _("Choose a decision")), *Decision.choices],
        help_text=_("Release makes this revision available for a sponsor transfer."),
    )
    reason = forms.CharField(
        label=_("Reason"),
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_("Required when returning a result. Leave out identifying details."),
    )

    def __init__(self, *args, observations=(), signing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if observations:
            self.fields["decision"].help_text = _(
                "For release, choose an observation. For a return, leave it blank."
            )
            self.fields["reported_id"] = forms.TypedChoiceField(
                label=_("Reported observation"),
                coerce=int,
                required=False,
                empty_value=None,
                choices=[
                    ("", "—"),
                    *((str(row.pk), row.observation_label) for row in observations),
                ],
                widget=forms.Select(attrs={"class": "vr-break-anywhere"}),
            )
            self.fields["reason"].required = True
            self.fields["reason"].help_text = _(
                "Justify your choice or explain the return. Leave out identifying details."
            )
            self.order_fields(["decision", "reported_id", "reason"])
        if signing:
            password = password_field()
            password.required = False
            password.help_text = _(
                "For Release, enter your password again to sign the reported value as Approved. "
                "Leave it blank for a return."
            )
            self.fields["confirm_password"] = password


class DispositionForm(RequestForm):
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off", "spellcheck": "false"}),
        help_text=_(
            "Explain this decision. Leave out identifying details and treatment assignments."
        ),
    )


class ImportForm(StyledForm, forms.Form):
    study = forms.ModelChoiceField(
        label=_("Study"),
        queryset=Study.objects.none(),
        empty_label=_("Choose a study"),
        widget=RemoteSelect("result-entry-studies"),
        help_text=_("Choose an open study. Every specimen in the file must belong to it."),
    )
    file = forms.FileField(
        label=_("CSV file"),
        widget=forms.FileInput(attrs={"accept": ".csv"}),
        validators=[
            FileExtensionValidator(["csv"], message=_("Choose a file with the .csv extension."))
        ],
        help_text=_("Use UTF-8. Include up to 100 result rows in a file of at most 128 KiB."),
    )

    def __init__(self, *args, studies, instrument=False, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["study"]
        if instrument:
            field.widget = RemoteSelect("instrument-entry-studies", attrs=field.widget.attrs)
        field.queryset = studies

    def clean_file(self):
        if len(self.files.getlist("file")) != 1:
            raise forms.ValidationError(_("Choose one CSV file at a time."))
        if "study" not in self.cleaned_data:
            return None
        return self.cleaned_data["file"].read(csv_entry.MAX_BYTES + 1)


class ConfirmImportForm(StyledForm, forms.Form):
    preview = forms.CharField(widget=forms.HiddenInput, max_length=csv_entry.MAX_TOKEN)


@sensitive_variables()
def discard_uploads(request):
    """The exception reporter lists filenames separately from sensitive POST fields."""
    for _name, uploads in request.FILES.lists():
        for upload in uploads:
            upload.close()
    request.FILES.clear()
