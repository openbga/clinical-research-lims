"""Study-scoped receiving worklists, manifest reconciliation and laboratory decisions."""

from functools import partial

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Case, F, IntegerField, OuterRef, Q, Subquery, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from accounts.models import User
from accounts.roles import has_role, require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.lists import list_response, return_list_params
from core.lookups import staff_label
from core.models import AccessKind, AuditEvent
from kits.models import BatchLot
from results.permissions import READ_ROLES as RESULT_ROLES
from studies.locked_forms import locked_form
from studies.locking import StudyLocked, is_locked
from studies.models import Visit
from studies.permissions import staff_studies

from . import forms, services, storage
from .models import ASSIGNMENT_REASONS, KIT_KINDS, CustodyEvent, Discrepancy, Specimen
from .permissions import READ_ROLES, RECEIVE_ROLES, can_receive
from .selectors import current_arrival, staff_discrepancies, staff_specimens, with_owner_status

VISIT_RELATED = ("participant__study", "participant__site", "plan__protocol", "shipment")
SPECIMEN_RELATED = ("requirement", "parent", *("visit__" + field for field in VISIT_RELATED))
LIST_FIELDS = {
    "barcode": "barcode",
    "study": "visit__participant__study__code",
    "site": "visit__participant__site__name",
    "type": "specimen_type",
    "test": "requirement__test_code",
    "status": "status",
    "received": "received_at",
    "location": "last_location",
}
QUERY_FIELDS = {
    "barcode": "specimen__barcode",
    "study": "specimen__visit__participant__study__code",
    "kind": "kind",
    "opened": "opened_at",
    "assignee": "assigned_to__username",
    "state": "display_state",
}

HISTORY_TITLES = {
    "specimen.arrival_recorded": gettext_lazy("Condition on arrival"),
    "specimen.arrival_corrected": gettext_lazy("Arrival condition corrected"),
    "specimen.registered": gettext_lazy("Specimen registered"),
    "specimen.missing": gettext_lazy("Specimen missing"),
    "specimen.received": gettext_lazy("Specimen received"),
    "specimen.kit_reviewed": gettext_lazy("Kit problem reviewed"),
    "specimen.timing_reviewed": gettext_lazy("Specimen timing reviewed"),
    "specimen.rejected": gettext_lazy("Specimen rejected"),
    "discrepancy.opened": gettext_lazy("Discrepancy opened"),
    "discrepancy.answered": gettext_lazy("Discrepancy answered"),
    "discrepancy.assigned": gettext_lazy("Discrepancy assigned"),
    "discrepancy.resolved": gettext_lazy("Discrepancy resolved"),
}


@login_required
@require_safe
@one_reading()
def specimen_list(request):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)
    return list_response(
        request,
        queryset=staff_specimens(actor)
        .annotate(
            last_location=Subquery(
                CustodyEvent.objects.filter(specimen=OuterRef("pk"))
                .order_by("-occurred_at", "-pk")
                .values("location")[:1]
            )
        )
        .select_related(*SPECIMEN_RELATED, "disposition_item__execution")
        .prefetch_related("requirement__additional_tests"),
        columns=LIST_FIELDS,
        default_sort="barcode",
        form_class=forms.SpecimenFilter,
        search_fields=("barcode", "visit__participant__study__code", "visit__shipment__reference"),
        filter_fields={"status": "status"},
        template="specimens/list.html",
        title=_("Specimens"),
        inline=("status",),
        placeholder=_("Barcode, manifest reference or study code"),
    )


@login_required
@require_safe
@one_reading()
def discrepancy_list(request):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)

    def filter_state(rows, cleaned):
        if kind := cleaned.get("kind"):
            rows = rows.filter(kind__in=KIT_KINDS) if kind == "kit" else rows.filter(kind=kind)
        state = cleaned.get("state")
        if not state:
            return rows
        rows = rows.filter(resolved_at__isnull=state != "resolved")
        if state == "unassigned":
            return rows.filter(owner_available=False)
        if state == "answered":
            return rows.filter(answered_at__isnull=False)
        if state == "mine":
            return rows.filter(assigned_to=actor, owner_available=True)
        return rows

    return list_response(
        request,
        queryset=with_owner_status(staff_discrepancies(actor))
        .select_related(
            "specimen__visit__participant__study", "specimen__requirement", "assigned_to"
        )
        .prefetch_related("specimen__requirement__additional_tests")
        .annotate(
            display_state=Case(
                When(resolved_at__isnull=False, then=2),
                When(answered_at__isnull=False, then=1),
                default=0,
                output_field=IntegerField(),
            )
        ),
        columns=QUERY_FIELDS,
        default_sort="-opened",
        form_class=partial(forms.DiscrepancyFilter, studies=staff_studies(actor)),
        search_fields=("specimen__barcode", "specimen__visit__participant__study__code"),
        filter_fields={"study": "specimen__visit__participant__study"},
        refine=filter_state,
        template="specimens/discrepancies.html",
        title=_("Discrepancies"),
        inline=("state", "study"),
        more=("kind",),
        placeholder=_("Barcode or study code"),
    )


def _visit(actor, pk):
    require_role(actor, *READ_ROLES)
    return get_object_or_404(
        Visit.objects.select_related(*VISIT_RELATED, "shipment__declared_by"),
        pk=pk,
        participant__study__in=staff_studies(actor),
    )


@login_required
@require_safe
@one_reading()
def reconcile(request, pk):
    actor = reading_account(request)
    visit = _visit(actor, pk)
    locked = is_locked(visit.participant.study_id)
    access.note(request, AccessKind.RECORD, target=visit)
    specimens = visit.specimens.filter(parent__isnull=True)
    show_kits = can_receive(actor)
    if show_kits:
        specimens = specimens.select_related("kit_container__kit")
    lines = list(
        specimens.select_related("requirement")
        .prefetch_related(current_arrival())
        .order_by("requirement_id", "pk")
    )
    planned = {line.requirement_id: line for line in lines if line.requirement_id}
    required = [
        (req, planned.get(req.pk))
        for req in visit.requirements().prefetch_related("additional_tests")
    ]
    shipment = getattr(visit, "shipment", None)
    return render(
        request,
        "specimens/reconcile.html",
        {
            "page_title": _("Reconcile visit"),
            "visit": visit,
            "shipment": shipment,
            "incomplete_manifest": shipment is not None
            and any(line is None for _, line in required),
            "required": required,
            "show_kits": show_kits and any(line.kit_container_id for line in lines),
            "additional": [line for line in lines if not line.requirement_id],
            "sent": sum(bool(line.barcode) for line in planned.values()),
            "pending": any(line.status == "declared" for line in planned.values()),
            "held": any(
                line.status in (Specimen.Status.HELD, Specimen.Status.TIMING, Specimen.Status.KIT)
                for line in lines
            ),
            "received": sum(bool(line.received_at) for line in planned.values()),
            "open_queries": Discrepancy.objects.filter(
                specimen__visit=visit, resolved_at__isnull=True
            ).count(),
            "locked": locked,
            "can_receive": not locked
            and can_receive(actor)
            and visit.status == Visit.Status.SCHEDULED,
        },
    )


def _history(specimen, issues):
    """Distinguish concurrent questions on one specimen without repeating their free text."""
    arrivals = {row.pk: row for row in specimen.arrivals.all()}
    kinds = {str(row.pk): row.get_kind_display() for row in issues}
    events = list(
        AuditEvent.objects.filter(
            Q(object_type=specimen._meta.label_lower, object_id=str(specimen.pk))
            | Q(object_type=Discrepancy._meta.label_lower, object_id__in=kinds)
        ).select_related("actor")
    )
    assigned = {
        event.after["assigned_to"]
        for event in events
        if event.action == "discrepancy.assigned" and event.after.get("assigned_to")
    }
    staff = User.objects.only("first_name", "last_name", "username").in_bulk(assigned)
    statuses = dict(Specimen.Status.choices)
    for event in events:
        event.title = HISTORY_TITLES.get(event.action)
        event.display_reason = (
            _(event.reason)
            if event.action == "discrepancy.assigned"
            and event.reason in ASSIGNMENT_REASONS.values()
            else event.reason
        )
        if event.object_type == Discrepancy._meta.label_lower:
            event.detail = str(kinds[event.object_id])
            if owner := staff.get(event.after.get("assigned_to")):
                event.detail += " · " + _("Assigned to %(owner)s") % {"owner": staff_label(owner)}
            if decision := statuses.get(event.after.get("kit_decision")):
                event.detail += " · " + _("Kit decision") + " · " + decision
            if decision := statuses.get(event.after.get("timing_decision")):
                event.detail += " · " + _("Timing decision · %(decision)s") % {"decision": decision}
        elif entry := arrivals.get(event.after.get("arrival")):
            event.detail = entry.summary
            if entry.logger_reference:
                event.detail += (
                    " · " + _("Temperature logger reference") + " · " + entry.logger_reference
                )
            if entry.note:
                event.detail += " · " + _("Note for Other") + " · " + entry.note
            event.display_reason = entry.reason
        elif status := statuses.get(event.after.get("status")):
            prior = statuses.get(event.before.get("status"))
            event.detail = (
                _("%(prior)s to %(status)s") % {"prior": prior, "status": status}
                if prior
                else _("Initial status · %(status)s") % {"status": status}
            )
    return events


def _kit_context(specimen):
    """For receiving staff only. Show the lot on this line and shared components."""
    if not specimen.kit_container_id:
        return {}
    container = specimen.kit_container
    kit = container.kit
    components = (
        kit.batch.components.filter(BatchLot.for_container(container.line_id))
        .select_related("line")
        .order_by("line_id")
    )
    return {"kit": kit, "components": components}


@login_required
@require_safe
@one_reading()
def detail(request, pk):
    actor = reading_account(request)
    require_role(actor, *READ_ROLES)
    specimen = get_object_or_404(
        staff_specimens(actor)
        .select_related(
            *SPECIMEN_RELATED, "parent__requirement", "placement", "disposition_item__execution"
        )
        .prefetch_related("arrivals"),
        pk=pk,
    )
    locked = is_locked(specimen.visit.participant.study_id)
    access.note(request, AccessKind.RECORD, target=specimen)
    access.note(request, AccessKind.HISTORY, target=specimen)
    issues = list(
        with_owner_status(specimen.discrepancies)
        .select_related("opened_by", "assigned_to", "answered_by", "resolved_by")
        .order_by("-pk")
    )
    active = [issue for issue in issues if not issue.resolved_at]
    has_missing = any(issue.kind == Discrepancy.Kind.MISSING for issue in active)
    result_requests = []
    if (
        specimen.status == Specimen.Status.ACCEPTED
        and not active
        and has_role(actor, *RESULT_ROLES)
    ):
        # Include every request, even a masked or closed one. Its own page checks access to details.
        result_requests = list(
            specimen.test_requests.order_by(
                F("requirement__container_id").asc(nulls_first=True), "requirement_id"
            ).values_list("pk", "requirement__test_code")
        )
    movements = list(specimen.custody_events.select_related("recorded_by", "unit"))
    aliquots = list(specimen.aliquots.order_by("pk"))
    toc = [("specimen-record", _("Specimen record"))]
    toc.extend((f"issue-{row.pk}", row.get_kind_display()) for row in issues)
    if aliquots:
        toc.append(("aliquots", _("Aliquots")))
    toc.extend([("custody", _("Custody")), ("history", _("History"))])
    return render(
        request,
        "specimens/detail.html",
        {
            "page_title": specimen.display_identifier,
            "list_url": reverse(
                "specimen-list", query=return_list_params(request, forms.SpecimenFilter)
            ),
            "specimen": specimen,
            "visit": specimen.visit,
            "issues": issues,
            "open_issues": active,
            "movements": movements,
            "location": movements[-1].display_location if movements else "",
            "aliquots": aliquots,
            "toc": toc if len(toc) >= 4 else [],
            "history": _history(specimen, issues),
            "locked": locked,
            "can_receive": not locked and can_receive(actor),
            "item": getattr(specimen, "disposition_item", None),
            "can_store": can_receive(actor)
            and specimen.can_store
            and not hasattr(getattr(specimen, "disposition_item", None), "execution"),
            "can_arrive": specimen.status == Specimen.Status.DECLARED
            or (specimen.status == Specimen.Status.MISSING and has_missing),
            "result_requests": result_requests,
            **(_kit_context(specimen) if can_receive(actor) else {}),
        },
    )


ACTIONS = {
    "specimen-dispatch": (gettext_lazy("Record dispatch"), forms.DispatchForm, services.dispatch),
    "specimen-unexpected": (
        gettext_lazy("Record unexpected arrival"),
        forms.UnexpectedForm,
        services.record_unexpected,
    ),
    "specimen-correct-arrival": (
        gettext_lazy("Correct arrival condition"),
        forms.CorrectionForm,
        services.correct_arrival,
    ),
    "specimen-receive": (gettext_lazy("Record receipt"), forms.ReceiptForm, services.receive),
    "specimen-missing": (gettext_lazy("Mark missing"), forms.MissingForm, services.mark_missing),
    "specimen-aliquot": (
        gettext_lazy("Record aliquot"),
        forms.AliquotForm,
        services.record_aliquot,
    ),
    "specimen-store": (gettext_lazy("Store or move"), forms.StoreForm, storage.store),
    "specimen-take-out": (
        gettext_lazy("Take out for analysis"),
        forms.CustodyForm,
        storage.take_out,
    ),
    "specimen-custody": (
        gettext_lazy("Record custody transfer"),
        forms.CustodyForm,
        services.record_custody,
    ),
    "discrepancy-assign": (
        gettext_lazy("Assign discrepancy"),
        forms.AssignForm,
        services.assign_query,
    ),
    "discrepancy-resolve": (
        gettext_lazy("Resolve discrepancy"),
        forms.ResolveForm,
        services.resolve_query,
    ),
}


def _available(name, visit, specimen, issue):
    """A stale bookmark returns to the record. Services repeat these checks under lock."""
    if visit.status != Visit.Status.SCHEDULED:
        return False
    if name == "specimen-dispatch":
        return not hasattr(visit, "shipment")
    if name == "specimen-unexpected":
        return hasattr(visit, "shipment")
    if issue:
        return not issue.resolved_at
    if name == "specimen-correct-arrival":
        return bool(specimen.arrival)
    if name == "specimen-missing":
        return specimen.status == Specimen.Status.DECLARED
    if item := getattr(specimen, "disposition_item", None):
        if name in ("specimen-aliquot", "specimen-custody", "specimen-take-out"):
            return False
        if name == "specimen-store" and hasattr(item, "execution"):
            return False
    if name == "specimen-aliquot":
        return specimen.status == Specimen.Status.ACCEPTED
    if name == "specimen-custody":
        return specimen.can_move and not hasattr(specimen, "placement")
    if name == "specimen-store":
        return specimen.can_store
    if name == "specimen-take-out":
        return specimen.can_store and hasattr(specimen, "placement")
    return specimen.status == Specimen.Status.DECLARED or (
        specimen.status == Specimen.Status.MISSING
        and specimen.discrepancies.filter(
            kind=Discrepancy.Kind.MISSING, resolved_at__isnull=True
        ).exists()
    )


@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def action(request, pk):
    name = request.resolver_match.url_name
    title, form_class, service = ACTIONS[name]
    data = request.POST if request.method == "POST" else None
    issue = specimen = None
    with one_reading():
        actor = reading_account(request)
        require_role(actor, *RECEIVE_ROLES)
        if name in ("specimen-dispatch", "specimen-unexpected"):
            visit = _visit(actor, pk)
            target = {"visit_id": pk}
            kwargs = {"visit": visit} if name == "specimen-dispatch" else {}
            back = reverse("reconcile-visit", args=[pk])
            record = _("Reconcile visit")
        else:
            if name.startswith("discrepancy-"):
                issue = get_object_or_404(
                    staff_discrepancies(actor)
                    .select_related(
                        "specimen__visit__participant__study",
                        "specimen__visit__participant__site",
                        "specimen__visit__plan",
                        "specimen__requirement",
                    )
                    .prefetch_related("specimen__requirement__additional_tests"),
                    pk=pk,
                )
                specimen = issue.specimen
                target = {"discrepancy_id": pk}
            else:
                specimen = get_object_or_404(
                    staff_specimens(actor)
                    .select_related(
                        *SPECIMEN_RELATED,
                        "parent__requirement",
                        "placement__unit",
                        "placement__box",
                    )
                    .prefetch_related("requirement__additional_tests", "arrivals"),
                    pk=pk,
                )
                target = {"specimen_id": pk}
            visit = specimen.visit
            kwargs = {"initial": {"expected_revision": (issue or specimen).revision}}
            if name in ("specimen-receive", "specimen-correct-arrival"):
                kwargs["required_condition"] = getattr(
                    specimen.requirement, "storage_condition", ""
                )
                if name == "specimen-correct-arrival" and (entry := specimen.arrival):
                    kwargs["initial"].update(
                        temperature=entry.temperature,
                        conditions=entry.conditions,
                        logger_reference=entry.logger_reference,
                        note=entry.note,
                    )
            if name == "discrepancy-assign":
                kwargs["study"] = visit.participant.study
            elif name == "discrepancy-resolve":
                kwargs["needs_decision"] = services.needs_decision(issue, specimen)
                kwargs["kit_problem"] = issue.kit_problem
            back = reverse("specimen-detail", args=[specimen.pk])
            record = specimen.display_identifier
        form = form_class(data, **kwargs)
        if name not in ("specimen-store", "specimen-take-out") and is_locked(
            visit.participant.study_id
        ):
            return locked_form(request, form, back, target=issue or specimen or visit)
        access.note(request, AccessKind.RECORD, target=issue or specimen or visit)
        if not _available(name, visit, specimen, issue):
            messages.warning(request, _("Check the current status before continuing."))
            return redirect(back)
        kit_context = {}
        if name == "specimen-receive":
            kit_context = _kit_context(specimen)
            kit_context["kit_problems"] = services.kit_problems(specimen)
        timing_hold = (
            name == "specimen-receive"
            and specimen.discrepancies.filter(
                kind=Discrepancy.Kind.WINDOW, resolved_at__isnull=True
            ).exists()
        )
    if data is not None and form.is_valid():
        try:
            saved = service(actor=actor, **target, **form.cleaned_data)
        except StudyLocked:
            return locked_form(request, form, back)
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for key, errors in exc.message_dict.items():
                    form.add_error(key if key in form.fields else None, errors)
            else:
                form.add_error(None, exc)
        else:
            messages.success(request, _("Record saved."))
            if name in ("specimen-unexpected", "specimen-aliquot"):
                return redirect("specimen-detail", pk=saved.pk)
            return redirect(back)
    return render(
        request,
        "specimens/action.html",
        {
            "page_title": title,
            "form": form,
            "has_time": bool(
                {"occurred_at", "received_at", "dispatched_at"}.intersection(form.fields)
            ),
            "cancel_url": back,
            "record": record,
            "visit": visit,
            "issue": issue,
            "specimen": specimen,
            "timing_hold": timing_hold,
            **kit_context,
            "show_storage": name in ("specimen-store", "specimen-take-out")
            and hasattr(specimen, "placement"),
        },
    )
