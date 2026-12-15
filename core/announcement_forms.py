from django import forms
from django.utils import timezone
from django.utils.text import format_lazy
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .announcements import AUDIENCES, BODY_LIMIT, STATES
from .models import Announcement

DATETIME = forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M")
AUDIENCE_CHOICES = [
    ("sign_in", gettext_lazy("Sign-in page (public: anyone can read it before signing in)")),
    ("staff", gettext_lazy("Staff dashboard")),
    ("clients", gettext_lazy("Client portal home page")),
]
PAGE_SIZES = [
    (size, format_lazy(gettext_lazy("{count} rows"), count=size)) for size in (25, 50, 100)
]


class AnnouncementForm(forms.ModelForm):
    """Post or change an announcement; core.announcements applies the same rules on save."""

    audiences = forms.MultipleChoiceField(
        label=gettext_lazy("Show on"),
        choices=AUDIENCE_CHOICES,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        error_messages={
            "required": gettext_lazy("Choose at least one place to show this announcement.")
        },
        help_text=gettext_lazy(
            "Each place shows the announcements that are current for it, newest first. "
            "Keep confidential and client information out of anything shown on the sign-in page."
        ),
    )
    groups = (
        (gettext_lazy("Announcement"), ["title", "body", "tone"]),
        (gettext_lazy("Where and when"), ["audiences", "starts_at", "ends_at"]),
    )

    class Meta:
        model = Announcement
        fields = ["title", "body", "tone", "starts_at", "ends_at"]
        labels = {
            "title": gettext_lazy("Title"),
            "body": gettext_lazy("Message"),
            "tone": gettext_lazy("Importance"),
            "starts_at": gettext_lazy("Show from"),
            "ends_at": gettext_lazy("Show until"),
        }
        help_texts = {
            "body": format_lazy(
                gettext_lazy(
                    "Plain text, at most {limit} characters. Line breaks are kept. Words between "
                    "double asterisks, such as **closed today**, show in bold; other formatting "
                    "and links are shown as typed."
                ),
                limit=BODY_LIMIT,
            ),
            "tone": gettext_lazy(
                "Important announcements are marked Important and use the warning colours."
            ),
            "starts_at": gettext_lazy(
                "Laboratory local time. A later time schedules the announcement."
            ),
            "ends_at": gettext_lazy(
                "Optional. Leave blank to show the announcement until it is withdrawn."
            ),
        }
        widgets = {
            "body": forms.Textarea(attrs={"rows": 7}),
            "starts_at": DATETIME,
            "ends_at": DATETIME,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["audiences"] = [
                key for key, (field, _label) in AUDIENCES.items() if getattr(self.instance, field)
            ]
        else:
            self.initial.setdefault("starts_at", timezone.now())

    def grouped(self):
        return [(legend, [self[name] for name in names]) for legend, names in self.groups]

    def clean(self):
        data = super().clean()
        starts, ends = data.get("starts_at"), data.get("ends_at")
        if starts and ends and ends <= starts:
            self.add_error("ends_at", _("Show until must be later than Show from."))
        chosen = data.get("audiences") or []
        for key, (field, _label) in AUDIENCES.items():
            setattr(self.instance, field, key in chosen)
        return data


class AnnouncementFilterForm(forms.Form):
    """List filters. Invalid input is reported and never widened."""

    q = forms.CharField(
        label=gettext_lazy("Search"),
        required=False,
        max_length=200,
        widget=forms.SearchInput(attrs={"placeholder": gettext_lazy("Title or message")}),
    )
    state = forms.ChoiceField(
        label=gettext_lazy("Status"),
        required=False,
        choices=[
            ("", gettext_lazy("Any status")),
            *((key, label) for key, (label, _) in STATES.items()),
        ],
    )
    audience = forms.ChoiceField(
        label=gettext_lazy("Shown on"),
        required=False,
        choices=[
            ("", gettext_lazy("Anywhere")),
            *((key, label) for key, (_, label) in AUDIENCES.items()),
        ],
    )
    per_page = forms.TypedChoiceField(
        label=gettext_lazy("Rows per page"), choices=PAGE_SIZES, coerce=int, required=False
    )
    sort = forms.CharField(required=False, widget=forms.HiddenInput())
