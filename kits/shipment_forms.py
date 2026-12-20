from django import forms
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from clients.models import ClientSite
from core.concurrency import protect_form
from core.forms import GroupedForm, SearchFilter, StyledForm
from core.lookups import LOOKUPS, RemoteSelect, RemoteSelectMultiple
from studies.forms import DATE, StudyScopeFilter
from studies.models import StudySite

from .models import AssembledKit, ShipmentOutcome
from .shipments import available_kits

STATES = {
    "sent": gettext_lazy("Sent"),
    "confirmed": gettext_lazy("Confirmed"),
    "problems": gettext_lazy("Confirmed with problems"),
}


class IncomingFilter(SearchFilter):
    status = forms.ChoiceField(
        label=gettext_lazy("Status"),
        required=False,
        choices=[("", gettext_lazy("All statuses")), *STATES.items()],
    )


class ShipmentFilter(StudyScopeFilter, IncomingFilter):
    site = forms.ModelChoiceField(
        label=gettext_lazy("Site"),
        queryset=ClientSite.objects.none(),
        required=False,
        empty_label=gettext_lazy("All sites"),
        widget=RemoteSelect("kit-sites"),
    )

    def __init__(self, data, *, studies):
        super().__init__(data, studies=studies)
        self.fields["site"].queryset = (
            ClientSite.objects.filter(studies__in=studies).select_related("client").distinct()
        )
        self.fields["status"].choices = [
            *self.fields["status"].choices,
            ("overdue", _("Confirmation overdue")),
            ("open", _("Unresolved problems")),
        ]


class DestinationForm(StyledForm, forms.Form):
    site = forms.ModelChoiceField(
        label=gettext_lazy("Study site"),
        queryset=StudySite.objects.none(),
        widget=RemoteSelect("kit-destinations"),
    )

    def __init__(self, data, sites):
        super().__init__(data)
        self.fields["site"].queryset = sites
        self.fields["site"].label_from_instance = LOOKUPS["kit-destinations"].label


class KitSelect(RemoteSelectMultiple):
    definition_id = None

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?study={self.study_id}"
        if self.definition_id:
            attrs["data-vr-lookup"] += f"&definition={self.definition_id}"
        return attrs


class SendForm(StyledForm, forms.Form):
    kits = forms.ModelMultipleChoiceField(
        label=gettext_lazy("Kit codes"),
        queryset=AssembledKit.objects.none(),
        widget=KitSelect("ready-kits"),
        help_text=gettext_lazy(
            "Choose checked kits by code. Each choice shows the kit version and expiry date."
        ),
        error_messages={
            "invalid_choice": gettext_lazy("A kit is unavailable. Check the codes again.")
        },
    )
    reference = forms.CharField(label=gettext_lazy("Courier reference"), max_length=120)
    dispatched_at = forms.DateTimeField(
        label=gettext_lazy("Dispatch time"),
        initial=timezone.now,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )

    def __init__(self, data, user, link, *, definition_id=None):
        super().__init__(data)
        protect_form(self, link.site)
        field = self.fields["kits"]
        field.widget.study_id = link.study_id
        field.queryset = (
            available_kits(user)
            .filter(batch__definition__study=link.study)
            .select_related("batch__definition")
        )
        if definition_id:
            field.widget.definition_id = definition_id
            field.queryset = field.queryset.filter(batch__definition_id=definition_id)
        field.label_from_instance = LOOKUPS["ready-kits"].label


class ReceiptForm(GroupedForm, StyledForm, forms.Form):
    received_on = forms.DateField(
        label=gettext_lazy("Date received"), widget=DATE, initial=timezone.localdate
    )

    def __init__(self, data, items):
        super().__init__(data)
        self.items = items
        self.groups = [(_("Receipt"), [("received_on", "col-md-6")])]
        for item in items:
            state, note = f"state_{item.pk}", f"note_{item.pk}"
            self.fields[state] = forms.ChoiceField(
                label=_("Condition"),
                choices=[("", _("Choose a condition")), *ShipmentOutcome.State.choices],
                widget=forms.Select(attrs={"class": "form-select"}),
            )
            self.fields[note] = forms.CharField(
                label=_("Note"),
                max_length=500,
                required=False,
                widget=forms.TextInput(attrs={"class": "form-control"}),
            )
            self.groups.append((item.kit.code, [(state, "col-md-4"), (note, "col-md-8")]))

    def clean(self):
        data = super().clean()
        outcomes = {}
        for item in self.items:
            state, note = f"state_{item.pk}", f"note_{item.pk}"
            if state not in data or note not in data:
                continue
            if data[state] != ShipmentOutcome.State.RECEIVED and not data[note]:
                self.add_error(note, _("Explain what was missing or damaged."))
                continue
            outcomes[item.pk] = (data[state], data[note])
        data["outcomes"] = outcomes
        return data


class ResolutionForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label=gettext_lazy("Resolution"), max_length=500, widget=forms.Textarea(attrs={"rows": 3})
    )
