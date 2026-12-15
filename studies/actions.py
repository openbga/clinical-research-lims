"""Staff setup forms. The services re-read the actor, their assignment and the schedule."""

from contextlib import nullcontext
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.roles import require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind

from . import forms, protocols, scheduling, services
from .locked_forms import locked_form
from .locking import StudyLocked, is_locked
from .models import Participant, Protocol, Requirement, StudyMember, StudySite, Visit, VisitPlan
from .permissions import COORDINATORS, MANAGERS, staff_studies


def staff_form(roles):
    def decorate(view):
        @transaction.non_atomic_requests
        @login_required
        @sensitive_post_parameters()
        @require_http_methods(["GET", "HEAD", "POST"])
        @wraps(view)
        def scoped(request, *args, **kwargs):
            data = request.POST if request.method == "POST" else None
            # A read-only form loads from one snapshot. Mutations take their own account
            # and study locks in the service, after validating the submitted form.
            with one_reading() if data is None else nullcontext():
                user = reading_account(request)
                require_role(user, *roles)
                return view(request, staff_studies(user), data, *args, **kwargs)

        return scoped

    return decorate


def _show(
    request,
    form,
    title,
    save,
    *,
    cancel_url,
    record="",
    note="",
    submit="",
    destructive=False,
    editing_study=None,
):
    if editing_study and is_locked(editing_study):
        return locked_form(request, form, cancel_url)
    if form.is_bound and form.is_valid():
        try:
            destination = save(form.cleaned_data)
        except StudyLocked:
            return locked_form(request, form, cancel_url)
        except ValidationError as error:
            if hasattr(error, "message_dict"):
                for name, errors in error.message_dict.items():
                    form.add_error(name if name in form.fields else None, errors)
            else:
                form.add_error(None, error)
        else:
            messages.success(request, "Changes saved.")
            return redirect(destination)
    return render(
        request,
        "studies/form.html",
        {
            "page_title": title,
            "form": form,
            "record": record,
            "cancel_url": cancel_url,
            "submit_label": submit or title,
            "note": note,
            "destructive": destructive,
        },
    )


@staff_form(MANAGERS)
def study_create(request, studies, data):
    def save(values):
        study = services.create_study(actor=request.user, **values)
        return reverse("study-detail", args=[study.pk])

    return _show(
        request,
        forms.StudyForm(data),
        "New study",
        save,
        cancel_url=reverse("study-list"),
        submit="Create study",
        note="Check the study details before saving. Only the protocol draft can be edited.",
    )


@staff_form(MANAGERS)
def add_access(request, studies, data, pk):
    study = get_object_or_404(studies, pk=pk)
    back = reverse("study-detail", args=[study.pk])
    site = request.resolver_match.url_name == "study-site-add"
    if site:
        form = forms.SiteForm(data, actor=request.user)
        title = "Add site"
        note = "Linking a site lets portal accounts with access to it see its study visits."
    else:
        form = forms.MemberForm(data, actor=request.user)
        title = "Add team member"
        note = "This assignment gives access to existing records as well as new ones."

    def save(values):
        if site:
            services.add_site(
                actor=request.user, study_id=pk, site_id=values["site"].pk, code=values["code"]
            )
        else:
            services.add_member(actor=request.user, study_id=pk, user_id=values["user"].pk)
        return back

    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=study.code,
        editing_study=study.pk,
        note=f"{study.code} · {note}",
    )


@staff_form(MANAGERS)
def change_access(request, studies, data, pk):
    site = request.resolver_match.url_name == "study-site-change"
    if site:
        link = get_object_or_404(
            StudySite.objects.select_related("study", "site__client"), study__in=studies, pk=pk
        )
        service = services.change_site
        target = {"site_id": link.site_id}
        description = f"{link}. This controls new scheduling and site portal access."
    else:
        link = get_object_or_404(
            StudyMember.objects.select_related("study", "user"), study__in=studies, pk=pk
        )
        service = services.change_member
        target = {"user_id": link.user_id}
        description = f"{link.user.username}. This changes the assignment only in this study."
    title = ("Suspend" if link.is_active else "Restore") + (" site" if site else " assignment")
    form = forms.AccessForm(data, initial={"expected_revision": link.revision})
    back = reverse("study-detail", args=[link.study_id])

    def save(values):
        service(
            actor=request.user,
            study_id=link.study_id,
            **target,
            expected_revision=values["expected_revision"],
            reason=values["reason"],
        )
        return back

    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=link.study.code,
        editing_study=None if link.is_active else link.study_id,
        note=f"{link.study.code} · {description}",
        destructive=link.is_active,
    )


@staff_form(MANAGERS)
def protocol_action(request, studies, data, pk):
    protocol = get_object_or_404(Protocol.objects.select_related("study"), study__in=studies, pk=pk)
    back = reverse("protocol-detail", args=[protocol.pk])
    publish = request.resolver_match.url_name == "protocol-publish"
    if data is None and (
        (publish and protocol.published_at)
        or (not publish and protocol.study.current_protocol() != protocol)
    ):
        raise Http404("Choose the current draft to publish or the current version to amend.")
    if publish:
        form = forms.ReasonForm(data, initial={"expected_revision": protocol.revision})
        title = "Publish protocol"
        planned = protocol.plans.count()
        note = (
            f"Publish draft revision {protocol.revision} with "
            f"{planned} planned {'visit' if planned == 1 else 'visits'}. "
            "This freezes the schedule. Existing visits keep their original versions."
        )
    else:
        form = forms.AmendmentForm(data)
        title = "Start amendment"
        note = "Copy the current schedule to a draft. The published version stays in use."

    def save(values):
        if publish:
            protocols.publish_protocol(
                actor=request.user, study_id=protocol.study_id, protocol_id=pk, **values
            )
            return reverse("study-detail", args=[protocol.study_id])
        draft = protocols.amend_protocol(
            actor=request.user, study_id=protocol.study_id, source_id=pk, **values
        )
        return reverse("protocol-detail", args=[draft.pk])

    label = f"{protocol.study.code} · {protocol.label}"
    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=label,
        note=f"{label}. {note}",
        editing_study=protocol.study_id,
    )


SCHEDULE_ACTIONS = {
    "protocol-edit": ("Edit version", forms.DraftLabelForm, protocols.rename_draft),
    "plan-add": ("Add visit", forms.PlanForm, protocols.save_plan),
    "plan-edit": ("Edit visit", forms.PlanForm, protocols.save_plan),
    "plan-remove": ("Remove visit", forms.ReasonForm, protocols.remove_plan),
    "requirement-add": ("Add requirement", forms.RequirementForm, protocols.save_requirement),
    "requirement-edit": ("Edit requirement", forms.RequirementForm, protocols.save_requirement),
    "requirement-remove": ("Remove requirement", forms.ReasonForm, protocols.remove_requirement),
}


@staff_form(MANAGERS)
def draft_action(request, studies, data, pk):
    action = request.resolver_match.url_name
    title, form_class, service = SCHEDULE_ACTIONS[action]
    target = {}
    options = {}
    plan = item = None
    if action in ("plan-add", "protocol-edit"):
        draft = get_object_or_404(
            Protocol.objects.select_related("study"), study__in=studies, pk=pk
        )
    elif action in ("plan-edit", "plan-remove", "requirement-add"):
        plan = get_object_or_404(
            VisitPlan.objects.select_related("protocol__study"), protocol__study__in=studies, pk=pk
        )
        draft = plan.protocol
        target["plan_id"] = pk
        if action == "plan-edit":
            options["instance"] = plan
    else:
        item = get_object_or_404(
            Requirement.objects.select_related("plan__protocol__study"),
            plan__protocol__study__in=studies,
            pk=pk,
        )
        plan = item.plan
        draft = plan.protocol
        target = {"plan_id": plan.pk, "requirement_id": pk}
        if action == "requirement-edit":
            options["instance"] = item
    if draft.published_at and data is None:
        raise Http404("A published protocol has no editable draft here.")
    initial = {"expected_revision": draft.revision}
    if action == "protocol-edit":
        initial["label"] = draft.label
    form = form_class(data, initial=initial, **options)
    back = reverse("protocol-detail", args=[draft.pk])
    label = f"{draft.study.code} · {draft.label}"
    note = " · ".join(str(obj) for obj in (label, plan, item) if obj)

    def save(values):
        service(
            actor=request.user, study_id=draft.study_id, protocol_id=draft.pk, **target, **values
        )
        return back

    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=label,
        editing_study=draft.study_id,
        note=note,
        submit="Save changes" if action.endswith("-edit") else title,
        destructive=action.endswith("-remove"),
    )


@staff_form(COORDINATORS)
def registration(request, studies, data, pk):
    if request.resolver_match.url_name == "participant-create":
        study = get_object_or_404(studies, pk=pk)
        participant = None
    else:
        participant = get_object_or_404(
            Participant.objects.select_related("study"), study__in=studies, pk=pk
        )
        access.note(request, AccessKind.RECORD, target=participant)
        study = participant.study
    protocol = study.current_protocol()
    if protocol is None:
        raise Http404("This study has no published schedule.")
    initial = {"protocol_id": protocol.pk}
    if participant:
        form = forms.VisitForm(data, initial=initial, participant=participant, protocol=protocol)
        title = "Schedule visit"
        record = participant.code
        back = reverse("participant-detail", args=[participant.pk])
        note = f"Participant {record}. The target date uses the original day 1."
    else:
        form = forms.ParticipantForm(data, initial=initial, study=study)
        title = "Add participant"
        record = study.code
        back = reverse("study-detail", args=[study.pk])
        note = "Check all details before saving. This creates every planned visit."

    def save(values):
        if participant:
            visit = scheduling.add_visit(
                actor=request.user,
                study_id=study.pk,
                protocol_id=values["protocol_id"],
                participant_id=participant.pk,
                plan_id=values["plan"].pk,
            )
            return reverse("visit-detail", args=[visit.pk])
        added = scheduling.register_participant(
            actor=request.user,
            study_id=study.pk,
            protocol_id=values["protocol_id"],
            site_id=values["study_site"].site_id,
            code=values["code"],
            reference_on=values["reference_on"],
        )
        return reverse("participant-detail", args=[added.pk])

    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=record,
        editing_study=study.pk,
        note=f"{study.code} · Version {protocol.label}. {note}",
    )


@staff_form(COORDINATORS)
def visit_status(request, studies, data, pk):
    visit = get_object_or_404(
        Visit.objects.select_related("participant__study", "plan"),
        participant__study__in=studies,
        pk=pk,
    )
    if data is None and scheduling.has_specimen_activity(visit):
        raise Http404("This visit already has specimen activity.")
    access.note(request, AccessKind.RECORD, target=visit)
    form = forms.VisitStatusForm(data, visit=visit, initial={"expected_revision": visit.revision})
    back = reverse("visit-detail", args=[visit.pk])
    scheduled = visit.status == Visit.Status.SCHEDULED
    if scheduled:
        title = "Change visit status"
        note = (
            "This stops dispatch. The site sees the status. The reason stays with the laboratory."
        )
    else:
        title = "Restore visit"
        note = "Restore the original schedule and allow dispatch again."

    def save(values):
        scheduling.change_visit_status(
            actor=request.user, study_id=visit.participant.study_id, visit_id=pk, **values
        )
        return back

    label = f"{visit.participant.study.code} · {visit.participant.code} · {visit.label}"
    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=visit.label,
        editing_study=visit.participant.study_id,
        note=f"{label} ({visit.scheduled_on}). {note}",
        destructive=scheduled,
    )
