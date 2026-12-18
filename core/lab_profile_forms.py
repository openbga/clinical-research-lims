"""Laboratory profile forms. core.lab_profile applies the same rules again when saving."""

from django import forms
from django.utils.functional import lazy
from django.utils.text import format_lazy
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from accounts.confirmation import ConfirmIdentity
from accounts.roles import ROLES, role_label

from .lab_profile import IDENTITY_FIELDS, MAX_LOGO_SIDE, MIN_LOGO_SIDE
from .models import MAX_LOGO_BYTES, Lab, LabCertificate
from .widgets import TelInput

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class GroupedForm:
    groups = ()

    def grouped(self):
        return [(legend, [self[name] for name in names]) for legend, names in self.groups]


class LabIdentityForm(GroupedForm, forms.ModelForm):
    """Address and contact details, shown to staff and on the client portal."""

    groups = (
        (
            gettext_lazy("Address"),
            ["address_line1", "address_line2", "city", "region", "postal_code", "country"],
        ),
        (gettext_lazy("Contact details"), ["phone", "email", "website"]),
    )

    class Meta:
        model = Lab
        fields = list(IDENTITY_FIELDS)
        labels = {
            "address_line1": gettext_lazy("Street address"),
            "address_line2": gettext_lazy("Suite, building or PO box"),
            "city": gettext_lazy("City"),
            "region": gettext_lazy("State, province or region"),
            "postal_code": gettext_lazy("Postal code"),
            "country": gettext_lazy("Country"),
            "phone": gettext_lazy("Phone"),
            "email": pgettext_lazy("laboratory details", "Email"),
            "website": gettext_lazy("Website"),
        }
        help_texts = {
            "address_line1": gettext_lazy(
                "Optional. The laboratory's street address as clients should see it."
            ),
            "region": gettext_lazy(
                "Optional. The state, province or region, as clients should see it."
            ),
            "phone": gettext_lazy("Optional. As clients should see it, for example 555-0100."),
            "email": gettext_lazy("Optional. An address clients can write to."),
            "website": gettext_lazy(
                "Optional. The full address, starting with https:// or http://."
            ),
        }
        widgets = {"phone": TelInput(), "website": forms.URLInput()}


class LabLogoForm(GroupedForm, forms.Form):
    """Upload the laboratory's logo, shown on the profile and the client portal."""

    logo = forms.FileField(
        label=gettext_lazy("Logo image"),
        widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg"}),
        help_text=(
            format_lazy(
                gettext_lazy(
                    "A PNG or JPEG file of at most {size} KiB, each side between {minimum} and "
                    "{maximum} pixels, in RGB or greyscale colour. The file is kept exactly as "
                    "uploaded."
                ),
                size=MAX_LOGO_BYTES // 1024,
                minimum=MIN_LOGO_SIDE,
                maximum=MAX_LOGO_SIDE,
            )
        ),
    )
    groups = ((gettext_lazy("Logo"), ["logo"]),)


class LabCertificateForm(GroupedForm, forms.ModelForm):
    """Add or change one certificate as the laboratory records it."""

    groups = (
        (gettext_lazy("Certificate"), ["authority", "program", "number"]),
        (gettext_lazy("Validity"), ["valid_from", "valid_until"]),
        (gettext_lazy("Listing"), ["position"]),
    )

    class Meta:
        model = LabCertificate
        fields = [
            "authority",
            "program",
            "number",
            "valid_from",
            "valid_until",
            "position",
        ]
        labels = {
            "authority": gettext_lazy("Issuing authority"),
            "program": gettext_lazy("Program or scope"),
            "number": gettext_lazy("Certificate or laboratory ID"),
            "valid_from": gettext_lazy("Valid from"),
            "valid_until": gettext_lazy("Valid until"),
            "position": gettext_lazy("List position"),
        }
        help_texts = {
            "authority": gettext_lazy("The body that issued the certificate, as written on it."),
            "program": gettext_lazy("Optional. The program or scope named on the certificate."),
            "number": gettext_lazy(
                "The certificate number or laboratory ID the authority assigned."
            ),
            "valid_from": gettext_lazy(
                "Optional. Leave blank when the certificate states no start date."
            ),
            "valid_until": gettext_lazy(
                "Optional. Leave blank when the certificate states no end date."
            ),
            "position": gettext_lazy("Certificates are listed in this order, lowest first."),
        }
        widgets = {"valid_from": DATE, "valid_until": DATE}


class LabContactForm(GroupedForm, forms.Form):
    """Record, change or clear the security contact or the privacy contact
    (core.lab_profile.save_contact), with a reason. `expected_revision` is the contact's revision
    the form showed: a change saved in between refuses this one."""

    name = forms.CharField(
        label=gettext_lazy("Name or office"),
        max_length=160,
        required=False,
        help_text=gettext_lazy(
            "The person or office, for example Information Security Office. Required "
            "when any other detail is given."
        ),
    )
    title = forms.CharField(
        label=gettext_lazy("Title or role"),
        max_length=160,
        required=False,
        help_text=gettext_lazy("Optional. As your laboratory names the role."),
    )
    email = forms.EmailField(
        label=pgettext_lazy("laboratory details", "Email"),
        max_length=254,
        required=False,
        help_text=gettext_lazy("Optional."),
    )
    phone = forms.CharField(
        label=gettext_lazy("Phone"),
        max_length=40,
        required=False,
        widget=TelInput(),
        help_text=gettext_lazy("Optional. For example 555-0100."),
    )
    reason = forms.CharField(
        label=gettext_lazy("Reason"),
        max_length=2000,
        help_text=gettext_lazy("Kept with the change in the laboratory profile's history."),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = ((None, ["name", "title", "email", "phone", "reason"]),)


class SessionLimitsForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Set one audience's session limits (core.session_limits.save_limits), with a reason.
    `expected_revision` is the limits' revision the form showed: a change saved in between
    refuses this one. The bounds are checked again when saving. Saving asks the person to
    confirm it is them (accounts.confirmation)."""

    inactivity_minutes = forms.IntegerField(
        label=gettext_lazy("Sign out after no activity for"),
        min_value=5,
        max_value=60,
        help_text=gettext_lazy(
            "Minutes, from 5 to 60. Opening a page, saving or Stay signed in counts as "
            "activity; reading or typing on a page does not."
        ),
        error_messages={
            "min_value": gettext_lazy("Choose from 5 to 60 minutes."),
            "max_value": gettext_lazy("Choose from 5 to 60 minutes."),
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    maximum_hours = forms.IntegerField(
        label=gettext_lazy("Longest session"),
        min_value=1,
        max_value=24,
        help_text=gettext_lazy("Hours, from 1 to 24, counted from sign-in whatever the activity."),
        error_messages={
            "min_value": gettext_lazy("Choose from 1 to 24 hours."),
            "max_value": gettext_lazy("Choose from 1 to 24 hours."),
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    reason = forms.CharField(
        label=gettext_lazy("Reason"),
        max_length=2000,
        help_text=gettext_lazy("Kept with the change in the history on Security settings."),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = ((None, ["inactivity_minutes", "maximum_hours", "reason"]),)


role_label_lazy = lazy(role_label, str)
ROLE_CHOICES = [(role, role_label_lazy(role)) for role in ROLES]


class SecondFactorRuleForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Set who must have a second sign-in factor (core.second_factor.save_rule), with a reason.
    `expected_revision` is the rule's revision the form showed: a change saved in between refuses
    this one. The roles are checked again when saving. Saving asks the person to confirm it is
    them (accounts.confirmation)."""

    staff = forms.BooleanField(
        label=gettext_lazy("Every staff account"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Every account that is not a client portal account, whatever its role."
        ),
    )
    roles = forms.MultipleChoiceField(
        label=gettext_lazy("Staff with these roles"),
        choices=ROLE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Administrators do the work of every role, so choosing any role includes them."
        ),
    )
    patient_information = forms.BooleanField(
        label=gettext_lazy("Staff who can view patient information"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Staff accounts granted Can view patient information, themselves or through any "
            "of their groups, with or without a role."
        ),
    )
    admin_console = forms.BooleanField(
        label=gettext_lazy("Accounts that can open the admin console"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Accounts with staff status in the admin console, superusers among them."
        ),
    )
    portal = forms.BooleanField(
        label=gettext_lazy("Client portal accounts"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    reason = forms.CharField(
        label=gettext_lazy("Reason"),
        max_length=2000,
        help_text=gettext_lazy("Kept with the change in the history on Security settings."),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        (
            gettext_lazy("Accounts that must have one"),
            ["staff", "roles", "patient_information", "admin_console", "portal"],
        ),
        (gettext_lazy("Reason for the change"), ["reason"]),
    )


class ReleaseSigningRuleForm(ConfirmIdentity, GroupedForm, forms.Form):
    enabled = forms.BooleanField(
        label=gettext_lazy("Require a signature for each result release"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Reviewers enter their password again to approve each release. "
            "Turning this off can make earlier unsigned releases visible to site recipients."
        ),
    )
    reason = forms.CharField(
        label=gettext_lazy("Reason"),
        max_length=2000,
        help_text=gettext_lazy("Kept with the change in the history on Security settings."),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        (gettext_lazy("Result signatures"), ["enabled"]),
        (gettext_lazy("Reason for the change"), ["reason"]),
    )


class RevealConfirmationRuleForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Turn on or off the confirmation before the first reveal of patient information in a session
    (core.reveal_confirmation.save_rule), with a reason. `expected_revision` is the rule's revision
    the form showed: a change saved in between refuses this one. Saving asks the person to confirm
    it is them (accounts.confirmation)."""

    first_reveal = forms.BooleanField(
        label=gettext_lazy("Confirm it is you before the first reveal in a session"),
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Staff who can view patient information confirm it is them before they first "
            "reveal a patient's details in each session: their password and, where they have an "
            "authenticator app, a code from it or a recovery code (an account without a password "
            "gives the code alone). Later reveals in that session are not asked."
        ),
    )
    reason = forms.CharField(
        label=gettext_lazy("Reason"),
        max_length=2000,
        help_text=gettext_lazy("Kept with the change in the history on Security settings."),
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        (gettext_lazy("Revealing patient information"), ["first_reveal"]),
        (gettext_lazy("Reason for the change"), ["reason"]),
    )


class ConfirmBeforeRevealForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Confirm it is you before revealing patient information (core.reveal_confirmation): the
    confirmation's fields only, and the page to return to."""

    next = forms.CharField(required=False, widget=forms.HiddenInput)
    groups = ()

    def _ask(self, state):
        super()._ask(state)
        # Nothing is saved here: the messages for a field left empty say what it is for.
        from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD

        if PASSWORD_FIELD in self.fields:
            self.fields[PASSWORD_FIELD].error_messages["required"] = _(
                "Enter your password to confirm it is you."
            )
        if CODE_FIELD in self.fields:
            self.fields[CODE_FIELD].error_messages["required"] = _(
                "Enter a code from your authenticator app, or a recovery code, to confirm it is "
                "you."
            )
        if self.confirm_refused:
            self.confirm_refused = _(
                "Your account has no password to confirm it is you, so you cannot reveal "
                "patient information while your laboratory asks for this. Set a password on "
                "Change password first."
            )

    def confirmation_help(self):
        password, code = self.confirm_with or (False, False)
        asked = (
            _("your password and a code from your authenticator app (or a recovery code)")
            if password and code
            else _("a code from your authenticator app (or a recovery code)")
            if code
            else _("your password")
        )
        return _(
            "Enter %(credentials)s. Once you have confirmed, you are not asked again before a "
            "reveal until you sign out or your session ends."
        ) % {"credentials": asked}
