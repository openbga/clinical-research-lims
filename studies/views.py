"""Staff lists and records. Every part of a page uses the same reading of study assignments."""

from collections import Counter
from functools import partial, wraps

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, Exists, F, Min, OuterRef, Q, Subquery, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_safe

from accounts.roles import has_role, require_role
from core import access
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.lists import list_response, return_list_params
from core.models import AccessKind, AuditEvent

from .forms import StudyFilter, StudyPicker, VisitFilter
from .locking import is_locked, with_lock_state
from .masking import can_manage_masking
from .models import Participant, Protocol, Requirement, ResultFormat, StudySite, Visit
from .permissions import COORDINATORS, MANAGERS, READERS, staff_studies
from .ranges import published_numeric
from .scheduling import has_specimen_activity, remaining_plans
from .selectors import can_view_transfers, visit_queue, visits_to_reconcile


def study_read(view):
    @transaction.non_atomic_requests
    @login_required
    @require_safe
    @wraps(view)
    def scoped(request, *args, **kwargs):
        with one_reading():
            user = reading_account(request)
            require_role(user, *READERS)
            return view(request, with_lock_state(staff_studies(user)), *args, **kwargs)

    return scoped


def _schedule_text(values, *, include_plan=True):
    """Only schedule fields from the audited version belong in its timeline."""
    if "test_code" in values:
        result_format = ResultFormat(values.get("result_format", ResultFormat.NUMERIC))
        details = values["unit"] or ", ".join(values.get("allowed_codes", []))
        container = values.get("container_code")
        condition = values.get("storage_condition")
        return " · ".join(
            part
            for part in (
                values.get("plan_label") if include_plan else "",
                values["test_code"],
                values["specimen_type"],
                str(Requirement.StorageCondition(condition).label) if condition else "",
                str(result_format.label),
                details,
                _("Container %(code)s") % {"code": container} if container else "",
            )
            if part
        )
    if "name" in values:
        point = f" · {values['timepoint']}" if values.get("timepoint") else ""
        window = _("Day %(day)s · %(early)sd early / %(late)sd late") % {
            "day": values["day"],
            "early": values["early_days"],
            "late": values["late_days"],
        }
        return f"{values['name']}{point} · {window}"
    return values.get("label", "")


def _audit_rows(record, *children):
    """Include the affected site, staff account or visit already visible on the page."""
    target = Q(object_type=record._meta.label_lower, object_id=str(record.pk))
    labels = {}
    for rows in children:
        if rows:
            model = rows[0]._meta.label_lower
            labels[model] = {str(row.pk): str(row) for row in rows}
            target |= Q(object_type=model, object_id__in=list(labels[model]))
    events = list(
        AuditEvent.objects.filter(target)
        .select_related("actor")
        .order_by("-occurred_at", "-id")[:20]
    )
    for event in events:
        if event.action.startswith("protocol."):
            # Requirements cannot change plans. Name the original visit once per change.
            before = _schedule_text(event.before)
            after = _schedule_text(event.after, include_plan=not event.before.get("plan_label"))
            if before and after and before != after:
                event.detail = f"{before} → {after}"
            else:
                event.detail = before or after
        else:
            event.detail = labels.get(event.object_type, {}).get(event.object_id, "")
    return events


def _read_record(request, template, record, **context):
    response = render(request, f"studies/{template}.html", context)
    access.note(request, AccessKind.RECORD, target=record)
    return response


@study_read
def study_list(request, studies):
    if request.GET.get("open_study"):
        picker = StudyPicker(request.GET, studies=studies)
        if not picker.is_valid():
            raise Http404
        return redirect("study-detail", pk=picker.cleaned_data["open_study"].pk)

    versions = Protocol.objects.filter(study_id=OuterRef("pk"))
    rows = studies.annotate(
        draft=Case(
            When(locked=True, then=Value(False)), default=Exists(versions.filter(published_at=None))
        ),
        current=Subquery(versions.filter(published_at__isnull=False).values("label")[:1]),
    )

    def refine(queryset, data):
        if data["status"]:
            queryset = queryset.filter(locked=data["status"] == "locked")
        if data["draft"]:
            return queryset.filter(draft=data["draft"] == "yes")
        return queryset

    return list_response(
        request,
        queryset=rows,
        columns={key: key for key in ("code", "title", "sponsor", "current", "draft")},
        default_sort="code",
        form_class=StudyFilter,
        search_fields=("code", "title", "sponsor"),
        filter_fields={},
        inline=("draft", "status"),
        refine=refine,
        template="studies/study_list.html",
        title=_("Studies"),
        placeholder=_("Study code, title or sponsor"),
        extra={
            "can_manage": has_role(request.user, *MANAGERS),
            "picker": StudyPicker(studies=studies),
        },
    )


def _schedule(request, protocol):
    """Read one authorized version, including the requirements under each visit."""
    plans = list(protocol.plans.prefetch_related("requirements")) if protocol else []
    for plan in plans:
        # Group the prefetched rows per visit. A test can move to a later container.
        items = plan.requirements.all()
        containers = {item.pk: item for item in items if item.container_id is None}
        plan.containers = list(containers.values())
        groups = Counter(
            (first.specimen_type, first.storage_condition) for first in plan.containers
        )
        for first in plan.containers:
            first.tests = [first]
            first.can_join = groups[first.specimen_type, first.storage_condition] > 1
        for item in items:
            if item.container_id is not None:
                containers[item.container_id].tests.append(item)
    missing = [plan for plan in plans if not plan.containers]
    unset = next(
        (plan for plan in plans if any(not first.storage_condition for first in plan.containers)),
        None,
    )
    selected = next((p for p in plans if str(p.pk) == request.GET.get("plan")), None)
    return {
        "plans": plans,
        "missing": missing,
        "unset_condition": unset,
        "ready": bool(plans) and not missing and unset is None,
        "selected": selected,
    }


def study_tabs(study, *, period=None, kits=False, history=False):
    return [
        {
            "label": _("Study"),
            "url": reverse("study-detail", args=[study.pk]),
            "current": period is None and not kits and not history,
        },
        {
            "label": _("Metrics"),
            "url": reverse("study-metrics", args=[study.pk], query=period),
            "current": period is not None,
        },
        {
            "label": _("Kits"),
            "url": reverse("study-kits", args=[study.pk]),
            "current": kits,
        },
        {
            "label": _("Change history"),
            "url": reverse("study-history", args=[study.pk]),
            "current": history,
        },
    ]


@study_read
def study_detail(request, studies, pk):
    study = get_object_or_404(studies, pk=pk)
    versions = list(study.protocols.select_related("published_by"))
    current = next((v for v in versions if v.published_at is not None), None)
    draft = next((v for v in versions if v.published_at is None), None)
    # Keep the schedule used for registration visible during an amendment.
    schedule = current or draft
    can_manage = has_role(request.user, *MANAGERS)
    can_edit = can_manage and not study.locked
    if schedule:
        access.note(request, AccessKind.RECORD, target=schedule)
    sites = list(study.study_sites.select_related("site__client"))
    team = list(study.members.select_related("user").order_by("-is_active", "user__username"))
    active = any(s.is_active and s.site.is_active and s.site.client.is_active for s in sites)
    return _read_record(
        request,
        "study_detail",
        study,
        study=study,
        picker=StudyPicker(studies=studies),
        schedule=schedule,
        **_schedule(request, schedule),
        page_title=study.code,
        tabs=study_tabs(study) if can_manage else [],
        list_url=reverse("study-list", query=return_list_params(request, StudyFilter)),
        can_manage=can_manage,
        can_edit=can_edit,
        can_edit_schedule=can_edit and draft is not None and current is None,
        can_dispose=has_role(request.user, *COORDINATORS),
        retention=study.retention_rules.first() if has_role(request.user, *COORDINATORS) else None,
        can_schedule=not study.locked and has_role(request.user, *COORDINATORS),
        can_transfer=can_view_transfers(request.user, study.pk),
        can_mask=can_manage_masking(request.user, study.pk),
        current=current,
        draft=draft,
        versions=versions,
        sites=sites,
        has_site=active,
        team=team,
        participant_count=study.participants.count(),
        visits_url=reverse("visit-list", query={"study": study.pk}),
        history=_audit_rows(study, sites, team),
        toc=[
            ("study-heading", _("Study")),
            ("schedule-heading", _("Planned visits")),
            ("versions-heading", _("Protocol versions")),
            ("sites-heading", _("Investigator sites")),
            ("team-heading", _("Study team")),
            ("history-heading", _("History")),
        ],
    )


@study_read
def protocol_detail(request, studies, pk):
    protocol = get_object_or_404(
        Protocol.objects.select_related("study", "published_by"), study__in=studies, pk=pk
    )
    draft = protocol.published_at is None
    locked = is_locked(protocol.study_id)
    can_manage = not locked and has_role(request.user, *MANAGERS)
    return _read_record(
        request,
        "protocol_detail",
        protocol,
        page_title=f"{protocol.study.code} · {protocol.label}",
        study=protocol.study,
        protocol=protocol,
        draft=draft,
        picker=StudyPicker(studies=studies),
        **_schedule(request, protocol),
        locked=locked,
        can_edit=draft and can_manage,
        can_mask=can_manage_masking(request.user, protocol.study_id),
        current=protocol.study.current_protocol(),
        open_draft=protocol
        if draft
        else protocol.study.protocols.filter(published_at=None).first(),
        can_manage=can_manage,
        history=_audit_rows(protocol),
    )


@study_read
def participant_list(request, studies, pk):
    study = get_object_or_404(studies, pk=pk)
    return list_response(
        request,
        queryset=study.participants.select_related("site__client").annotate(
            visit_count=Count("visits")
        ),
        columns={
            "code": "code",
            "site": "site__name",
            "organization": "site__client__name",
            "day": "reference_on",
            "visits": "visit_count",
        },
        default_sort="code",
        form_class=SearchFilter,
        search_fields=("code", "site__name", "site__client__name"),
        filter_fields={},
        template="studies/participant_list.html",
        title=_("%(study)s participants") % {"study": study.code},
        placeholder=_("Participant code, site or organization"),
        extra={
            "study": study,
            "can_register": not study.locked
            and has_role(request.user, *COORDINATORS)
            and study.current_protocol() is not None
            and study.study_sites.filter(
                is_active=True, site__is_active=True, site__client__is_active=True
            ).exists(),
        },
    )


@study_read
def participant_detail(request, studies, pk):
    participant = get_object_or_404(
        Participant.objects.select_related("site__client", "study"), study__in=studies, pk=pk
    )
    protocol = participant.study.current_protocol()
    link = get_object_or_404(StudySite, study=participant.study, site=participant.site)
    active = link.is_active and participant.site.is_active and participant.site.client.is_active
    locked = is_locked(participant.study_id)
    can_add = (
        not locked
        and active
        and has_role(request.user, *COORDINATORS)
        and protocol
        and remaining_plans(participant, protocol).exists()
    )
    visits = list(
        participant.visits.select_related("plan__protocol").annotate(
            expected=Count(
                "plan__requirements", filter=Q(plan__requirements__container__isnull=True)
            )
        )
    )
    return _read_record(
        request,
        "participant_detail",
        participant,
        participant=participant,
        page_title=participant.code,
        study=participant.study,
        site_link=link,
        active=active,
        locked=locked,
        visits=visits,
        can_add=can_add,
        current=protocol,
        history=_audit_rows(participant, visits),
    )


def _refine_visits(queryset, data):
    # Scheduled dates have no time component.
    if data["date_from"]:
        queryset = queryset.filter(scheduled_on__gte=data["date_from"])
    if data["date_to"]:
        queryset = queryset.filter(scheduled_on__lte=data["date_to"])
    if data["dispatch"] == "pending":
        queryset = queryset.filter(status=Visit.Status.SCHEDULED, dispatched=False)
    elif data["dispatch"] == "declared":
        queryset = queryset.filter(dispatched=True)
    if data["attention"] == "reconcile":
        return visits_to_reconcile(queryset)
    if data["attention"]:
        queryset = queryset.filter(status=Visit.Status.SCHEDULED, dispatched=True)
        if data["attention"] == "open":
            queryset = queryset.filter(open_count__gt=0)
        else:
            queryset = queryset.filter(received__lt=F("expected"))
    return queryset


@study_read
def visit_list(request, studies):
    return list_response(
        request,
        queryset=visit_queue(studies),
        columns={
            "visit": "plan__name",
            "scheduled": "scheduled_on",
            "status": "status",
            "study": "participant__study__code",
            "participant": "participant__code",
            "site": "participant__site__name",
            "received": "received",
            "open": "open_count",
        },
        default_sort="-scheduled",
        form_class=partial(VisitFilter, studies=studies),
        search_fields=(
            "participant__code",
            "participant__study__code",
            "participant__site__name",
            "plan__name",
            "plan__timepoint",
        ),
        filter_fields={"study": "participant__study", "status": "status"},
        refine=_refine_visits,
        inline=("study", "status", "attention"),
        more=("dispatch", "date_from", "date_to"),
        template="studies/visit_list.html",
        title=_("Visits"),
        placeholder=_("Participant code, visit, study or site"),
    )


@study_read
def visit_detail(request, studies, pk):
    visit = get_object_or_404(visit_queue(studies), pk=pk)
    participant = visit.participant
    locked = is_locked(participant.study_id)
    link = get_object_or_404(StudySite, study=participant.study, site=participant.site)
    requirements = list(visit.requirements().prefetch_related("additional_tests"))
    for first in requirements:
        first.tests = [first, *first.additional_tests.all()]
    return _read_record(
        request,
        "visit_detail",
        visit,
        page_title=visit.label,
        visit=visit,
        site_link=link,
        study=participant.study,
        participant=participant,
        requirements=requirements,
        window_from=visit.window_from,
        window_to=visit.window_to,
        scheduled=visit.status == Visit.Status.SCHEDULED,
        locked=locked,
        can_change=not locked
        and has_role(request.user, *COORDINATORS)
        and (
            visit.status == Visit.Status.SCHEDULED
            or (link.is_active and participant.site.is_active and participant.site.client.is_active)
        )
        and not has_specimen_activity(visit),
        list_url=reverse("visit-list", query=return_list_params(request, VisitFilter)),
        history=_audit_rows(visit),
    )


@study_read
def numeric_limits(request, studies, pk, *, alerts=False):
    require_role(request.user, *MANAGERS)
    study = get_object_or_404(studies, pk=pk)
    # A code may recur across visits or protocol versions with a different unit.
    tests = (
        published_numeric(study.pk)
        .values("test_code", "unit")
        .annotate(requirement_id=Min("pk"))
        .order_by("test_code", "unit")
    )
    versions = study.alert_limits if alerts else study.reference_ranges
    history = versions.select_related("actor", "replaces", "replacement").order_by("-pk")
    access.note(request, AccessKind.HISTORY, target=study)
    return _read_record(
        request,
        "ranges",
        study,
        page_title=_("Alert limits") if alerts else _("Reference ranges"),
        alerts=alerts,
        record_route="study-alert-limit-record" if alerts else "study-range-record",
        record_label=_("Record alert limits") if alerts else _("Record range"),
        correct_route="study-alert-limit-correct" if alerts else "study-range-correct",
        correct_label=_("Correct alert limits") if alerts else _("Correct range"),
        empty_tests=(
            _("Publish a protocol with a numeric test before recording alert limits.")
            if alerts
            else _("Publish a protocol with a numeric test before recording a range.")
        ),
        empty_history=_("No alert limits recorded") if alerts else _("No ranges recorded"),
        study=study,
        tests=Paginator(tests, 10).get_page(request.GET.get("tests")),
        history=Paginator(history, 10).get_page(request.GET.get("history")),
    )
