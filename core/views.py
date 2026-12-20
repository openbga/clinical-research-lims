from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils.cache import add_never_cache_headers
from django.utils.formats import number_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext
from django.views.decorators.http import require_safe

from accounts.roles import effective_roles, has_role, require_staff
from clients.models import Client
from clients.permissions import MANAGE_ROLES as CLIENT_ROLES
from results.alerts import alerts_for
from results.permissions import ENTRY_ROLES, READ_ROLES, REVIEW_ROLES
from results.selectors import State as ResultState
from results.selectors import result_worklist
from specimens.selectors import staff_discrepancies, staff_specimens
from studies.locking import with_lock_state
from studies.models import Protocol, Visit
from studies.permissions import MANAGERS, staff_studies
from transfers.selectors import QUEUES as TRANSFER_QUEUES
from transfers.selectors import study_queue

from . import changelog, preferences
from .concurrency import one_reading, reading_account
from .models import AuditEvent, Lab
from .templatetags.navigation import ITEMS, ROUTE_ITEMS, visible_staff_items

# Each area counts its own records, in navigation order. Feature work adds its area here and its
# queues in _work_queues; a record can appear in several queues of one area.
QUEUE_AREAS = (("records", gettext_lazy("Research")), ("clients", gettext_lazy("Clients")))
QUEUE_STATUS = {
    "hold": gettext_lazy("Needs a decision"),
    "info": gettext_lazy("Waiting"),
    "progress": gettext_lazy("In review"),
    "warning": gettext_lazy("Needs attention"),
    "danger": gettext_lazy("Overdue"),
}
RECENT_CLIENTS = 8


def _queue(
    label, count, url, params, *, area, icon, unit, oldest_at=None, tone="info", note="", status=""
):
    """A destination and its count, labelled with the unit used by the filtered list."""
    return {
        "label": label,
        "count": count,
        "url": f"{reverse(url)}?{urlencode(params)}" if params else reverse(url),
        "oldest_at": oldest_at,
        "tone": tone,
        "icon": icon,
        "note": note,
        "area": area,
        "unit": unit,
        "count_label": _queue_count(count, unit),
        "status": status or QUEUE_STATUS[tone],
    }


def _queue_count(count, unit):
    formats = {
        "study": ngettext("%(count)s study", "%(count)s studies", count),
        "specimen": ngettext("%(count)s specimen", "%(count)s specimens", count),
        "alert": ngettext("%(count)s alert", "%(count)s alerts", count),
        "test_request": ngettext("%(count)s test request", "%(count)s test requests", count),
        "discrepancy": ngettext("%(count)s discrepancy", "%(count)s discrepancies", count),
        "organization": ngettext("%(count)s organization", "%(count)s organizations", count),
    }
    return formats[unit] % {"count": number_format(count, force_grouping=True)}


def _queue_groups(queues):
    groups = []
    for family, name in QUEUE_AREAS:
        rows = [queue for queue in queues if queue["area"] == family]
        if rows:
            # Stable order within each group, with empty queues after those carrying work.
            rows.sort(key=lambda queue: not queue["count"])
            groups.append({"family": family, "name": name, "queues": rows})
    return groups


def _research_queues(user, roles, studies):
    """Each number uses the destination's study scope and counts its unit, even for exports."""
    if roles.intersection(MANAGERS):
        yield _queue(
            _("Protocol drafts"),
            studies.filter(has_draft=True, locked=False).count(),
            "study-list",
            {"draft": "yes"},
            area="records",
            icon="journal-text",
            unit="study",
            status=_("In preparation"),
            note=_("Review the visit plan before publishing the protocol."),
        )
    if roles.intersection(CLIENT_ROLES):
        yield _queue(
            _("Awaiting receipt"),
            staff_specimens(user).filter(status="declared").count(),
            "specimen-list",
            {"status": "declared"},
            area="records",
            icon="inbox",
            unit="specimen",
            note=_("Compare the containers received with the shipment manifest."),
        )
    if roles.intersection((*CLIENT_ROLES, "study_manager")):
        yield _queue(
            _("Open discrepancies"),
            staff_discrepancies(user).filter(resolved_at__isnull=True).count(),
            "discrepancy-list",
            {"state": "open"},
            area="records",
            icon="exclamation-triangle",
            unit="discrepancy",
            tone="warning",
            note=_("Check the site reply and the laboratory decision still needed."),
        )
    if roles.intersection(READ_ROLES):
        # Count each requested test by its current status, including masked work.
        result_counts = dict(
            result_worklist(user)
            .order_by()
            .values("result_state")
            .annotate(total=Count("pk"))
            .values_list("result_state", "total")
        )
        if roles.intersection(ENTRY_ROLES):
            for state, label, note, tone in (
                (
                    ResultState.NEW,
                    _("Awaiting result entry"),
                    _("Enter a result for each requested test."),
                    "info",
                ),
                (
                    ResultState.REPEAT,
                    _("Awaiting repeat"),
                    _("Record the requested repeat result."),
                    "warning",
                ),
                (
                    ResultState.RETURNED,
                    pgettext("dashboard queue", "Returned for correction"),
                    _("Read the review before entering a new revision."),
                    "warning",
                ),
                (
                    ResultState.HOLD,
                    _("Quality holds"),
                    _("Check the quality decision before entering a new revision."),
                    "hold",
                ),
            ):
                yield _queue(
                    label,
                    result_counts.get(state, 0),
                    "result-list",
                    {"state": state},
                    area="records",
                    icon="list-check",
                    unit="test_request",
                    tone=tone,
                    note=note,
                )
        if roles.intersection(REVIEW_ROLES):
            yield _queue(
                _("Alert values to notify"),
                alerts_for(user).filter(notified=False).count(),
                "alert-list",
                {},
                area="records",
                icon="exclamation-triangle",
                unit="alert",
                tone="warning",
                note=_("Record site notification or explain why the site was not notified."),
            )
            yield _queue(
                _("Awaiting independent review"),
                result_counts.get(ResultState.REVIEW, 0),
                "result-list",
                {"state": ResultState.REVIEW},
                area="records",
                icon="check2",
                unit="test_request",
                tone="progress",
                note=_("A different reviewer must decide on each submitted result."),
            )
    if roles.intersection(("data_manager", "supervisor")):
        # A study can appear in more than one transfer queue.
        counts = study_queue(user).aggregate(
            **{key: Count("pk", filter=Q(**params)) for key, params in TRANSFER_QUEUES.items()}
        )
        for queue, label, icon, tone, note in (
            (
                "changed",
                _("Affected deliveries"),
                "exclamation-triangle",
                "warning",
                _("The last delivered revision differs from the current release or is on hold."),
            ),
            (
                "setup",
                _("Transfer setup"),
                "journal-text",
                "info",
                _("Studies without a transfer specification. Publish tests before mapping them."),
            ),
            (
                "ready",
                _("Results to prepare"),
                "file-earmark-arrow-up",
                "info",
                _("Released results for a new file. Check the mapping for any new tests."),
            ),
            (
                "prepared",
                _("Prepared files to review"),
                "file-earmark-arrow-up",
                "info",
                _("Check the file is still current. Never send a superseded preparation."),
            ),
            (
                "sent",
                _("Awaiting sponsor response"),
                "clock-history",
                "info",
                _("Studies with a handoff awaiting the sponsor's acceptance or rejection."),
            ),
            (
                "acknowledgements",
                _("Acknowledgements to review"),
                "exclamation-triangle",
                "warning",
                _("Studies with unresolved row findings, even after a final sponsor response."),
            ),
        ):
            yield _queue(
                label,
                counts[queue],
                "transfer-list",
                {"queue": queue},
                area="records",
                icon=icon,
                tone=tone,
                unit="study",
                note=note,
            )


def _work_queues(user, studies, has_studies):
    """Work waiting for this user. Each queue is shown to the roles that do that work (and may
    open its list); the lists themselves still authorize every request. Feature apps add their
    queues here, in navigation order."""
    roles = effective_roles(user)
    queues = list(_research_queues(user, roles, studies)) if has_studies else []
    if roles & set(CLIENT_ROLES):
        queues.append(
            _queue(
                _("Active organizations without an active contact"),
                Client.objects.filter(is_active=True).exclude(contacts__is_active=True).count(),
                "clients:client-list",
                {"active": "yes", "contacts": "none"},
                area="clients",
                icon="building",
                unit="organization",
                tone="warning",
                status=_("Incomplete"),
                note=_("Add the people the laboratory deals with there."),
            )
        )
    return queues


@transaction.non_atomic_requests
@login_required
@require_safe
def dashboard(request):
    # Use the same account and study assignments for every panel, including the counts.
    with one_reading():
        reading_account(request)
        return _dashboard(request)


def _dashboard(request):
    if request.user.client_id:
        return redirect("portal:home")
    require_staff(request.user)
    studies = with_lock_state(staff_studies(request.user)).annotate(
        has_draft=Exists(
            Protocol.objects.filter(study_id=OuterRef("pk"), published_at__isnull=True)
        )
    )
    recent_studies = list(studies.order_by("-pk")[:8])
    queues = _work_queues(request.user, studies, bool(recent_studies))
    pending_visits = (
        Visit.objects.filter(
            participant__study__in=studies,
            status=Visit.Status.SCHEDULED,
            shipment__isnull=True,
        )
        .select_related("participant__study", "plan")
        .order_by("scheduled_on", "pk")[:5]
    )
    return render(
        request,
        "core/dashboard.html",
        {
            "page_title": _("Dashboard"),
            "queues": queues,
            "queue_groups": _queue_groups(queues),
            "queues_clear": not any(queue["count"] for queue in queues),
            "recent_studies": recent_studies,
            "pending_visits": pending_visits,
            "can_start_study": has_role(request.user, *MANAGERS),
            "recent_clients": []
            if recent_studies
            else Client.objects.order_by("-pk")[:RECENT_CLIENTS],
        },
    )


def health(request):
    return JsonResponse({"status": "ok"})


def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


@login_required
def record_retention(request):
    require_staff(request.user)
    lab = Lab.objects.first()
    return render(
        request,
        "core/record_retention.html",
        {
            "page_title": _("Record retention"),
            "lab": lab,
            "statement": lab.record_retention_statement if lab else "",
            "can_manage_policy": request.user.is_staff
            and request.user.is_superuser
            and has_role(request.user, "admin"),
            "policy_events": AuditEvent.objects.filter(
                object_type="core.lab", object_id="1", action="lab.record_retention_changed"
            )
            .select_related("actor")
            .order_by("-occurred_at")[:20],
        },
    )


def _entry_link(entry, visible):
    """The page an entry points to, when it is a staff menu destination this user has."""
    key = ROUTE_ITEMS.get(entry.link)
    if not entry.link or key not in visible:
        return None
    try:
        return {"url": reverse(entry.link), "label": ITEMS[key].label}
    except NoReverseMatch:
        return None


def _whats_new_month(group, visible, new_ids):
    sections = [
        {
            "label": label,
            "entries": [
                {"entry": entry, "new": entry.id in new_ids, "link": _entry_link(entry, visible)}
                for entry in entries
            ],
        }
        for _, label, entries in group.sections
    ]
    rows = [row for section in sections for row in section["entries"]]
    # Ties retain the full list's impact and date order.
    rows.sort(key=lambda row: (row["new"], row["entry"].highlight), reverse=True)
    return {
        "key": group.start.strftime("%Y-%m"),
        "start": group.start,
        "sections": sections,
        "count": group.count,
        "new_count": sum(row["new"] for row in rows),
        "highlights": rows[:3],
    }


@login_required
def whats_new(request):
    """Every change in changelog.d/, grouped like CHANGELOG.md (core.changelog), for any staff
    account, with or without a lab role. Opening it marks every entry as seen for this user (the
    whats_new.seen preference), which clears the top bar's indicator. Entries that were unread
    when the user arrived are marked New on this visit; an account without a seen mark has
    nothing new (the top bar records one on its first page)."""
    if request.user.client_id is not None:
        raise PermissionDenied(_("What's new is part of the staff workspace."))
    entries = changelog.entries()
    marker = preferences.for_request(request).get(preferences.WHATS_NEW_KEY)
    new_ids = {entry.id for entry in changelog.unread(entries, marker)} if marker else set()
    seen = changelog.seen_marker(entries)
    if seen is not None and request.method != "HEAD":  # a HEAD response shows no entries
        try:
            # Combined with the mark as stored when saving, not as read: a visit in another tab,
            # or on a process of another release whose entries differ, keeps what it marked.
            preferences.save_combined(
                request,
                preferences.WHATS_NEW_KEY,
                lambda stored: changelog.combined_marker(stored, seen, entries),
            )
        except ValueError:
            pass  # too many saved preferences: the indicator stays, the list still shows
        except IntegrityError as error:
            # The account was removed while the page was drawn: nobody to record it for. Any
            # other failure, also of another reference, is raised. (Under ATOMIC_REQUESTS, not
            # used here, the reference is checked only when the request commits.)
            if not preferences.account_removed(error, request.user.pk):
                raise
    visible = visible_staff_items(request.user, request=request)
    return render(
        request,
        "core/whats_new.html",
        {
            "page_title": _("What's new"),
            "groups": [
                _whats_new_month(group, visible, new_ids)
                for group in changelog.group_entries(entries)
            ],
            "new_count": len(new_ids),
        },
    )


def csrf_failure(request, reason=""):
    """Use the normal error shell without echoing CSRF diagnostics or request values. Never
    stored: it answers a form post. A form from a page whose session ended by a limit, sent after
    the person signed in again in another tab (which renewed the CSRF secret), is kept first
    (accounts.kept), and the page says so."""
    from accounts.kept import keep_posted

    kept = keep_posted(request)
    response = render(request, "403.html", {"csrf_failure": True, "kept": kept}, status=403)
    add_never_cache_headers(response)
    return response
