"""Form building blocks shared by every app: Bootstrap control classes, sectioned layouts, the
staff picker and the list filter base. Templates: includes/grouped_fields.html renders a
GroupedForm; core/record_form.html is the create and edit page around one."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from core.lookups import RemoteSelect

REASON_HELP = gettext_lazy("Kept with the change in the record's history.")


class CompleteInput(forms.BoundField):
    """Pass the entire input to the validator, including values pasted or scanned.

    A browser can silently cut off the end of a decimal or barcode at maxlength. An
    overlong entry must come back as an error, never as a different valid observation.
    This runs when binding the field so it covers dynamically added manifest rows too.
    """

    def build_widget_attrs(self, attrs, widget=None):
        widget = widget or self.field.widget
        attrs = super().build_widget_attrs(attrs, widget)
        if "maxlength" in widget.attrs and isinstance(
            widget, (forms.TextInput, forms.Textarea, forms.NumberInput)
        ):
            attrs["maxlength"] = False
        return attrs


class StyledForm:
    bound_field_class = CompleteInput

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                css = "form-check-input"
            else:
                css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs.setdefault("class", css)


class GroupedForm:
    """Sections for includes/grouped_fields.html:
    ((legend, ((field name, column class), ...)), ...).

    A field the form does not have is skipped, so create and edit forms share one layout."""

    groups = ()

    def grouped(self):
        out = []
        for legend, layout in self.groups:
            fields = [(self[name], css) for name, css in layout if name in self.fields]
            if fields:
                out.append((legend, fields))
        return out


class StaffChoiceField(forms.ModelChoiceField):
    """Active laboratory accounts; a client portal account is never offered."""

    def __init__(self, **kwargs):
        kwargs.setdefault(
            "queryset",
            get_user_model()
            .objects.filter(is_active=True, client__isnull=True)
            .order_by("first_name", "last_name", "username"),
        )
        kwargs.setdefault("empty_label", gettext_lazy("Not assigned"))
        kwargs.setdefault("widget", RemoteSelect("staff"))
        super().__init__(**kwargs)

    def label_from_instance(self, user):
        return user.get_full_name() or user.get_username()


class SearchFilter(StyledForm, forms.Form):
    """Base of a list page's filter form (core.lists.list_response): free-text search plus the
    page's own fields. A pair of `<prefix>_from` / `<prefix>_to` date fields is checked in order."""

    q = forms.CharField(required=False, max_length=200, label=gettext_lazy("Search"))
    date_ranges = ()  # prefixes of the from/to date pairs this filter has

    def clean(self):
        data = super().clean()
        for prefix in self.date_ranges:
            start, end = data.get(f"{prefix}_from"), data.get(f"{prefix}_to")
            if start and end and start > end:
                self.add_error(f"{prefix}_to", _("End date must be on or after the start date."))
        return data


class ActiveFilter(SearchFilter):
    """Search plus the Active / Inactive status choice list_response understands."""

    active = forms.ChoiceField(
        required=False,
        choices=[
            ("", gettext_lazy("All statuses")),
            ("all", pgettext_lazy("status filter", "All")),
            ("yes", gettext_lazy("Active")),
            ("no", gettext_lazy("Inactive")),
        ],
        label=gettext_lazy("Status"),
    )
