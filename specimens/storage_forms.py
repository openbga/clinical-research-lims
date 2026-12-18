from django import forms
from django.utils.translation import gettext_lazy as _

from studies.forms import reason_field
from studies.models import Requirement, validate_code

from .forms import SpecimenForm


class UnitForm(SpecimenForm):
    code = forms.CharField(label=_("Unit code"), max_length=32, validators=[validate_code])
    name = forms.CharField(label=_("Name"), max_length=80)
    condition = forms.ChoiceField(
        label=_("Storage condition"), choices=[("", "—"), *Requirement.StorageCondition.choices]
    )


class BoxForm(SpecimenForm):
    code = forms.CharField(label=_("Box code"), max_length=32, validators=[validate_code])
    rows = forms.IntegerField(label=_("Rows"), min_value=1, max_value=100)
    columns = forms.IntegerField(label=_("Columns"), min_value=1, max_value=100)


class RetireForm(SpecimenForm):
    reason = reason_field()
