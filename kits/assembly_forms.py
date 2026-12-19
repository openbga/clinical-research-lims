from collections import defaultdict

from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.forms import StyledForm
from studies.forms import reason_field

from .assembly import available_lots


class AssemblyForm(StyledForm, forms.Form):
    count = forms.IntegerField(label=gettext_lazy("Number of kits"), min_value=1, initial=1)

    def __init__(self, data, definition):
        super().__init__(data)
        lines = list(definition.lines.select_related("container"))
        stock = defaultdict(list)
        for lot in available_lots(lines).select_related("material"):
            stock[lot.material_id].append(lot)
        self.options = {}
        for line in lines:
            key = f"lot_{line.pk}"
            options = {
                f"{lot.pk}:{lot.revision}": lot
                for lot in stock[line.material_id]
                if lot.quantity >= line.quantity and lot.material.unit == line.unit
            }
            self.options[line.pk] = options
            container = line.container
            item = (
                f"{container.test_code} · {container.specimen_type}"
                if container
                else _("Additional component")
            )
            choices = []
            for value, lot in options.items():
                expiry = lot.expiry or _("No expiry date")
                choices.append((value, f"{lot.number} · {expiry} · {lot.quantity} {line.unit}"))
            if choices and self.is_bound and self.data.get(key) not in options:
                # A stale selection must not silently switch lots on resubmission.
                choices.insert(0, ("", _("Lot number")))
            self.fields[key] = forms.ChoiceField(
                label=f"{item} · {line.code} · {line.description} · {line.quantity} {line.unit}",
                choices=choices or [("", _("No eligible lot"))],
                initial=next(iter(options), None),
                widget=forms.Select(attrs={"class": "form-select"}),
                error_messages={"invalid_choice": _("This lot changed. Choose a lot again.")},
            )

    def choices_by_line(self):
        return {pk: options[self.cleaned_data[f"lot_{pk}"]] for pk, options in self.options.items()}


class Reason(StyledForm, forms.Form):
    reason = reason_field()
