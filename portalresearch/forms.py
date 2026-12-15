"""The site's authorized visit list. Dispatch and replies use the specimen forms."""

from django import forms

from core.forms import SearchFilter
from studies.models import Visit


class VisitFilter(SearchFilter):
    status = forms.ChoiceField(
        label="Status",
        required=False,
        choices=(
            ("", "All visits"),
            ("reply", "Reply needed"),
            ("awaiting", "Awaiting dispatch"),
            ("declared", "Manifest recorded"),
            (Visit.Status.MISSED, Visit.Status.MISSED.label),
            (Visit.Status.CANCELLED, Visit.Status.CANCELLED.label),
        ),
    )
    date_ranges = ("scheduled",)
    scheduled_from = forms.DateField(label="Scheduled from", required=False)
    scheduled_to = forms.DateField(label="Scheduled to", required=False)
