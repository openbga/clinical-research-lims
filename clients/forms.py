from django import forms
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.forms import REASON_HELP, ActiveFilter, GroupedForm, StaffChoiceField, StyledForm
from core.lookups import RemoteSelect, role_holders
from core.widgets import ListOrOtherField, TelInput

from .models import Client, ClientContact, ClientSite, OrganizationType, Responsibility

# Suggestions pair the stored role text with a translated label. "Other" accepts free text.
CONTACT_ROLES = (
    ("Primary contact", _("Primary contact")),
    ("Billing", _("Billing")),
    ("Results and reports", _("Results and reports")),
    ("Ordering and requisitions", _("Ordering and requisitions")),
    ("Technical or quality", _("Technical or quality")),
)


class ParentField(forms.ModelChoiceField):
    def __init__(self, **kwargs):
        super().__init__(
            queryset=Client.objects.all(),
            required=False,
            empty_label=_("No parent organization"),
            widget=RemoteSelect("clients"),
            label=_("Parent organization"),
            help_text=_(
                "The health system, practice group or network this organization belongs to, if any."
            ),
            **kwargs,
        )


class ClientForm(GroupedForm, StyledForm, forms.ModelForm):
    parent = ParentField()
    account_owner = StaffChoiceField(
        queryset=role_holders().order_by("first_name", "last_name", "username"),
        widget=RemoteSelect("role-holders"),
        required=False,
        empty_label=_("No account owner"),
        label=_("Account owner"),
        help_text=_("The laboratory staff member who looks after the relationship."),
    )

    groups = (
        (
            _("Organization"),
            (
                ("name", "col-md-8"),
                ("account_number", "col-md-4"),
                ("organization_type", "col-md-6"),
                ("specialty", "col-md-6"),
                ("parent", "col-md-6"),
                ("account_owner", "col-md-6"),
            ),
        ),
        (_("Reaching the organization"), (("email", "col-md-7"), ("phone", "col-md-5"))),
        (
            _("Mailing address"),
            (
                ("address_line1", "col-md-7"),
                ("address_line2", "col-md-5"),
                ("city", "col-md-6"),
                ("region", "col-md-6"),
                ("postal_code", "col-md-4"),
                ("country", "col-md-8"),
            ),
        ),
        (_("Notes"), (("notes", "col-12"),)),
        (_("Status"), (("is_active", "col-12"),)),
        (_("Change record"), (("reason", "col-12"),)),
    )

    class Meta:
        model = Client
        fields = [
            "name",
            "account_number",
            "organization_type",
            "specialty",
            "parent",
            "account_owner",
            "email",
            "phone",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "notes",
        ]
        labels = {
            "name": _("Organization name"),
            "account_number": _("Account code"),
            "specialty": _("Specialty"),
            "email": _("General email"),
            "phone": _("Main phone"),
            "address_line1": _("Street address"),
            "address_line2": _("Suite, building or PO box"),
            "city": _("City"),
            "region": _("State, province or region"),
            "postal_code": _("Postal code"),
            "country": _("Country"),
            "notes": _("Internal notes"),
            "organization_type": _("Organization type"),
        }
        widgets = {"notes": forms.Textarea(attrs={"rows": 3}), "phone": TelInput()}
        help_texts = {"country": _("Leave blank for the laboratory's own country.")}


class ClientEditForm(ClientForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason for change"),
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:  # the service refuses deeper loops; this keeps itself off the list
            self.fields["parent"].queryset = Client.objects.exclude(pk=self.instance.pk)
        owner_id = self.instance.account_owner_id
        if owner_id is not None:
            # The current owner stays shown and chosen after leaving, so saving other details
            # keeps them; a new owner must still be active staff (the lookup offers no other,
            # and the service checks one that is set or changed).
            field = self.fields["account_owner"]
            field.queryset = field.queryset.model.objects.filter(
                models.Q(pk__in=role_holders().values("pk")) | models.Q(pk=owner_id)
            ).order_by("first_name", "last_name", "username")
            name = field.label_from_instance
            field.label_from_instance = lambda user: (
                name(user) if user.is_active else _("%(name)s, inactive") % {"name": name(user)}
            )

    class Meta(ClientForm.Meta):
        fields = [*ClientForm.Meta.fields, "is_active"]
        labels = {**ClientForm.Meta.labels, "is_active": _("Active")}
        help_texts = {
            "is_active": _(
                "Clear to stop working with this organization. Its records and history stay "
                "readable, and its portal accounts keep their own Active setting."
            )
        }


class SiteChoices(forms.ModelMultipleChoiceField):
    """Sites of one organization as checkboxes: its active sites plus any already chosen."""

    def __init__(self, **kwargs):
        kwargs.setdefault("queryset", ClientSite.objects.none())
        kwargs.setdefault("required", False)
        kwargs.setdefault(
            "widget", forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"})
        )
        super().__init__(**kwargs)

    def limit_to(self, client, chosen=()):
        self.queryset = ClientSite.objects.filter(
            models.Q(client=client) & (models.Q(is_active=True) | models.Q(pk__in=chosen))
        ).order_by("name", "pk")

    def label_from_instance(self, site):
        label = f"{site.name} ({site.code})" if site.code else site.name
        return label if site.is_active else _("%(name)s, inactive") % {"name": label}


class ContactForm(StyledForm, forms.ModelForm):
    role = ListOrOtherField(
        [value for value, label in CONTACT_ROLES],
        label=_("Role"),
        max_length=80,
        required=False,
        help_text=_("What the laboratory contacts this person about."),
    )
    responsibilities = forms.MultipleChoiceField(
        choices=Responsibility.choices,
        label=_("Responsibilities"),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text=_(
            "What this person deals with. Responsibilities route work; they do not record "
            "authority to receive results."
        ),
    )
    sites = SiteChoices(
        label=_("Sites served"),
        help_text=_("Leave all clear when the contact serves the whole organization."),
    )

    class Meta:
        model = ClientContact
        fields = ["name", "role", "email", "phone", "responsibilities"]
        labels = {
            "name": _("Name"),
            "email": _("Email"),
            "phone": _("Phone"),
        }
        widgets = {"phone": TelInput()}

    def __init__(self, *args, client, **kwargs):
        super().__init__(*args, **kwargs)
        role_labels = dict(CONTACT_ROLES)
        widget = self.fields["role"].widget
        widget.choices = [(value, role_labels.get(value, label)) for value, label in widget.choices]
        chosen = list(self.instance.sites.values_list("pk", flat=True)) if self.instance.pk else []
        self.fields["sites"].limit_to(client, chosen)
        if self.instance.pk and not self.is_bound:
            self.initial["sites"] = chosen
        # A choice posted from a form drawn while a site was still offered stays, so that it is
        # refused as no longer valid rather than dropped (which would mean the whole organization).
        if not self.fields["sites"].queryset.exists() and not self._posted("sites"):
            del self.fields["sites"]

    def _posted(self, name):
        if not self.is_bound:
            return False
        key = self.add_prefix(name)
        values = self.data.getlist(key) if hasattr(self.data, "getlist") else self.data.get(key)
        return bool(values)


class ContactEditForm(ContactForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason for change"),
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta(ContactForm.Meta):
        fields = [*ContactForm.Meta.fields, "is_active"]
        labels = {**ContactForm.Meta.labels, "is_active": _("Active")}


class SiteForm(GroupedForm, StyledForm, forms.ModelForm):
    groups = (
        (
            _("Site"),
            (("name", "col-md-6"), ("code", "col-md-3"), ("kind", "col-md-3")),
        ),
        (
            _("Address and phone"),
            (
                ("address_line1", "col-md-7"),
                ("address_line2", "col-md-5"),
                ("city", "col-md-6"),
                ("region", "col-md-6"),
                ("postal_code", "col-md-4"),
                ("country", "col-md-8"),
                ("phone", "col-md-5"),
            ),
        ),
        (_("Instructions"), (("instructions", "col-12"),)),
        (_("Status"), (("is_active", "col-12"),)),
        (_("Change record"), (("reason", "col-12"),)),
    )

    class Meta:
        model = ClientSite
        fields = [
            "name",
            "code",
            "kind",
            "address_line1",
            "address_line2",
            "city",
            "region",
            "postal_code",
            "country",
            "phone",
            "instructions",
        ]
        labels = {
            "name": _("Site name"),
            "code": _("Site code"),
            "kind": _("Kind"),
            "address_line1": _("Street address"),
            "address_line2": _("Suite, building or PO box"),
            "city": _("City"),
            "region": _("State, province or region"),
            "postal_code": _("Postal code"),
            "country": _("Country"),
            "phone": _("Phone"),
            "instructions": _("Internal instructions"),
        }
        widgets = {
            "phone": TelInput(),
            "instructions": forms.Textarea(attrs={"rows": 3}),
            "code": forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        }
        help_texts = {
            "instructions": _(
                "For laboratory staff: access, opening hours, where to leave kits. Not shown to "
                "the client."
            ),
        }


class SiteEditForm(SiteForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason for change"),
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    class Meta(SiteForm.Meta):
        fields = [*SiteForm.Meta.fields, "is_active"]
        labels = {**SiteForm.Meta.labels, "is_active": _("Active")}
        help_texts = {
            **SiteForm.Meta.help_texts,
            "is_active": _(
                "Clear when the organization no longer works from this site. Its records and "
                "history are kept; it is no longer offered for portal access."
            ),
        }


class ClientFilter(ActiveFilter):
    organization_type = forms.ChoiceField(
        required=False,
        choices=[("", _("Any type")), *OrganizationType.choices],
        label=_("Organization type"),
    )
    region = forms.CharField(required=False, max_length=80, label=_("State, province or region"))
    contacts = forms.ChoiceField(
        required=False,
        choices=[("", _("Any contacts")), ("none", _("No active contact"))],
        label=_("Contacts"),
    )


SCOPE_CHOICES = (
    ("organization", _("The whole organization")),
    ("sites", _("Listed sites only")),
)


class PortalAccessForm(StyledForm, forms.Form):
    """Linked contact, scope and last day of one portal account
    (clients.services.set_portal_access, which refuses a new last day in the past)."""

    contact = forms.ModelChoiceField(
        queryset=ClientContact.objects.none(),
        required=False,
        empty_label=_("No linked contact"),
        label=_("Linked contact"),
        help_text=_("The contact this account belongs to."),
    )
    scope = forms.ChoiceField(
        choices=SCOPE_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        label=_("What this account sees"),
        help_text=(
            _(
                "Visits, manifests and queries require current access to the study site, even "
                "when this account recorded the dispatch."
            )
        ),
    )
    sites = SiteChoices(
        label=_("Listed sites"),
        help_text=_("For Listed sites only, select each site this account may see."),
    )
    last_day = forms.DateField(
        required=False,
        label=_("Last day of this access (optional)"),
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text=(
            _(
                "Site access ends after this day in the laboratory's time zone. Home still "
                "shows the organization's details and contacts who serve the whole "
                "organization. Leave empty for no end."
            )
        ),
    )
    # The last day as the page showed it (clients.services.set_portal_access: a day sent back
    # unchanged keeps the end as stored).
    shown_last_day = forms.DateField(widget=forms.HiddenInput, required=False)
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, account, access=None, **kwargs):
        super().__init__(*args, **kwargs)
        contacts = ClientContact.objects.filter(client_id=account.client_id)
        current = access.contact_id if access and access.client_id == account.client_id else None
        self.fields["contact"].queryset = contacts.filter(
            models.Q(is_active=True) | models.Q(pk=current)
        ).order_by("name", "pk")
        self.fields["contact"].label_from_instance = lambda contact: contact.name
        chosen = (
            list(access.sites.filter(client_id=account.client_id).values_list("pk", flat=True))
            if access
            else []
        )
        self.fields["sites"].limit_to(account.client, chosen)
        if not self.is_bound:
            self.initial.setdefault("sites", chosen)
        if access is not None:
            self.fields["expected_revision"].required = True  # editing a grant: never blind
            self.fields["reason"] = forms.CharField(
                label=_("Reason for change"),
                help_text=REASON_HELP,
                widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
            )

    def clean(self):
        data = super().clean()
        data["whole_organization"] = data.get("scope") == "organization"
        if data["whole_organization"]:
            data["sites"] = []
        elif "scope" in data and not data.get("sites"):
            self.add_error("sites", _("Choose at least one site, or the whole organization."))
        return data


class TimelineFilter(StyledForm, forms.Form):
    """Filters of the per-client timeline (clients.timeline)."""

    kind = forms.ChoiceField(required=False, label=_("Kind"))
    site = forms.ModelChoiceField(
        queryset=ClientSite.objects.none(),
        required=False,
        empty_label=_("All sites"),
        label=_("Site"),
    )

    def __init__(self, *args, client, **kwargs):
        from .timeline import KINDS

        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [("", _("All kinds")), *KINDS]
        self.fields["site"].queryset = client.sites.order_by("-is_active", "name", "pk")
