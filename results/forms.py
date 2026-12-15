from django import forms
from django.core.validators import FileExtensionValidator

from core.forms import SearchFilter, StyledForm
from core.lookups import RemoteSelect
from studies.models import Study

from . import csv_entry
from .models import Decision, Quality
from .selectors import State


class WorklistFilter(SearchFilter):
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
        self.fields["value"].widget.attrs["unit"] = specimen.requirement.unit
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
        widget=RemoteSelect("staff-studies"),
        help_text="Every specimen in the file must belong to this study.",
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
