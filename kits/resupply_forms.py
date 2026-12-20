from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms import REASON_HELP, SearchFilter, StyledForm
from studies.forms import DATE

from .models import KitDiscard
from .shipments import shipment_limit


class StockFilter(SearchFilter):
    stock = forms.ChoiceField(
        label=_("Stock"),
        required=False,
        choices=[("", _("All stock")), ("short", _("Shortages")), ("open", _("Open requests"))],
    )


class ReasonForm(StyledForm, forms.Form):
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )


class MinimumForm(ReasonForm):
    quantity = forms.IntegerField(label=_("Minimum"), min_value=0, max_value=2147483647)
    expected_id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    field_order = ["quantity", "reason"]


class DiscardForm(ReasonForm):
    code = forms.CharField(
        label=_("Kit code"),
        max_length=13,
        help_text=_("Check the code on the kit against Incoming kits."),
    )
    kind = forms.ChoiceField(
        label=_("Category"), choices=[("", _("Choose a category")), *KitDiscard.Kind.choices]
    )
    field_order = ["code", "kind", "reason"]


class RequestForm(StyledForm, forms.Form):
    quantity = forms.IntegerField(
        label=_("Quantity"), min_value=1, max_value=shipment_limit() or 2147483647
    )
    needed_by = forms.DateField(label=_("Needed by"), widget=DATE)
    note = forms.CharField(
        label=_("Note"), max_length=500, required=False, widget=forms.Textarea(attrs={"rows": 3})
    )
