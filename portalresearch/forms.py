"""The site's authorized visit list. Dispatch and replies use the specimen forms."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms import SearchFilter
from studies.models import Visit


class VisitFilter(SearchFilter):
    status = forms.ChoiceField(
        label=_("Status"),
        required=False,
        choices=(
            ("", _("All visits")),
            ("reply", _("Reply needed")),
            ("awaiting", _("Awaiting dispatch")),
            ("declared", _("Manifest recorded")),
            (Visit.Status.MISSED, Visit.Status.MISSED.label),
            (Visit.Status.CANCELLED, Visit.Status.CANCELLED.label),
        ),
    )
    date_ranges = ("scheduled",)
    scheduled_from = forms.DateField(label=_("Scheduled from"), required=False)
    scheduled_to = forms.DateField(label=_("Scheduled to"), required=False)
