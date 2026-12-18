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


class ResultFilter(SearchFilter):
    participant = forms.ChoiceField(label=_("Participant code"), required=False)
    visit = forms.ChoiceField(label=_("Visit"), required=False)
    date_ranges = ("released",)
    released_from = forms.DateField(label=_("Released from"), required=False)
    released_to = forms.DateField(label=_("Released to"), required=False)

    def __init__(self, *args, rows, **kwargs):
        super().__init__(*args, **kwargs)
        # Search these authorized labels locally. Only the keys travel in filter URLs,
        # never participant codes or typed text from a remote option lookup.
        participants = (
            rows.values_list(
                "specimen__visit__participant_id",
                "specimen__visit__participant__code",
                "specimen__visit__participant__study__code",
                "specimen__visit__participant__site__name",
            )
            .distinct()
            .order_by("specimen__visit__participant__code", "specimen__visit__participant_id")
        )
        self.fields["participant"].choices = [
            ("", _("All participants")),
            *((str(pk), f"{code} · {study} · {site}") for pk, code, study, site in participants),
        ]
        plans = (
            rows.values_list(
                "specimen__visit__plan_id",
                "specimen__visit__plan__name",
                "specimen__visit__plan__timepoint",
                "specimen__visit__participant__study__code",
                "specimen__visit__plan__protocol__label",
            )
            .distinct()
            .order_by("specimen__visit__plan__name", "specimen__visit__plan_id")
        )
        self.fields["visit"].choices = [
            ("", _("All visits")),
            *((str(pk), " · ".join(filter(None, labels))) for pk, *labels in plans),
        ]
