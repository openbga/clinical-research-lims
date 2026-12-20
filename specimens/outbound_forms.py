from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from studies.forms import reason_field
from studies.models import Requirement

from .forms import CODES_ONLY, DATETIME, SHORT_NOTE, SpecimenForm

ONE_PER_LINE = _("Enter one barcode per line, exactly as shown.")


class BarcodesField(forms.CharField):
    widget = forms.Textarea

    def to_python(self, value):
        return [line.strip() for line in super().to_python(value).splitlines() if line.strip()]


class PackForm(SpecimenForm):
    site_code = forms.CharField(label=_("Study site code"), max_length=40)
    condition = forms.ChoiceField(
        label=_("Required condition"), choices=[("", "—"), *Requirement.StorageCondition.choices]
    )
    barcodes = BarcodesField(label=_("Barcodes"), help_text=ONE_PER_LINE, widget=SHORT_NOTE)


class DispatchForm(SpecimenForm):
    courier_reference = forms.CharField(
        label=_("Courier reference"), max_length=120, help_text=CODES_ONLY
    )
    occurred_at = forms.DateTimeField(
        label=_("Dispatch time"), widget=DATETIME, initial=timezone.now
    )
    confirm = forms.BooleanField(label=_("I dispatched all containers on this pick list."))


class ReceiptForm(SpecimenForm):
    reference = forms.CharField(label=_("Reply reference"), max_length=120, help_text=CODES_ONLY)
    missing = BarcodesField(
        label=_("Missing barcodes"), required=False, help_text=ONE_PER_LINE, widget=SHORT_NOTE
    )
    damaged = BarcodesField(
        label=_("Damaged barcodes"), required=False, help_text=ONE_PER_LINE, widget=SHORT_NOTE
    )
    confirm = forms.BooleanField(
        label=_("The recipient confirmed all other containers arrived intact.")
    )


class ReasonForm(SpecimenForm):
    reason = reason_field()
