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
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from accounts.roles import require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.models import AccessKind

from . import forms, protocols, ranges, scheduling, services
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
            messages.success(request, _("Changes saved."))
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
        _("New study"),
        save,
        cancel_url=reverse("study-list"),
        submit=_("Create study"),
        note=_("Check the study details before saving. Only the protocol draft can be edited."),
    )


@staff_form(MANAGERS)
def enable_lab_kits(request, studies, data, pk):
    study = get_object_or_404(studies, pk=pk)
    back = reverse("study-detail", args=[study.pk])
    if data is None and study.uses_lab_kits:
        return redirect(back)

    def save(values):
        services.enable_lab_kits(actor=request.user, study_id=pk, **values)
        return back

    note = _(
        "At receipt, a barcode without a matching kit container code opens a site query. "
        "You cannot turn this setting off."
    )
    return _show(
        request,
        forms.LabKitUseForm(data),
        _("Use laboratory kits"),
        save,
        cancel_url=back,
        record=study.code,
        editing_study=study.pk,
        note=f"{study.code} · {note}",
    )


@staff_form(MANAGERS)
def add_access(request, studies, data, pk):
    study = get_object_or_404(studies, pk=pk)
    back = reverse("study-detail", args=[study.pk])
    site = request.resolver_match.url_name == "study-site-add"
    if site:
        form = forms.SiteForm(data, actor=request.user)
        title = _("Add site")
        note = _("Linking a site lets portal accounts with access to it see its study visits.")
    else:
        form = forms.MemberForm(data, actor=request.user)
        title = _("Add team member")
        note = _("This assignment gives access to existing records as well as new ones.")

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
        description = _("%(site)s. This controls new scheduling and site portal access.") % {
            "site": link
        }
    else:
        link = get_object_or_404(
            StudyMember.objects.select_related("study", "user"), study__in=studies, pk=pk
        )
        service = services.change_member
        target = {"user_id": link.user_id}
        description = _("%(username)s. This changes the assignment only in this study.") % {
            "username": link.user.username
        }
    if site:
        title = _("Suspend site") if link.is_active else _("Restore site")
    else:
        title = _("Suspend assignment") if link.is_active else _("Restore assignment")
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
        raise Http404(_("Choose the current draft to publish or the current version to amend."))
    if publish:
        form = forms.ReasonForm(data, initial={"expected_revision": protocol.revision})
        title = _("Publish protocol")
        planned = protocol.plans.count()
        note = ngettext(
            "Publish draft revision %(revision)s with %(planned)s planned visit. "
            "This freezes the schedule. Existing visits keep their original versions.",
            "Publish draft revision %(revision)s with %(planned)s planned visits. "
            "This freezes the schedule. Existing visits keep their original versions.",
            planned,
        ) % {"revision": protocol.revision, "planned": planned}
        if protocol.number > 1:
            reminder = _(
                "Protection follows a local test code across versions, even if its letter case "
                "changes. Review any new codes for separate protection after publication."
            )
            note = f"{note} {reminder}"
    else:
        form = forms.AmendmentForm(data)
        title = _("Start amendment")
        note = _("Copy the current schedule to a draft. The published version stays in use.")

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
    "protocol-edit": (_("Edit version"), forms.DraftLabelForm, protocols.rename_draft),
    "plan-add": (_("Add visit"), forms.PlanForm, protocols.save_plan),
    "plan-edit": (_("Edit visit"), forms.PlanForm, protocols.save_plan),
    "plan-remove": (_("Remove visit"), forms.ReasonForm, protocols.remove_plan),
    "requirement-add": (_("Add requirement"), forms.RequirementForm, protocols.save_requirement),
    "requirement-test-add": (_("Add test"), forms.RequirementForm, protocols.save_requirement),
    "requirement-edit": (_("Edit requirement"), forms.RequirementForm, protocols.save_requirement),
    "requirement-move": (_("Move test"), forms.MoveTestForm, protocols.move_test),
    "requirement-remove": (_("Remove requirement"), forms.ReasonForm, protocols.remove_requirement),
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
            Requirement.objects.select_related("plan__protocol__study", "container"),
            plan__protocol__study__in=studies,
            pk=pk,
        )
        plan = item.plan
        draft = plan.protocol
        target = {"plan_id": plan.pk}
        # Legacy drafts have no condition to inherit until the first test is edited.
        if not item.storage_condition and (
            action in ("requirement-test-add", "requirement-move")
            or (action == "requirement-edit" and item.container_id is not None)
        ):
            raise Http404(_("Edit the first test to set the required condition."))
        if action == "requirement-test-add":
            if data is None and item.container_id is not None:
                raise Http404
            target["container_id"] = pk
            options["container"] = item
        else:
            target["requirement_id"] = pk
        if action == "requirement-edit":
            options["instance"] = item
        elif action in ("requirement-move", "requirement-remove"):
            if data is None and item.additional_tests.exists():
                raise Http404
            if action == "requirement-move":
                options["item"] = item
    if draft.published_at and data is None:
        raise Http404(_("A published protocol has no editable draft here."))
    initial = {"expected_revision": draft.revision}
    if action == "protocol-edit":
        initial["label"] = draft.label
    if action in ("requirement-add", "requirement-test-add"):
        options["instance"] = Requirement(plan=plan)
    form = form_class(data, initial=initial, **options)
    if action == "requirement-move" and data is None and not form.has_destinations:
        raise Http404
    back = reverse("protocol-detail", args=[draft.pk])
    label = f"{draft.study.code} · {draft.label}"
    note = " · ".join(str(obj) for obj in (label, plan, item) if obj)
    if item and item.container_id is not None:
        note += " · " + _("Container %(code)s") % {"code": item.container.test_code}

    def save(values):
        saved = service(
            actor=request.user, study_id=draft.study_id, protocol_id=draft.pk, **target, **values
        )
        # Reopen the affected visit, even if editing its day moved it in the schedule.
        if action not in ("protocol-edit", "plan-remove"):
            visit = saved if action == "plan-add" else plan
            return reverse("protocol-detail", args=[draft.pk], query={"plan": visit.pk})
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
        submit=_("Save changes") if action.endswith("-edit") else title,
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
        raise Http404(_("This study has no published schedule."))
    initial = {"protocol_id": protocol.pk}
    if participant:
        form = forms.VisitForm(data, initial=initial, participant=participant, protocol=protocol)
        title = _("Schedule visit")
        record = participant.code
        back = reverse("participant-detail", args=[participant.pk])
        note = _("Participant %(code)s. The target date uses the original day 1.") % {
            "code": record
        }
    else:
        form = forms.ParticipantForm(data, initial=initial, study=study)
        title = _("Add participant")
        record = study.code
        back = reverse("study-detail", args=[study.pk])
        note = _("Check all details before saving. This creates every planned visit.")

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
        note=_("%(study)s · Version %(version)s. %(note)s")
        % {"study": study.code, "version": protocol.label, "note": note},
    )


@staff_form(COORDINATORS)
def visit_status(request, studies, data, pk):
    visit = get_object_or_404(
        Visit.objects.select_related("participant__study", "plan"),
        participant__study__in=studies,
        pk=pk,
    )
    if data is None and scheduling.has_specimen_activity(visit):
        raise Http404(_("This visit already has specimen activity."))
    access.note(request, AccessKind.RECORD, target=visit)
    form = forms.VisitStatusForm(data, visit=visit, initial={"expected_revision": visit.revision})
    back = reverse("visit-detail", args=[visit.pk])
    scheduled = visit.status == Visit.Status.SCHEDULED
    if scheduled:
        title = _("Change visit status")
        note = _(
            "This stops dispatch. The site sees the status. The reason stays with the laboratory."
        )
    else:
        title = _("Restore visit")
        note = _("Restore the original schedule and allow dispatch again.")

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


@staff_form(MANAGERS)
def range_action(request, studies, data, pk, target, *, alerts=False, correct=False):
    study = get_object_or_404(studies, pk=pk)
    back = reverse("study-alert-limits" if alerts else "study-ranges", args=[study.pk])
    initial = {}
    if correct:
        versions = study.alert_limits if alerts else study.reference_ranges
        item = get_object_or_404(versions, pk=target)
        if data is None and hasattr(item, "replacement"):
            raise Http404
        replaces_id = item.pk
        title = _("Correct alert limits") if alerts else _("Correct range")
        initial.update(
            lower=item.lower_text,
            upper=item.upper_text,
            source=item.source,
            effective_on=item.effective_on,
        )
        note = _("Replaces version %(version)s. Submitted results keep their original limits.") % {
            "version": item.version
        }
    else:
        item = get_object_or_404(ranges.published_numeric(study.pk), pk=target)
        replaces_id = None
        title = _("Record alert limits") if alerts else _("Record range")
        note = _("Enter one or both limits. Submitted results keep their original limits.")
    initial["expected_version"] = ranges.latest_version(
        study.pk, item.test_code, item.unit, alerts=alerts
    )
    form = forms.RangeForm(data, initial=initial, unit=item.unit)

    def save(values):
        record = ranges.record_alert_limit if alerts else ranges.record_range
        record(
            actor=request.user,
            study_id=study.pk,
            test_code=item.test_code,
            unit=item.unit,
            replaces_id=replaces_id,
            **values,
        )
        return back

    access.note(request, AccessKind.RECORD, target=study)
    return _show(
        request,
        form,
        title,
        save,
        cancel_url=back,
        record=_("Alert limits") if alerts else _("Reference ranges"),
        editing_study=study.pk,
        note=f"{study.code} · {item.test_code} · {item.unit}. {note}",
    )
