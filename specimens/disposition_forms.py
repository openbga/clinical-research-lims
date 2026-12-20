"""Keep scope explicit. An omitted code must never widen an instruction."""

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from studies.forms import DATE, reason_field

from .forms import CODES_ONLY, DATETIME, SpecimenForm
from .models import DispositionInstruction, RetentionRule, Specimen


class RetentionForm(SpecimenForm):
    expected_previous = forms.IntegerField(widget=forms.HiddenInput, required=False)
    agreement = forms.CharField(
        label=_("Agreement reference"), max_length=120, help_text=CODES_ONLY
    )
    kind = forms.ChoiceField(
        label=_("Retention rule"), choices=[("", "—"), *RetentionRule.Kind.choices]
    )
    until = forms.DateField(label=_("Retain until"), required=False, widget=DATE)
    years = forms.IntegerField(label=_("Years after study lock"), min_value=1, required=False)
    reason = reason_field()

    def __init__(self, data, previous):
        initial = {}
        if previous:
            initial = {
                key: getattr(previous, key) for key in ("agreement", "kind", "until", "years")
            }
            initial["expected_previous"] = previous.pk
        super().__init__(data, initial=initial)
        if not previous:
            del self.fields["reason"]


class InstructionForm(SpecimenForm):
    source = forms.ChoiceField(
        label=_("Source"), choices=[("", "—"), *DispositionInstruction.Source.choices]
    )
    reference = forms.CharField(
        label=_("Instruction reference"), max_length=120, help_text=CODES_ONLY
    )
    scope = forms.ChoiceField(
        label=_("Scope"),
        choices=[
            ("", "—"),
            ("study", _("Whole study")),
            ("site", _("Study site code")),
            ("participant", _("Participant code")),
        ],
    )
    code = forms.CharField(
        label=_("Site or participant code"),
        max_length=40,
        required=False,
        help_text=_("Leave blank for the whole study."),
    )
    specimen_types = forms.MultipleChoiceField(
        label=_("Specimen types"), required=False, help_text=_("Leave blank to include all types.")
    )
    action = forms.ChoiceField(
        label=_("Action"), choices=[("", "—"), *DispositionInstruction.Action.choices]
    )
    destination = forms.CharField(
        label=_("Destination"),
        max_length=120,
        required=False,
        help_text=_("For shipment only. Use a destination code or organization name."),
    )

    def __init__(self, data, study, notice):
        super().__init__(data)
        self.study = study
        if notice:
            for field in ("source", "scope", "code"):
                del self.fields[field]
        containers = Specimen.objects.filter(
            visit__participant__study=study,
            status__in=(Specimen.Status.ACCEPTED, Specimen.Status.ALIQUOT),
        )
        if notice:
            containers = containers.filter(visit__participant_id=notice.participant_id)
        types = (
            containers.order_by("specimen_type").values_list("specimen_type", flat=True).distinct()
        )
        self.fields["specimen_types"].choices = [(t, t) for t in types]

    def clean(self):
        data = super().clean()
        scope = data.pop("scope", None)
        code = data.pop("code", "")
        if scope == "study" and code:
            self.add_error("code", _("Leave blank for the whole study."))
        elif scope in ("participant", "site"):
            records = self.study.participants if scope == "participant" else self.study.study_sites
            pk = records.filter(code=code).values_list("pk", flat=True).first()
            if pk is None:
                self.add_error("code", _("Enter the exact code for this scope in this study."))
            else:
                data[f"{scope}_id"] = pk
        return data


class ExecutionForm(SpecimenForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    occurred_at = forms.DateTimeField(
        label=_("Disposition time"), widget=DATETIME, initial=timezone.now
    )
    witness = forms.CharField(
        label=_("Witness code"), max_length=120, required=False, help_text=CODES_ONLY
    )
    method = forms.CharField(label=_("Destruction method"), max_length=120, required=False)
    confirm = forms.BooleanField(label=_("I carried out this action on the container shown."))

    def __init__(self, data, item):
        super().__init__(data, initial={"expected_revision": item.specimen.revision})
        if item.instruction.action != DispositionInstruction.Action.DESTROY:
            del self.fields["witness"], self.fields["method"]
