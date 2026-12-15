"""Staff scheduling forms. Protocol edits carry the revision of the entire draft."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from accounts.models import User
from clients.models import ClientSite
from core.forms import SearchFilter, StaffChoiceField, StyledForm
from core.lab_profile_forms import GroupedForm
from core.lookups import RemoteSelect

from .lookups import eligible_staff, sites_for_setup
from .models import Participant, Requirement, ResultFormat, Study, StudySite, Visit, VisitPlan
from .scheduling import remaining_plans

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


def reason_field():
    return forms.CharField(
        label="Reason",
        max_length=500,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="Saved in the history. Leave out participant and specimen details.",
    )


class StudyFilter(SearchFilter):
    draft = forms.ChoiceField(
        label="Open draft",
        required=False,
        choices=(("", "All studies"), ("yes", "With a draft"), ("no", "Without a draft")),
    )
    status = forms.ChoiceField(
        label="Study status",
        required=False,
        choices=(("", "All statuses"), ("open", "Open"), ("locked", "Locked")),
    )


class StudyScopeFilter(SearchFilter):
    study = forms.ModelChoiceField(
        queryset=Study.objects.none(),
        required=False,
        empty_label="All studies",
        widget=RemoteSelect("staff-studies"),
    )

    def __init__(self, *args, studies, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study"].queryset = studies


class VisitFilter(StudyScopeFilter):
    date_ranges = ("date",)
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses"), *Visit.Status.choices],
    )
    dispatch = forms.ChoiceField(
        required=False,
        choices=(
            ("", "All visits"),
            ("pending", "Awaiting dispatch"),
            ("declared", "Dispatch recorded"),
        ),
    )
    attention = forms.ChoiceField(
        required=False,
        choices=(
            ("", "All visits"),
            ("open", "Open discrepancies"),
            ("incomplete", "Incomplete receipt"),
            ("reconcile", "Needs reconciliation"),
        ),
    )
    date_from = forms.DateField(required=False, label="From", widget=DATE)
    date_to = forms.DateField(required=False, label="Through", widget=DATE)


class CloseoutForm(StyledForm, forms.Form):
    intent = forms.ChoiceField(
        choices=(("lock", "Lock study"), ("reopen", "Reopen study")), widget=forms.HiddenInput
    )
    token = forms.CharField(max_length=64, widget=forms.HiddenInput)
    approval_reference = forms.CharField(
        label="Approval reference",
        max_length=120,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Reference the approval for this correction. Leave out identifying details.",
    )
    reason = reason_field()

    def __init__(self, *args, reopening, **kwargs):
        super().__init__(*args, **kwargs)
        if not reopening:
            del self.fields["approval_reference"]
        self.fields["reason"].widget.attrs["autocomplete"] = "off"
        self.fields["reason"].help_text = (
            "Explain the correction needed."
            if reopening
            else "Explain why the study can be locked."
        ) + " Leave out participant details, results and treatment assignments."


class StudyForm(StyledForm, forms.ModelForm):
    label = forms.CharField(
        label="Protocol version",
        max_length=60,
        help_text="The sponsor’s version label for the first draft.",
    )

    class Meta:
        model = Study
        fields = ["code", "title", "sponsor", "label"]
        help_texts = {
            "code": "Permanent across all versions. Use a unique study code.",
            "sponsor": "Organization responsible for this study.",
        }


class SiteForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = (("Investigator site", ["site", "code"]),)
    site = forms.ModelChoiceField(
        label="Investigator site",
        queryset=ClientSite.objects.none(),
        widget=RemoteSelect("study-sites"),
        empty_label="Choose a site",
        help_text="Choose an active site from Client organizations.",
    )
    code = StudySite._meta.get_field("code").formfield(
        help_text="Permanent sponsor site code, unique within the study."
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["site"].queryset = sites_for_setup(actor)


class MemberForm(ConfirmIdentity, GroupedForm, StyledForm, forms.Form):
    groups = (("Study team", ["user"]),)
    user = StaffChoiceField(
        label="Team member",
        queryset=User.objects.none(),
        empty_label="Choose a staff member",
        widget=RemoteSelect("study-team"),
        help_text="The staff member keeps their existing laboratory role.",
    )

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = eligible_staff(actor)


class ReasonForm(StyledForm, forms.Form):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = reason_field()


class AccessForm(ConfirmIdentity, GroupedForm, ReasonForm):
    """Ask for confirmation when changing who can reach a study."""

    groups = (("Study access", ["reason"]),)


class AmendmentForm(StyledForm, forms.Form):
    label = forms.CharField(label="New protocol version", max_length=60)
    reason = reason_field()


class DraftLabelForm(ReasonForm):
    field_order = ["label", "reason"]
    label = forms.CharField(label="Protocol version", max_length=60)


class DraftForm(StyledForm, forms.ModelForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput)
    reason = reason_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            del self.fields["reason"]


class PlanForm(DraftForm):
    class Meta:
        model = VisitPlan
        fields = ["name", "timepoint", "day", "early_days", "late_days"]
        help_texts = {
            "name": "The label the study uses for this planned visit.",
            "timepoint": "Optional. Use 30 min before instead of a leading minus sign.",
            "day": "Day 1 is the reference day. Use −1 for the day before it.",
            "early_days": "Days before the target in the planned window. Use 0 for none.",
            "late_days": "Days after the target in the planned window. Use 0 for none.",
        }


class RequirementForm(DraftForm):
    allowed_codes = forms.CharField(
        required=False,
        strip=False,
        widget=forms.Textarea(attrs={"rows": 4, "spellcheck": "false"}),
        help_text=(
            "Coded results only. Enter 1 to 100 codes in display order, one per line. "
            "Use up to 40 characters per code. Keep leading zeros."
        ),
    )

    class Meta:
        model = Requirement
        fields = ["specimen_type", "test_code", "result_format", "unit", "allowed_codes"]
        help_texts = {
            "specimen_type": "The expected container’s specimen type.",
            "test_code": (
                "Use a unique code for each container at this time point. Sponsor mappings "
                "apply across versions. Use a new local code if the sponsor code must differ."
            ),
            "result_format": "Choose a number, a short observation or a code from a fixed list.",
            "unit": "Required for numeric results. Leave blank for qualitative or coded results.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["allowed_codes"] = "\n".join(self.instance.allowed_codes)
        # A numeric requirement form opened before the upgrade has no format selector.
        if (
            self.is_bound
            and "result_format" not in self.data
            and self.instance.result_format == ResultFormat.NUMERIC
        ):
            self.data = self.data.copy()
            self.data["result_format"] = ResultFormat.NUMERIC

    def clean_allowed_codes(self):
        text = self.cleaned_data["allowed_codes"].replace("\r\n", "\n").removesuffix("\n")
        return text.split("\n") if text else []


class ParticipantForm(StyledForm, forms.ModelForm):
    patient_information_fields = ("code", "reference_on")
    study_site = forms.ModelChoiceField(queryset=StudySite.objects.none(), label="Study site")
    protocol_id = forms.IntegerField(widget=forms.HiddenInput)

    class Meta:
        model = Participant
        fields = ["study_site", "code", "reference_on"]
        widgets = {"reference_on": DATE}
        help_texts = {
            "code": "Use a study code only. Never enter a name or medical record number.",
            "reference_on": "The reference date from which the protocol counts study days.",
        }

    def __init__(self, *args, study, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["study_site"].queryset = study.study_sites.filter(
            is_active=True, site__is_active=True, site__client__is_active=True
        ).select_related("site__client")


class VisitForm(StyledForm, forms.Form):
    plan = forms.ModelChoiceField(
        label="Visit and time point",
        queryset=VisitPlan.objects.none(),
        help_text="Only new visits or time points in the current schedule are shown.",
    )
    protocol_id = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, participant, protocol, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = remaining_plans(participant, protocol)


class VisitStatusForm(ReasonForm):
    field_order = ["status", "reason"]
    status = forms.ChoiceField(
        label="Visit status",
        choices=[
            ("", "Choose a status"),
            (Visit.Status.MISSED, "Missed"),
            (Visit.Status.CANCELLED, "Cancelled"),
        ],
        help_text="Use Missed only once the planned window has opened.",
    )

    def __init__(self, *args, visit, **kwargs):
        super().__init__(*args, **kwargs)
        if visit.status != Visit.Status.SCHEDULED:
            self.fields["status"] = forms.ChoiceField(
                choices=[(Visit.Status.SCHEDULED, "Scheduled")],
                initial=Visit.Status.SCHEDULED,
                widget=forms.HiddenInput,
            )
