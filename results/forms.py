from django import forms
from django.core.validators import FileExtensionValidator

from core.forms import StyledForm
from core.lookups import RemoteSelect
from studies.forms import StudyScopeFilter
from studies.models import ResultFormat, Study

from . import csv_entry
from .models import MAX_QUALITATIVE, Decision, Quality
from .selectors import State


class WorklistFilter(StudyScopeFilter):
    state = forms.ChoiceField(
        label="Status", choices=[("", "All statuses"), *State.choices], required=False
    )


class EntryForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    value = forms.CharField(
        label="Result value",
        widget=forms.NumberInput,
        max_length=26,
        help_text="Use a decimal point. Include trailing zeros to record the reported precision.",
    )
    qc = forms.ChoiceField(
        label="Quality control",
        choices=[("", "Choose a disposition"), *Quality.choices],
        help_text="Only a passed result goes to independent review.",
    )
    reason = forms.CharField(
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Required for a hold or a new revision. Leave out identifying details.",
    )

    def __init__(self, *args, specimen, latest, **kwargs):
        super().__init__(*args, **kwargs)
        requirement = specimen.requirement
        if requirement.result_format == ResultFormat.CODED:
            self.fields["value"] = forms.ChoiceField(
                label="Result value",
                widget=forms.Select(attrs={"class": "vr-break-anywhere"}),
                choices=[
                    ("", "Choose a code"),
                    *((code, code) for code in requirement.allowed_codes),
                ],
                error_messages={"invalid_choice": "Choose a code from this test’s list."},
                help_text="Choose the exact code from this protocol version.",
            )
        elif requirement.result_format == ResultFormat.QUALITATIVE:
            # A textarea preserves line breaks in pasted input for server validation.
            self.fields["value"] = forms.CharField(
                label="Result value",
                strip=False,
                max_length=MAX_QUALITATIVE,
                widget=forms.Textarea(
                    attrs={"rows": 2, "autocomplete": "off", "spellcheck": "false"}
                ),
                help_text=(
                    "Use one line of up to 100 characters. Leave out identifying details and "
                    "treatment assignments. Do not start with =, +, - or @."
                ),
            )
        else:
            self.fields["value"].widget.attrs["unit"] = requirement.unit
        self.fields["reason"].required = latest is not None
        self.initial["expected_revision"] = latest.revision if latest else 0


class ReviewForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    decision = forms.ChoiceField(
        choices=[("", "Choose a decision"), *Decision.choices],
        help_text="Release makes this revision available for a sponsor transfer.",
    )
    reason = forms.CharField(
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Required when returning a result. Leave out identifying details.",
    )


class ImportForm(StyledForm, forms.Form):
    study = forms.ModelChoiceField(
        queryset=Study.objects.none(),
        empty_label="Choose a study",
        widget=RemoteSelect("result-entry-studies"),
        help_text="Choose an open study. Every specimen in the file must belong to it.",
    )
    file = forms.FileField(
        label="CSV file",
        widget=forms.FileInput(attrs={"accept": ".csv"}),
        validators=[
            FileExtensionValidator(["csv"], message="Choose a file with the .csv extension.")
        ],
        help_text="Use UTF-8. Include up to 100 result rows in a file of at most 128 KiB.",
    )

    def __init__(self, *args, studies, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study"].queryset = studies

    def clean_file(self):
        if len(self.files.getlist("file")) != 1:
            raise forms.ValidationError("Choose one CSV file at a time.")
        return self.cleaned_data["file"].read(csv_entry.MAX_BYTES + 1)


class ConfirmImportForm(StyledForm, forms.Form):
    preview = forms.CharField(widget=forms.HiddenInput, max_length=csv_entry.MAX_TOKEN)
