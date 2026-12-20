"""Staff scheduling forms. Protocol edits carry the revision of the entire draft."""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from accounts.confirmation import ConfirmIdentity, password_field
from accounts.models import User
from clients.models import ClientSite
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.lab_profile_forms import GroupedForm
from core.lookups import RemoteSelect

from .lookups import eligible_staff, sites_for_setup
from .models import (
    Participant,
    RangeSource,
    Requirement,
    ResultFormat,
    Study,
    StudySite,
    Visit,
    VisitPlan,
)
from .protocols import move_destinations
from .scheduling import remaining_plans
from .validators import DECIMAL

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def reason_field():
    return forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=_("Saved in the history. Leave out participant and specimen details."),
    )


class StudyPicker(StyledForm, forms.Form):
    open_study = forms.ModelChoiceField(
        label=_("Study"),
        queryset=Study.objects.none(),
        empty_label=_("Choose a study"),
        widget=RemoteSelect("study-picker", attrs={"data-vr-empty-prompt": True}),
    )

    def __init__(self, *args, studies, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["open_study"].queryset = studies


class StudyFilter(SearchFilter):
    draft = forms.ChoiceField(
        label=_("Open draft"),
        required=False,
        choices=(("", _("All studies")), ("yes", _("With a draft")), ("no", _("Without a draft"))),
    )
    status = forms.ChoiceField(
        label=_("Study status"),
        required=False,
        choices=(("", _("All statuses")), ("open", _("Open")), ("locked", _("Locked"))),
    )


class StudyScopeFilter(SearchFilter):
    study = forms.ModelChoiceField(
        label=_("Study"),
        queryset=Study.objects.none(),
        required=False,
        empty_label=_("All studies"),
        widget=RemoteSelect("staff-studies"),
    )

    def __init__(self, *args, studies, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study"].queryset = studies


class VisitFilter(StudyScopeFilter):
    date_ranges = ("date",)
    status = forms.ChoiceField(
        label=_("Status"),
        required=False,
        choices=[("", _("All statuses")), *Visit.Status.choices],
    )
    dispatch = forms.ChoiceField(
        label=_("Dispatch"),
        required=False,
        choices=(
            ("", _("All visits")),
            ("pending", _("Awaiting dispatch")),
            ("declared", _("Dispatch recorded")),
        ),
    )
    attention = forms.ChoiceField(
        label=_("Attention"),
        required=False,
        choices=(
            ("", _("All visits")),
            ("open", _("Open discrepancies")),
            ("incomplete", _("Incomplete receipt")),
            ("reconcile", _("Needs reconciliation")),
        ),
    )
    date_from = forms.DateField(required=False, label=_("From"), widget=DATE)
    date_to = forms.DateField(required=False, label=_("Through"), widget=DATE)


class CloseoutForm(StyledForm, forms.Form):
    intent = forms.ChoiceField(
        choices=(("lock", _("Lock study")), ("reopen", _("Reopen study"))), widget=forms.HiddenInput
    )
    token = forms.CharField(max_length=64, widget=forms.HiddenInput)
    approval_reference = forms.CharField(
        label=_("Approval reference"),
        max_length=120,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text=_("Reference the approval for this correction. Leave out identifying details."),
    )
    reason = reason_field()

    def __init__(self, *args, reopening, signing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if signing:
            password = password_field()
            password.help_text = _(
                "Enter your password again to sign this closeout decision as Approved."
            )
            self.fields["confirm_password"] = password
        if not reopening:
            del self.fields["approval_reference"]
        self.fields["reason"].widget.attrs["autocomplete"] = "off"
        self.fields["reason"].help_text = (
            _(
                "Explain the correction needed. "
                "Leave out participant details, results and treatment assignments."
            )
            if reopening
            else _(
                "Explain why the study can be locked. "
                "Leave out participant details, results and treatment assignments."
            )
        )


class StudyForm(StyledForm, forms.ModelForm):
    label = forms.CharField(
        label=_("Protocol version"),
        max_length=60,
        help_text=_("The sponsor’s version label for the first draft."),
    )

    class Meta:
        model = Study
        fields = ["code", "title", "sponsor", "label"]
        labels = {"sponsor": _("Sponsor")}
        help_texts = {
            "code": _("Permanent across all versions. Use a unique study code."),
            "sponsor": _("Organization responsible for this study."),
        }


class LabKitUseForm(StyledForm, forms.Form):
    reason = reason_field()


class SiteForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = ((_("Investigator site"), ["site", "code"]),)
    site = forms.ModelChoiceField(
        label=_("Investigator site"),
        queryset=ClientSite.objects.none(),
        widget=RemoteSelect("study-sites"),
        empty_label=_("Choose a site"),
        help_text=_("Choose an active site from Client organizations."),
    )
    code = StudySite._meta.get_field("code").formfield(
        help_text=_("Permanent sponsor site code, unique within the study.")
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["site"].queryset = sites_for_setup(actor)


class MemberForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = ((_("Study team"), ["user"]),)
    user = StaffChoiceField(
        label=_("Team member"),
        queryset=User.objects.none(),
        empty_label=_("Choose a staff member"),
        widget=RemoteSelect("study-team"),
        help_text=_("The staff member keeps their existing laboratory role."),
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = eligible_staff(actor)


class ReasonForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = reason_field()


class AccessForm(ConfirmIdentity, GroupedForm, ReasonForm):
    """Ask for confirmation when changing who can reach a study."""

    groups = ((_("Study access"), ["reason"]),)


class SiteResultForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = ((_("Site results"), ["reason"]),)
    token = forms.CharField(max_length=64, strip=False, widget=forms.HiddenInput)
    reason = reason_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reason"].widget.attrs["autocomplete"] = "off"
        self.fields["reason"].help_text = _(
            "Saved in the site results history. Leave out identifying details, results "
            "and treatment assignments."
        )


class AddRecipientForm(SiteResultForm):
    groups = ((_("Site results"), ["last_day", "reason"]),)
    last_day = forms.DateField(
        label=_("Last day"),
        required=False,
        widget=DATE,
        help_text=_("Choose today or a later day, or leave blank for no end date."),
    )


class MaskingForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = ((_("Result masking"), ["reason"]),)
    token = forms.CharField(max_length=64, strip=False, widget=forms.HiddenInput)
    reason = forms.CharField(
        label=_("Reason"),
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=_(
            "Saved in the masking decision history. Leave out identifying details, results "
            "and treatment assignments."
        ),
    )


class AmendmentForm(StyledForm, forms.Form):
    label = forms.CharField(label=_("New protocol version"), max_length=60)
    reason = reason_field()


class DraftLabelForm(ReasonForm):
    field_order = ["label", "reason"]
    label = forms.CharField(label=_("Protocol version"), max_length=60)


class DraftForm(StyledForm, forms.ModelForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = reason_field()

    def __init__(self, *args, reason_required=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk and not reason_required:
            del self.fields["reason"]


class PlanForm(DraftForm):
    class Meta:
        model = VisitPlan
        fields = ["name", "timepoint", "day", "early_days", "late_days"]
        labels = {"early_days": _("Early days"), "late_days": _("Late days")}
        help_texts = {
            "name": _("The label the study uses for this planned visit."),
            "timepoint": _("Optional. Use 30 min before instead of a leading minus sign."),
            "day": _("Day 1 is the reference day. Use −1 for the day before it."),
            "early_days": _("Days before the target in the planned window. Use 0 for none."),
            "late_days": _("Days after the target in the planned window. Use 0 for none."),
        }


class RequirementForm(DraftForm):
    allowed_codes = forms.CharField(
        label=_("Allowed codes"),
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 4, "spellcheck": "false"}),
        help_text=(
            _(
                "Coded results only. Enter 1 to 100 codes in display order, one per line. "
                "Use up to 40 characters per code. Keep leading zeros."
            )
        ),
    )

    class Meta:
        model = Requirement
        fields = [
            "specimen_type",
            "storage_condition",
            "test_code",
            "result_format",
            "unit",
            "allowed_codes",
        ]
        labels = {
            "specimen_type": _("Specimen type"),
            "storage_condition": _("Required condition"),
            "test_code": _("Test code"),
            "result_format": _("Result format"),
            "unit": _("Unit"),
        }
        help_texts = {
            "specimen_type": _(
                "A new requirement starts a separate container, even for the same type."
            ),
            "storage_condition": _(
                "Choose the transport and storage condition for the whole container."
            ),
            "test_code": (
                _(
                    "Use a unique code for each test at this time point. Sponsor mappings "
                    "apply across versions. Use a new local code if the sponsor code must differ."
                )
            ),
            "result_format": _("Choose a number, a short observation or a code from a fixed list."),
            "unit": _(
                "Required for numeric results. Leave blank for qualitative or coded results."
            ),
        }

    def __init__(self, *args, container=None, **kwargs):
        super().__init__(*args, reason_required=container is not None, **kwargs)
        first = container or self.instance.container
        specimen_type = self.fields["specimen_type"]
        condition = self.fields["storage_condition"]
        condition.choices = [("", _("Choose a condition")), *Requirement.StorageCondition.choices]
        if first:
            self.initial["storage_condition"] = first.storage_condition
            condition.disabled = True
            condition.help_text = _(
                "Edit the first test to change the transport and storage condition."
            )
            self.initial["specimen_type"] = first.specimen_type
            specimen_type.disabled = True
            specimen_type.help_text = _(
                "This test shares a container with %(code)s. "
                "Edit that first test to change the specimen type."
            ) % {"code": first.test_code}
        elif self.instance.pk:
            specimen_type.help_text = _(
                "Changing the specimen type updates every test on this container."
            )
        self.initial["allowed_codes"] = "\n".join(self.instance.allowed_codes)
        # A numeric requirement form opened before the upgrade has no format selector.
        if (
            self.is_bound
            and "result_format" not in self.data
            and self.instance.result_format == ResultFormat.NUMERIC
        ):
            self.data = self.data.copy()
            self.data["result_format"] = ResultFormat.NUMERIC

    def clean_test_code(self):
        # The expression constraint reports a form-wide error. Point to the code
        # here as well, so a duplicate takes keyboard focus when the form returns.
        code = self.cleaned_data["test_code"]
        if self.instance.plan_id and (
            self.instance.plan.requirements.filter(test_code__iexact=code)
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise forms.ValidationError(_("This visit already expects that test code."))
        return code

    def clean_allowed_codes(self):
        text = self.cleaned_data["allowed_codes"].replace("\r\n", "\n").removesuffix("\n")
        return text.split("\n") if text else []


class MoveTestForm(ReasonForm):
    field_order = ["container_id", "reason"]
    container_id = forms.TypedChoiceField(
        label=_("Destination container"),
        coerce=lambda value: None if value == "separate" else int(value),
        help_text=_(
            "The first test code identifies each container. "
            "Only containers with the same specimen type and required condition "
            "in this visit are listed."
        ),
        error_messages={
            "invalid_choice": _(
                "This destination is unavailable. Reload the draft and choose again."
            )
        },
    )

    def __init__(self, *args, item, **kwargs):
        super().__init__(*args, **kwargs)
        choices = []
        if item.container_id is not None and item.storage_condition:
            choices.append(("separate", _("Separate container")))
        choices.extend(
            (str(first.pk), f"{first.test_code} · {first.specimen_type}")
            for first in move_destinations(item)
        )
        self.has_destinations = bool(choices)
        self.fields["container_id"].choices = [("", _("Choose a container")), *choices]


class ParticipantForm(StyledForm, forms.ModelForm):
    patient_information_fields = ("code", "reference_on")
    study_site = forms.ModelChoiceField(queryset=StudySite.objects.none(), label=_("Study site"))
    protocol_id = forms.IntegerField(widget=forms.HiddenInput)

    class Meta:
        model = Participant
        fields = ["study_site", "code", "reference_on"]
        widgets = {"reference_on": DATE}
        help_texts = {
            "code": _("Use a study code only. Never enter a name or medical record number."),
            "reference_on": _("The reference date from which the protocol counts study days."),
        }

    def __init__(self, *args, study, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study_site"].queryset = study.study_sites.filter(
            is_active=True, site__is_active=True, site__client__is_active=True
        ).select_related("site__client")


class VisitForm(StyledForm, forms.Form):
    plan = forms.ModelChoiceField(
        label=_("Visit and time point"),
        queryset=VisitPlan.objects.none(),
        help_text=_("Only new visits or time points in the current schedule are shown."),
    )
    protocol_id = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, participant, protocol, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = remaining_plans(participant, protocol)


class VisitStatusForm(ReasonForm):
    field_order = ["status", "reason"]
    status = forms.ChoiceField(
        label=_("Visit status"),
        choices=[
            ("", _("Choose a status")),
            (Visit.Status.MISSED, Visit.Status.MISSED.label),
            (Visit.Status.CANCELLED, Visit.Status.CANCELLED.label),
        ],
        help_text=_("Use Missed only once the planned window has opened."),
    )

    def __init__(self, *args, visit, **kwargs):
        super().__init__(*args, **kwargs)
        if visit.status != Visit.Status.SCHEDULED:
            self.fields["status"] = forms.ChoiceField(
                choices=[(Visit.Status.SCHEDULED, Visit.Status.SCHEDULED.label)],
                initial=Visit.Status.SCHEDULED,
                widget=forms.HiddenInput,
            )


class LimitField(forms.CharField):
    widget = forms.NumberInput

    def to_python(self, value):
        text = super().to_python(value)
        if not text:
            return None
        if not DECIMAL.fullmatch(text):
            raise forms.ValidationError(
                _("Enter a number with up to 12 digits before and 12 after the decimal point.")
            )
        return Decimal(text)


class RangeForm(StyledForm, forms.Form):
    expected_version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    effective_on = forms.DateField(
        label=_("Effective from"),
        widget=DATE,
        help_text=_(
            "First collection date covered. Use the receipt date if collection time is unknown."
        ),
    )
    lower = LimitField(label=_("Lower limit"), required=False)
    upper = LimitField(label=_("Upper limit"), required=False)
    source = forms.ChoiceField(label=_("Source"), choices=[("", "—"), *RangeSource.choices])
    reason = reason_field()

    def __init__(self, *args, unit, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("lower", "upper"):
            self.fields[name].widget.attrs["unit"] = unit
        self.fields["reason"].widget.attrs["autocomplete"] = "off"


class MetricsPeriod(SearchFilter):
    q = None
    date_ranges = ("date",)
    date_from = forms.DateField(label=_("From"), widget=DATE)
    date_to = forms.DateField(label=_("Through"), widget=DATE)
