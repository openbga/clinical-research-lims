"""An investigator site works with coded visits and their own declared containers.

The study and specimen selectors supply the same site boundary for list, record, forms and
manifest. The specimen services recheck the actor, grant, assignment and state on writes.
"""

from functools import partial

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from clients.portal import client_required
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.models import AccessKind
from kits.definitions import current_kit
from results.acknowledgements import mark_seen
from results.site_reports import portal_reports
from results.site_results import (
    has_site_results,
    hydrate_results,
    reviewable,
    site_results,
    unseen_corrections,
    visit_results,
)
from specimens.forms import AnswerForm, DispatchForm
from specimens.selectors import current_arrival, portal_discrepancies, portal_specimens
from specimens.services import answer_query, dispatch
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.models import Visit

from .forms import ResultFilter, VisitFilter
from .models import WithdrawalResolution
from .selectors import visits_for

COLUMNS = {
    "visit": "plan__name",
    "status": "portal_status",
    "study": "participant__study__code",
    "participant": "participant__code",
    "site": "participant__site__name",
    "scheduled": "scheduled_on",
}


@transaction.non_atomic_requests
@client_required
@require_safe
def visit_list(request):
    with one_reading():
        user = reading_account(request)
        return list_response(
            request,
            queryset=visits_for(user),
            columns=COLUMNS,
            default_sort="scheduled",
            form_class=VisitFilter,
            # Keep specimen and participant identifiers out of the search prompt and URLs.
            search_fields=(
                "participant__study__code",
                "participant__site__name",
                "plan__name",
                "plan__timepoint",
            ),
            filter_fields={
                "status": "portal_status",
                "scheduled_from": "scheduled_on__gte",
                "scheduled_to": "scheduled_on__lte",
            },
            template="portalresearch/visit_list.html",
            title=_("Study visits"),
            placeholder=_("Study code, site, visit or time point"),
            inline=("status",),
            more=("scheduled_from", "scheduled_to"),
        )


def _visit_context(visit):
    participant = visit.participant
    return {
        "visit": visit,
        "participant": participant,
        "study": participant.study,
        "locked": is_locked(participant.study_id),
        "site_code": participant.study.study_sites.get(
            site_id=participant.site_id, is_active=True
        ).code,
        "visit_url": reverse("portal-visit", args=[visit.pk]),
    }


@transaction.non_atomic_requests
@client_required
@require_safe
def visit_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        visit = get_object_or_404(visits_for(user), pk=pk)
        context = {
            **_visit_context(visit),
            "page_title": visit.label,
            "kit": current_kit(visit.plan),
            "list_url": reverse("research-portal", query=return_list_params(request, VisitFilter)),
        }
        withdrawal = (
            visit.participant.withdrawal_notices.only("withdrawn_on")
            .annotate(
                pending=~Exists(WithdrawalResolution.objects.filter(notice_id=OuterRef("pk")))
            )
            .first()
        )
        if withdrawal:
            context["withdrawal"] = withdrawal
            access.note(request, AccessKind.RECORD, target=withdrawal)
        if has_site_results(user):
            context["site_results"] = visit_results(user, visit)
            context["can_issue"] = not context["locked"] and any(
                row.release for row in context["site_results"]
            )
        if hasattr(visit, "shipment"):
            context["questions"] = (
                portal_discrepancies(user)
                .filter(specimen__visit=visit)
                .select_related("specimen", "specimen__requirement")
                .prefetch_related(current_arrival("specimen__arrivals"))
                .order_by("opened_at", "pk")
            )
            context["specimens"] = (
                portal_specimens(user)
                .filter(visit=visit)
                .select_related("requirement")
                .prefetch_related("requirement__additional_tests", current_arrival())
                .order_by("requirement_id", "pk")
            )
        elif visit.status == Visit.Status.SCHEDULED:
            context["requirements"] = visit.requirements().prefetch_related("additional_tests")
        access.note(request, AccessKind.RECORD, target=visit)
        return render(request, "portalresearch/visit.html", context)


@transaction.non_atomic_requests
@client_required
@require_safe
def manifest(request, pk):
    """The declaration excludes later arrivals, internal aliquots and receipt decisions."""
    with one_reading():
        user = reading_account(request)
        visit = get_object_or_404(visits_for(user), pk=pk, shipment__isnull=False)
        lines = (
            portal_specimens(user)
            .filter(visit=visit, requirement__isnull=False)
            .select_related("requirement")
            .prefetch_related("requirement__additional_tests")
            .order_by("requirement_id")
        )
        access.note(request, AccessKind.RECORD, target=visit.shipment)
        return render(
            request,
            "portalresearch/manifest.html",
            {**_visit_context(visit), "page_title": _("Dispatch manifest"), "lines": lines},
        )


def _add_errors(form, error):
    if not hasattr(error, "error_dict"):
        form.add_error(None, error)
        return
    for name, errors in error.error_dict.items():
        form.add_error(name if name in form.fields else None, errors)


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def record_dispatch(request, pk):
    with one_reading():
        user = reading_account(request)
        visit = get_object_or_404(visits_for(user), pk=pk)
        form = DispatchForm(request.POST if request.method == "POST" else None, visit=visit)
        back = reverse("portal-visit", args=[pk])
        if is_locked(visit.participant.study_id):
            return locked_form(request, form, back, target=visit)
        if visit.status != Visit.Status.SCHEDULED:
            messages.info(request, _("This visit is no longer scheduled for dispatch."))
            return redirect("portal-visit", pk=pk)
        if hasattr(visit, "shipment"):
            messages.info(request, _("A manifest is already on file for this visit."))
            return redirect("portal-manifest", pk=pk)
        context = _visit_context(visit)

    if form.is_bound and form.is_valid():
        try:
            dispatch(actor=user, visit_id=visit.pk, **form.cleaned_data)
        except StudyLocked:
            return locked_form(request, form, back, target=visit)
        except ValidationError as exc:
            _add_errors(form, exc)
        else:
            messages.success(request, _("Dispatch recorded. Check the visit for any queries."))
            return redirect("portal-visit", pk=pk)

    access.note(request, AccessKind.RECORD, target=visit)
    return render(
        request,
        "portalresearch/action.html",
        {**context, "page_title": _("Record dispatch"), "form": form},
    )


@transaction.non_atomic_requests
@client_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def answer(request, pk):
    with one_reading():
        user = reading_account(request)
        query = get_object_or_404(
            portal_discrepancies(user)
            .select_related("specimen__requirement")
            .prefetch_related(
                "specimen__requirement__additional_tests", current_arrival("specimen__arrivals")
            ),
            pk=pk,
        )
        visit = get_object_or_404(visits_for(user), pk=query.specimen.visit_id)
        form = AnswerForm(
            request.POST if request.method == "POST" else None,
            initial={"expected_arrival": getattr(query.specimen.arrival, "pk", None)},
        )
        back = reverse("portal-visit", args=[visit.pk])
        if is_locked(visit.participant.study_id):
            return locked_form(request, form, back, target=query)
        if query.answered_at or query.resolved_at:
            messages.info(request, _("This query no longer needs a reply."))
            return redirect("portal-visit", pk=visit.pk)
        context = _visit_context(visit)

    if form.is_bound and form.is_valid():
        try:
            answer_query(actor=user, discrepancy_id=query.pk, **form.cleaned_data)
        except StudyLocked:
            return locked_form(request, form, back, target=query)
        except ValidationError as exc:
            _add_errors(form, exc)
        else:
            messages.success(request, _("Reply recorded for the laboratory to review."))
            return redirect("portal-visit", pk=visit.pk)

    access.note(request, AccessKind.RECORD, target=query)
    return render(
        request,
        "portalresearch/action.html",
        {**context, "page_title": _("Answer query"), "form": form, "query": query},
    )


@transaction.non_atomic_requests
@client_required
@require_safe
def result_list(request):
    with one_reading():
        user = reading_account(request)
        if not has_site_results(user):
            raise Http404
        rows = site_results(user)
        response = list_response(
            request,
            queryset=rows,
            columns={
                "test": "requirement__test_code",
                "study": "specimen__visit__participant__study__code",
                "participant": "specimen__visit__participant__code",
                "visit": "specimen__visit__plan__name",
                "released": "released_at",
            },
            default_sort="participant",
            form_class=partial(ResultFilter, rows=rows),
            search_fields=(
                "requirement__test_code",
                "specimen__visit__participant__study__code",
                "specimen__visit__participant__site__name",
            ),
            filter_fields={
                "participant": "specimen__visit__participant_id",
                "visit": "specimen__visit__plan_id",
            },
            date_fields=(("released", "released_at"),),
            template="portalresearch/result_list.html",
            title=_("Results"),
            placeholder=_("Study code, site or test code"),
            inline=("participant", "visit"),
            more=("released_from", "released_to"),
            prepare_page=hydrate_results,
        )
        if response.status_code == 200:
            # The current site grant identifies the list, even when no results matched.
            access.note(request, AccessKind.RECORD, target=user.portal_access)
        return response


@transaction.non_atomic_requests
@client_required
@require_safe
def result_detail(request, pk):
    with one_reading():
        user = reading_account(request)
        row = get_object_or_404(site_results(user), pk=pk)
        if not hydrate_results([row]):
            raise Http404
        access.note(request, AccessKind.RECORD, target=row)
        if row.release:
            access.note(request, AccessKind.RECORD, target=row.release)
        unseen = []
        if row.previous_id:
            unseen = reviewable(unseen_corrections(user).filter(pk=pk))
            if row.previous:
                access.note(request, AccessKind.RECORD, target=row.previous)
            for correction in unseen:
                access.note(request, AccessKind.RECORD, target=correction.release)
                access.note(request, AccessKind.RECORD, target=correction.previous)
        return render(
            request,
            "portalresearch/result.html",
            {
                "page_title": row.requirement.test_code,
                "row": row,
                "release_anchor": f"correction-{row.release_id}" if row.release else "result",
                "superseded": portal_reports(user, correction=row)
                .order_by("-issued_at")
                .values_list("pk", flat=True)
                if row.previous_id
                else (),
                "needs_review": any(item.release_id == row.release_id for item in unseen),
                "earlier": [item for item in unseen if item.release_id != row.release_id],
                "locked": bool(unseen) and is_locked(row.specimen.visit.participant.study_id),
                "visit": row.specimen.visit,
                "participant": row.specimen.visit.participant,
                "list_url": reverse(
                    "portal-results", query=return_list_params(request, ResultFilter)
                ),
            },
        )


@transaction.non_atomic_requests
@client_required
@require_POST
def acknowledge(request, pk, release_id):
    try:
        mark_seen(actor=request.user, request_id=pk, release_id=release_id)
    except PermissionDenied:
        raise Http404 from None
    except StudyLocked as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, _("Correction marked as seen."))
    return redirect("portal-result", pk=pk)
