"""Staff notification forms for the revision that triggered an alert."""

from django import forms
from django.utils.translation import gettext_lazy as _

from clients.models import ClientContact
from core.forms import GroupedForm, StyledForm
from core.ids import whole_number
from core.lookups import LOOKUPS, RemoteSelect
from studies.forms import StudyScopeFilter

from .alerts import contacts_for
from .models import NotificationChannel


class AlertFilter(StudyScopeFilter):
    status = forms.ChoiceField(
        label=_("Status"),
        required=False,
        choices=[
            ("", _("To notify")),
            ("yes", _("Notified")),
            ("no", _("Not notified")),
            ("any", _("All statuses")),
        ],
    )


class ContactSelect(RemoteSelect):
    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] += f"?result={self.result_id}"
        return attrs

    def optgroups(self, name, value, attrs=None):
        # Redisplay only a still-current selection, including after a concurrent edit.
        groups = super().optgroups(name, [v.partition(":")[0] for v in value], attrs)
        if any(
            opt["value"] in value for _, options, _ in groups for opt in options if opt["value"]
        ):
            return groups
        return super().optgroups(name, [], attrs)


class ContactField(forms.ModelChoiceField):
    def prepare_value(self, value):
        if isinstance(value, ClientContact):
            return LOOKUPS[self.widget.lookup].value(value)
        return super().prepare_value(value)

    def to_python(self, value):
        if not value:
            return None
        contact = super().to_python(whole_number(value.partition(":")[0]))
        if contact is None or self.prepare_value(contact) != value:
            raise forms.ValidationError(_("Choose an active contact for this site."))
        return contact


def _yes(value):
    return value == "yes"


def _text(label):
    return forms.CharField(
        label=label,
        max_length=500,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off", "spellcheck": "false"}),
    )


class NotificationForm(GroupedForm, StyledForm, forms.Form):
    expected_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    notified = forms.TypedChoiceField(
        label=_("Status"),
        choices=[("", "—"), ("yes", _("Notified")), ("no", _("Not notified"))],
        coerce=_yes,
        help_text=_(
            "If notified, give the channel, time and read-back status. "
            "Otherwise give only the reason."
        ),
    )
    contact = ContactField(
        label=_("Contact"),
        queryset=ClientContact.objects.none(),
        required=False,
        widget=ContactSelect("alert-contacts"),
        help_text=_("Choose a contact or enter a role."),
    )
    contact_role = forms.CharField(
        label=_("Contact role"),
        required=False,
        max_length=80,
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    channel = forms.ChoiceField(
        label=_("Channel"), choices=[("", "—"), *NotificationChannel.choices], required=False
    )
    notified_at = forms.DateTimeField(
        label=_("Notification time"),
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    read_back = forms.TypedChoiceField(
        label=_("Read back"),
        required=False,
        choices=[("", "—"), ("yes", _("Yes")), ("no", _("No"))],
        coerce=_yes,
        empty_value=None,
    )
    reason = _text(_("Reason for not notifying"))
    note = _text(_("Note"))
    correction_reason = _text(_("Correction reason"))

    groups = (
        (
            _("Notification"),
            (
                ("notified", "col-12"),
                ("contact", "col-md-6"),
                ("contact_role", "col-md-6"),
                ("channel", "col-md-4"),
                ("notified_at", "col-md-5"),
                ("read_back", "col-md-3"),
                ("reason", "col-12"),
                ("note", "col-12"),
                ("correction_reason", "col-12"),
            ),
        ),
    )

    def __init__(self, data, *, result, current):
        initial = {"expected_version": current.version if current else 0}
        if current:
            initial.update(
                notified="yes" if current.notified_at else "no",
                contact=current.contact
                if current.contact_id and current.contact.name == current.contact_name
                else None,
                contact_role=current.contact_role,
                channel=current.channel,
                notified_at=current.notified_at,
                read_back=("yes" if current.read_back else "no") if current.notified_at else "",
                reason=current.reason,
                note=current.note,
            )
        super().__init__(data, initial=initial)
        if current:
            self.fields["correction_reason"].required = True
        else:
            del self.fields["correction_reason"]
        field = self.fields["contact"]
        field.widget.result_id = result.pk
        field.queryset = contacts_for(result)
        field.label_from_instance = LOOKUPS["alert-contacts"].label
