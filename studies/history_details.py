"""Before and after values for events already scoped by history_events.events."""

from django.db.models import OuterRef, Subquery
from django.urls import reverse
from django.utils.translation import gettext as _

from results.models import AlertNotification, RepeatRequest, RequestDisposition, Result, TestRequest
from results.ranges import limits
from specimens.models import Arrival, Discrepancy, Specimen
from transfers.models import State

from . import history_events
from .models import Visit
from .templatetags.study_history import study_event_label
from .views import _schedule_text

ROUTES = {
    "studies.protocol": "protocol-detail",
    "studies.visit": "visit-detail",
    "studies.participant": "participant-detail",
    "specimens.specimen": "specimen-detail",
    "results.testrequest": "result-request-detail",
    "transfers.transfer": "transfer-detail",
}


def _facts(event, values):
    if not values:
        return ""
    if event.kind == "protocol":
        return _schedule_text(values)
    if "status" in values:
        choices = Visit.Status if event.kind == "visit" else Specimen.Status
        return dict(choices.choices).get(values["status"], values["status"])
    if "state" in values:
        return State(values["state"]).label
    if "locked" in values:
        return _("Locked") if values["locked"] else _("Open")
    if "is_active" in values:
        return _("Active") if values["is_active"] else _("Suspended")
    return " · ".join(f"{key}={value}" for key, value in values.items() if value is not None)


def _results(rows):
    # The selector has authorized these exact revisions. Resolve the preceding entry
    # and request by BOTH test and specimen, never by the shared container alone.
    ids = [e.object_id for e in rows if e.object_type == "results.result"]
    if not ids:
        return {}, {}
    previous = Result.objects.filter(
        specimen_id=OuterRef("specimen_id"),
        test_code=OuterRef("test_code"),
        revision=OuterRef("revision") - 1,
    )
    requests = TestRequest.objects.filter(
        specimen_id=OuterRef("specimen_id"), requirement__test_code=OuterRef("test_code")
    )
    results = (
        Result.objects.filter(pk__in=ids)
        .select_related("review__reported", "reference_range", "alert_limit")
        .annotate(
            previous_id=Subquery(previous.values("pk")[:1]),
            request_id=Subquery(requests.values("pk")[:1]),
        )
        .in_bulk()
    )
    prior = Result.objects.select_related(
        "reference_range",
        "alert_limit",
        "review__reported__reference_range",
        "review__reported__alert_limit",
    ).in_bulk({r.previous_id for r in results.values() if r.previous_id})
    return results, prior


def _references(rows, study):
    """Resolve immutable decisions kept off the general study and specimen timelines."""

    def keys(key, kind):
        return {e.after[key] for e in rows if e.kind == kind and key in e.after}

    ranges = study.reference_ranges.select_related("replaces").in_bulk(keys("range", "study"))
    alerts = study.alert_limits.select_related("replaces").in_bulk(keys("alert_limit", "study"))
    protections = study.protected_tests.in_bulk(keys("protection", "masking"))
    grants = study.result_access_decisions.select_related("user").in_bulk(
        keys("access_decision", "masking")
    )
    closeouts = study.closeouts.in_bulk(keys("closeout", "closeout"))
    for event in rows:
        facts = event.after
        if event.kind == "study" and ("range" in facts or "alert_limit" in facts):
            if "range" in facts:
                entry, route = ranges[facts["range"]], "study-ranges"
            else:
                entry, route = alerts[facts["alert_limit"]], "study-alert-limits"
            event.url = reverse(route, args=[study.pk])
            event.code = entry.test_code
            if entry.replaces:
                event.old = f"{entry.replaces.effective_on} · {limits(entry.replaces)}"
            event.new = f"{entry.effective_on} · {limits(entry)}"
            event.reason = entry.reason
        elif event.kind == "masking":
            if "protection" in facts:
                item = protections[facts["protection"]]
                event.new = item.test_code
            else:
                item = grants[facts["access_decision"]]
                event.new = item.user.username
            event.reason = item.reason
        elif event.kind == "closeout":
            event.reason = closeouts[facts["closeout"]].reason


def _requests(rows):
    # An event references a decision by ID. Require a match to the authorized
    # request as well, including when two tests share the specimen.
    requests = [e for e in rows if e.kind == "request"]
    if not requests:
        return
    ids = [e.object_id for e in requests]
    decisions = RequestDisposition.objects.filter(request_id__in=ids).in_bulk(
        [e.after["disposition"] for e in requests if "disposition" in e.after]
    )
    repeats = RepeatRequest.objects.select_related("after").in_bulk(
        [e.after["repeat"] for e in requests if "repeat" in e.after]
    )
    targets = TestRequest.objects.select_related("requirement").in_bulk(ids)
    for event in requests:
        target = targets[int(event.object_id)]
        event.code = target.requirement.test_code
        if "repeat" in event.after:
            repeat = repeats[event.after["repeat"]]
            if (repeat.after.specimen_id, repeat.after.test_code) == (
                target.specimen_id,
                event.code,
            ):
                event.new, event.reason = repeat.get_category_display(), repeat.note
        else:
            decision = decisions[event.after["disposition"]]
            if decision.request_id == target.pk:
                event.new, event.reason = decision.get_action_display(), decision.reason


def _arrival_text(entry):
    # The portal summary deliberately leaves the staff-only details out.
    details = [entry.summary]
    if entry.logger_reference:
        details.append(f"{_('Temperature logger reference')} · {entry.logger_reference}")
    if entry.note:
        details.append(f"{_('Note for Other')} · {entry.note}")
    return " · ".join(details)


def _arrivals(rows, study):
    events = [e for e in rows if e.kind == "specimen" and "arrival" in e.after]
    if not events:
        return
    arrivals = Arrival.objects.filter(specimen__visit__participant__study=study)
    previous = arrivals.filter(specimen_id=OuterRef("specimen_id"), pk__lt=OuterRef("pk")).order_by(
        "-pk"
    )
    entries = arrivals.annotate(previous_id=Subquery(previous.values("pk")[:1])).in_bulk(
        [e.after["arrival"] for e in events]
    )
    prior = arrivals.in_bulk({entry.previous_id for entry in entries.values() if entry.previous_id})
    for event in events:
        entry = entries[event.after["arrival"]]
        event.new = _arrival_text(entry)
        event.reason = entry.reason
        if entry.previous_id:
            event.old = _arrival_text(prior[entry.previous_id])


def describe(rows, study):
    """Present one authorized page or CSV batch. Keep lookups bounded by record type."""
    results, prior = _results(rows)
    issues = Discrepancy.objects.in_bulk([e.object_id for e in rows if e.kind == "discrepancy"])
    notifications = AlertNotification.objects.in_bulk(
        [e.object_id for e in rows if e.object_type == "results.alertnotification"]
    )
    for e in rows:
        e.label = study_event_label(e.action)
        e.category = history_events.KINDS[e.kind]
        e.old, e.new = _facts(e, e.before), _facts(e, e.after)
        if e.object_type == "results.result":
            result = results[int(e.object_id)]
            e.url = reverse("result-request-detail", args=[result.request_id])
            e.code = result.test_code
            if e.action == "result.submitted":
                e.old = ""
                e.new = result.history_title
                if result.previous_id:
                    # An amendment follows the reported observation, which may
                    # precede the last entered repeat.
                    previous = prior[result.previous_id].reported
                    e.old = previous.history_title
                    for field, label in (
                        ("reference_range", _("Reference range")),
                        ("alert_limit", _("Alert limits")),
                    ):
                        before, after = getattr(previous, field), getattr(result, field)
                        if before != after:
                            if before:
                                e.old += f" · {label} · {limits(before)}"
                            if after:
                                e.new += f" · {label} · {limits(after)}"
                e.reason = result.reason
            else:
                e.old = result.history_title
                e.new = result.reported.observation_label if result.released_at else e.label
                e.reason = result.review.reason
        elif e.kind == "discrepancy":
            issue = issues[int(e.object_id)]
            e.url = reverse(
                "specimen-detail", args=[issue.specimen_id], fragment=f"issue-{e.object_id}"
            )
            if e.action == "discrepancy.opened":
                e.new = issue.get_kind_display()
                e.reason = issue.finding
            elif e.action == "discrepancy.resolved":
                e.new = issue.resolution
            elif e.action == "discrepancy.answered":
                e.new = issue.answer
        elif e.object_type == "results.alertnotification":
            notification = notifications[int(e.object_id)]
            e.url = reverse("alert-detail", args=[notification.result_id])
            e.reason = notification.correction_reason or notification.reason
        elif e.object_type in ROUTES:
            e.url = reverse(ROUTES[e.object_type], args=[e.object_id])
        elif e.object_type in ("specimens.custodyevent", "specimens.shipment"):
            e.url = (
                reverse("specimen-detail", args=[e.after["specimen"]])
                if "specimen" in e.after
                else reverse("visit-detail", args=[e.after["visit"]])
            )
        else:
            route = {
                "closeout": "study-closeout",
                "masking": "study-masking",
                "transfer": "transfer-study",
            }.get(e.kind, "study-detail")
            e.url = reverse(route, args=[study.pk])
    _references(rows, study)
    _requests(rows)
    _arrivals(rows, study)
    return rows
