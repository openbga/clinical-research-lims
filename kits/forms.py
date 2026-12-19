from decimal import Decimal

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.concurrency import record_token
from core.forms import StyledForm
from studies.forms import DATE, reason_field
from studies.models import validate_code

from .models import Lot


class MaterialForm(StyledForm, forms.Form):
    code = forms.CharField(label=_("Material code"), max_length=40, validators=[validate_code])
    description = forms.CharField(label=_("Description"), max_length=160)
    unit = forms.CharField(
        label=_("Unit"), max_length=32, help_text=_("The unit is fixed after the first lot.")
    )
    storage = forms.CharField(label=_("Storage condition"), max_length=100)
    expires = forms.BooleanField(
        label=_("Requires an expiry date"),
        required=False,
        initial=True,
        help_text=_("The expiry rule is fixed after the first lot."),
    )


class CorrectMaterialForm(MaterialForm):
    reason = reason_field()


class ReceiptForm(StyledForm, forms.Form):
    number = forms.CharField(label=_("Lot number"), max_length=64)
    received = forms.DateField(label=_("Date received"), widget=DATE, initial=timezone.localdate)
    expiry = forms.DateField(label=_("Expiry date"), widget=DATE, required=False)
    reference = forms.CharField(label=_("Supplier reference"), max_length=100)


def quantity_field(label):
    return forms.DecimalField(
        label=label,
        decimal_places=3,
        max_digits=16,
        min_value=Decimal("0"),
        widget=forms.NumberInput(attrs={"inputmode": "decimal"}),
    )


class ReceiveForm(ReceiptForm):
    quantity = quantity_field(_("Quantity received"))


class CorrectLotForm(ReceiptForm):
    reason = reason_field()


class AdjustForm(StyledForm, forms.Form):
    quantity = quantity_field(_("New quantity on hand"))
    reason = reason_field()


class StateForm(StyledForm, forms.Form):
    state = forms.ChoiceField(label=_("Lot status"), choices=Lot.State.choices)
    reason = reason_field()


def configure_lot_form(form, material, *, editing):
    if "quantity" in form.fields:
        form.fields["quantity"].widget.attrs["unit"] = material.unit
    if "expiry" in form.fields:
        form.fields["expiry"].required = material.expires
        if not material.expires:
            form.fields["expiry"].help_text = _("Leave blank for this material.")
    if editing:
        form.fields["material_state"] = forms.CharField(
            widget=forms.HiddenInput, initial=record_token(material)
        )
