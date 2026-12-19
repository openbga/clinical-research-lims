"""One required pair of fields per published container, independent of submitted keys."""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.forms import GroupedForm, StyledForm
from core.lookups import LOOKUPS, RemoteSelect
from studies.forms import ReasonForm, reason_field
from studies.models import validate_code

from .models import Material


class MaterialSelect(RemoteSelect):
    def optgroups(self, name, value, attrs=None):
        # The lookup sends id:revision. Restore only a still-current selection on redisplay.
        groups = super().optgroups(name, [v.partition(":")[0] for v in value], attrs)
        for _label, options, _index in groups:
            if any(option["value"] and option["value"] in value for option in options):
                return groups
        return super().optgroups(name, [], attrs)


class MaterialField(forms.ModelChoiceField):
    def __init__(self):
        super().__init__(
            label=gettext_lazy("Material"),
            queryset=Material.objects.all(),
            widget=MaterialSelect("kit-components", attrs={"class": "form-select"}),
        )

    def label_from_instance(self, obj):
        return LOOKUPS[self.widget.lookup].label(obj)

    def prepare_value(self, value):
        if isinstance(value, Material):
            return LOOKUPS[self.widget.lookup].value(value)
        return super().prepare_value(value)

    def to_python(self, value):
        if not value:
            return None
        material = super().to_python(value.partition(":")[0])
        if material is None or self.prepare_value(material) != value:
            raise forms.ValidationError(_("The material changed. Choose it again."))
        return material


def quantity():
    return forms.DecimalField(
        label=gettext_lazy("Quantity"),
        max_digits=16,
        decimal_places=3,
        min_value=Decimal("0.001"),
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "class": "form-control"}),
    )


class ComponentForm(ReasonForm):
    field_order = ["material", "quantity", "reason"]
    material = MaterialField()
    quantity = quantity()


class DefinitionForm(GroupedForm, StyledForm, forms.Form):
    code = forms.CharField(
        label=gettext_lazy("Kit code"), max_length=40, validators=[validate_code]
    )
    agreement = forms.CharField(label=gettext_lazy("Sponsor agreement reference"), max_length=120)
    reason = reason_field()

    def __init__(self, data, *, containers):
        super().__init__(data)
        self.containers = containers
        self.groups = [(_("Kit details"), [("code", "col-md-4"), ("agreement", "col-md-8")])]
        for item in containers:
            material_key, quantity_key = f"material_{item.pk}", f"quantity_{item.pk}"
            self.fields[material_key] = MaterialField()
            self.fields[quantity_key] = quantity()
            condition = item.get_storage_condition_display() or _("Not specified")
            self.groups.append(
                (
                    f"{item.test_code} · {item.specimen_type} · {condition}",
                    [(material_key, "col-md-8"), (quantity_key, "col-md-4")],
                )
            )
        self.groups.append((_("History"), [("reason", "col-12")]))

    def values(self):
        data = self.cleaned_data
        return {
            "code": data["code"],
            "agreement": data["agreement"],
            "reason": data["reason"],
            "containers": {
                item.pk: (data[f"material_{item.pk}"], data[f"quantity_{item.pk}"])
                for item in self.containers
            },
        }
