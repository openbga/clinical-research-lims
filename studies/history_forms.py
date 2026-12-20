from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms import StyledForm

from .forms import MetricsPeriod
from .history import working_hours
from .history_events import KINDS, SHORTCUTS
from .models import StudyHistoryReview
from .templatetags.study_history import study_event_label


class HistoryFilters(MetricsPeriod):
    kind = forms.ChoiceField(
        label=_("Record kind"), required=False, choices=[("", _("All records")), *KINDS.items()]
    )
    account = forms.IntegerField(
        label=_("Account ID"),
        required=False,
        min_value=1,
        max_value=2**63 - 1,
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
    )
    action = forms.ChoiceField(label=_("Action"), required=False)
    shortcut = forms.ChoiceField(
        label=_("Shortcut"), required=False, choices=[("", _("All changes")), *SHORTCUTS.items()]
    )
    hours = forms.CharField(
        label=_("Outside working hours"),
        required=False,
        max_length=11,
        validators=[working_hours],
        widget=forms.TextInput(attrs={"placeholder": "HH:MM-HH:MM"}),
    )

    def __init__(self, data, *, actions):
        super().__init__(data)
        self.fields["action"].choices = [
            ("", _("All actions")),
            *((key, study_event_label(key)) for key in actions),
        ]


class HistoryReviewForm(StyledForm, forms.Form):
    token = forms.CharField(widget=forms.HiddenInput)
    outcome = forms.ChoiceField(
        label=_("Outcome"),
        choices=[("", _("Choose an outcome")), *StudyHistoryReview.Outcome.choices],
    )
    reference = forms.CharField(
        label=_("Follow-up reference"),
        max_length=120,
        required=False,
        help_text=_("Required for findings. Leave blank for no findings."),
    )
    note = forms.CharField(
        label=_("Review note"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=_(
            "All study managers and supervisors on this study can read this. "
            "Omit results and identifying details."
        ),
    )
