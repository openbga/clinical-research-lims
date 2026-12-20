"""Manifest, receipt and custody transitions.

Every writer holds the account, then study, visit, specimen and discrepancy in that order.
The declaration and the arrival remain distinguishable. A site reply never releases a hold.
Only coded references and state changes enter audit events. Free text stays on the record.
"""

from datetime import datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from accounts.acting import hold_actor, hold_actors
from accounts.roles import has_role
from clients.models import Client, ClientSite
from core.audit import record_event
from kits.models import ContainerCode
from studies.locking import begin_change
from studies.models import Study, Visit
from studies.permissions import lock_study, portal_visits

from .models import (
    ASSIGNMENT_REASONS,
    DISPATCH_LOCATION,
    KIT_FINDINGS,
    KIT_KINDS,
    NO_BARCODE_FINDING,
    QUESTIONS,
    WINDOW_FINDING,
    Arrival,
    Condition,
    CustodyEvent,
    Discrepancy,
    Shipment,
    Specimen,
    Temperature,
    validate_barcode,
)
from .permissions import RECEIVE_ROLES

Status = Specimen.Status
Kind = Discrepancy.Kind
Movement = CustodyEvent.Kind

STALE = gettext_lazy(
    "This record changed. Reload it and review the latest information before saving."
)
DUPLICATE = gettext_lazy("Use another barcode. This one is unavailable.")
_UNSET = object()


def _text(value, field, limit=500):
    value = (value or "").strip()
    if not value or len(value) > limit or "\x00" in value:
        raise ValidationError({field: _("Enter 1 to %(limit)s characters.") % {"limit": limit}})
    return value


def _barcode(value):
    value = _text(value, "barcode", 80)
    validate_barcode(value)
    return value


def _check_time(instant, field, earliest=None):
    if not isinstance(instant, datetime) or timezone.is_naive(instant):
        raise ValidationError({field: _("Enter the date and time.")})
    if instant > timezone.now():
        raise ValidationError({field: _("The event cannot be in the future.")})
    if earliest and instant < earliest:
        raise ValidationError({field: _("The event cannot precede the last recorded movement.")})


def _visit(actor, visit_id, *roles, allow_portal=False):
    if actor is None or not actor.is_active:
        raise PermissionDenied
    is_portal = actor.client_id is not None
    if is_portal and not allow_portal:
        raise PermissionDenied
    study_id = (
        Visit.objects.filter(pk=visit_id).values_list("participant__study_id", flat=True).first()
    )
    if not study_id:
        raise PermissionDenied
    if is_portal:
        Study.objects.select_for_update().get(pk=study_id)
    else:
        lock_study(actor, study_id, *roles)
    visit = (
        Visit.objects.select_for_update(of=("self",))
        .select_related("participant__site", "plan__protocol")
        .get(pk=visit_id)
    )
    if visit.participant.study_id != study_id or visit.plan.protocol.study_id != study_id:
        raise PermissionDenied
    if is_portal:
        site = visit.participant.site
        Client.objects.select_for_update().get(pk=site.client_id)
        ClientSite.objects.select_for_update().get(pk=site.pk)
        if not portal_visits(actor).filter(pk=visit_id).exists():
            raise PermissionDenied
        begin_change(study_id)
    if visit.status != Visit.Status.SCHEDULED:
        raise ValidationError(_("This visit is no longer scheduled. Reload the visit."))
    return visit


def _specimen(actor, specimen_id, *roles, allow_portal=False, expected_revision=_UNSET):
    visit_id = Specimen.objects.filter(pk=specimen_id).values_list("visit_id", flat=True).first()
    visit = _visit(actor, visit_id, *roles, allow_portal=allow_portal)
    specimen = Specimen.objects.select_for_update().get(pk=specimen_id, visit=visit)
    if expected_revision is not _UNSET and specimen.revision != expected_revision:
        raise ValidationError(STALE)
    return specimen


def _kit_containers(visit, codes):
    # The study lock serializes batch checks, dispatch to a site and specimen use.
    # Keep all other reserved barcodes indistinguishable from duplicates.
    candidates = [
        code.upper() for code in codes if code and code.upper().startswith("C") and len(code) == 13
    ]
    return ContainerCode.objects.filter(
        kit__batch__definition__study_id=visit.participant.study_id,
        kit__batch__review__accepted=True,
        kit__shipment_item__discard__isnull=True,
    ).in_bulk(candidates, field_name="code")


def _create_specimen(actor, **values):
    try:
        with transaction.atomic():
            specimen = Specimen.objects.create(**values)
    except IntegrityError as exc:
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if name in {
            "specimens_barcode_unique",
            "kits_codereservation_pkey",
            "specimens_specimen_kit_container_id_key",
        }:
            raise ValidationError(DUPLICATE) from exc
        raise
    after = {"visit": specimen.visit_id, "status": specimen.status, "parent": specimen.parent_id}
    if specimen.kit_container_id:
        after["kit_container"] = specimen.kit_container_id
    record_event(actor=actor, obj=specimen, action="specimen.registered", after=after)
    return specimen


def _require_available(specimen):
    if hasattr(specimen, "disposition_item"):
        raise ValidationError(_("This container is covered by a disposition instruction."))


def _touch(specimen):
    """A newer reply or disposition must invalidate a pending late-receipt form too."""
    specimen.revision += 1
    specimen.save(update_fields=["revision"])


def _transition(actor, specimen, status, *, action):
    previous = specimen.status
    specimen.status = status
    specimen.revision += 1
    specimen.save(update_fields=["status", "received_at", "revision"])
    # What a pending decision can release has changed. Require a fresh review.
    specimen.discrepancies.filter(
        kind__in=(Kind.WINDOW, *KIT_KINDS), resolved_at__isnull=True
    ).update(revision=F("revision") + 1)
    record_event(
        actor=actor,
        obj=specimen,
        action=action,
        before={"status": previous},
        after={"status": status},
    )


def _movement(actor, specimen, kind, when, location, **storage):
    event = CustodyEvent.objects.create(
        specimen=specimen,
        kind=kind,
        occurred_at=when,
        recorded_by=actor,
        location=_text(location, "location", 120),
        **storage,
    )
    record_event(
        actor=actor,
        obj=event,
        action="custody.recorded",
        after={"specimen": specimen.pk, "kind": kind},
    )
    return event


def _open(actor, specimen, kind, finding):
    issue = Discrepancy.objects.create(
        specimen=specimen,
        kind=kind,
        question=QUESTIONS[kind],
        finding=_text(finding, "reason"),
        opened_by=actor,
    )
    record_event(
        actor=actor,
        obj=issue,
        action="discrepancy.opened",
        after={"specimen": specimen.pk, "kind": kind},
    )
    return issue


def _resolve(actor, issue, reason, *, decision=None):
    issue.resolved_at = timezone.now()
    issue.resolved_by = actor
    issue.resolution = _text(reason, "reason")
    issue.revision += 1
    issue.save(update_fields=["resolved_at", "resolved_by", "resolution", "revision"])
    after = {"resolved": True}
    if decision is not None:
        after["kit_decision" if issue.kit_problem else "timing_decision"] = decision
    record_event(actor=actor, obj=issue, action="discrepancy.resolved", after=after)


@transaction.atomic
def dispatch(
    *,
    actor,
    visit_id,
    reference,
    dispatched_at,
    barcodes,
    confirm_omissions=False,
    collected_at=None,
):
    """Declare each expected container once. A blank barcode records an explicit omission."""
    actor = hold_actor(actor)
    visit = _visit(actor, visit_id, *RECEIVE_ROLES, allow_portal=True)
    if Shipment.objects.filter(visit=visit).exists():
        raise ValidationError(_("This visit already has a manifest. Reload the visit."))
    requirements = list(visit.requirements())
    if (
        not visit.plan.protocol.published_at
        or not requirements
        or set(barcodes) != {requirement.pk for requirement in requirements}
    ):
        raise ValidationError(_("Review the specimen requirements for this visit."))
    _check_time(dispatched_at, "dispatched_at")
    if collected_at is not None:
        _check_time(collected_at, "collected_at")
        if collected_at > dispatched_at:
            raise ValidationError({"collected_at": _("Collection cannot be later than dispatch.")})
    codes = {pk: _barcode(value) if value else None for pk, value in barcodes.items()}
    if None in codes.values() and confirm_omissions is not True:
        raise ValidationError({"confirm_omissions": _("Confirm each omission before recording.")})
    shipment = Shipment.objects.create(
        visit=visit,
        reference=_text(reference, "reference", 80),
        collected_at=collected_at,
        collection_timezone=settings.TIME_ZONE if collected_at else None,
        dispatched_at=dispatched_at,
        declared_by=actor,
    )
    record_event(actor=actor, obj=shipment, action="shipment.declared", after={"visit": visit_id})
    containers = _kit_containers(visit, codes.values())
    # A deterministic order for unique barcode reservations across simultaneous studies.
    for req in sorted(requirements, key=lambda row: (codes[row.pk] or "").upper()):
        code = codes[req.pk]
        specimen = _create_specimen(
            actor,
            visit=visit,
            requirement=req,
            barcode=code,
            kit_container=containers.get(code.upper()) if code else None,
            specimen_type=req.specimen_type,
            status=Status.DECLARED if code else Status.NOT_SENT,
        )
        if code:
            _movement(actor, specimen, Movement.DISPATCH, dispatched_at, DISPATCH_LOCATION)
            if shipment.outside_window:
                _open(
                    actor,
                    specimen,
                    Kind.WINDOW,
                    WINDOW_FINDING
                    % {
                        "date": shipment.collection_date,
                        "zone": shipment.collection_timezone,
                        "start": visit.window_from,
                        "end": visit.window_to,
                    },
                )
        else:
            _open(actor, specimen, Kind.NOT_SENT, NO_BARCODE_FINDING)
    return shipment


@transaction.atomic
def mark_missing(*, actor, specimen_id, expected_revision, reason):
    actor = hold_actor(actor)
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, expected_revision=expected_revision)
    if specimen.status != Status.DECLARED:
        raise ValidationError(
            _("Only a declared container awaiting receipt can be marked missing.")
        )
    _transition(actor, specimen, Status.MISSING, action="specimen.missing")
    return _open(actor, specimen, Kind.MISSING, reason)


def _record_arrival(actor, specimen, temperature, conditions, logger_reference, note, *, reason=""):
    if temperature not in Temperature.values:
        raise ValidationError({"temperature": _("Choose a temperature state.")})
    if temperature != Temperature.UNKNOWN and not (
        specimen.requirement_id and specimen.requirement.storage_condition
    ):
        raise ValidationError({"temperature": _("No required condition was specified.")})
    if not isinstance(conditions, (tuple, list)) or any(
        code not in Condition.values for code in conditions
    ):
        raise ValidationError({"conditions": _("Choose conditions from the list.")})
    # Keep one stable order for comparisons and sponsor files.
    codes = [code for code in Condition.values if code in conditions]
    if (
        specimen.status == Status.HELD
        and specimen.requirement_id
        and not (codes or temperature == Temperature.OUTSIDE)
    ):
        raise ValidationError(
            {"conditions": _("A hold needs a condition or a temperature outside the requirement.")}
        )
    if Condition.OTHER in codes:
        note = _text(note, "note", 240)
    elif note.strip():
        raise ValidationError({"note": _("Use a note only for Other.")})
    values = {
        "temperature": temperature,
        "conditions": codes,
        "logger_reference": _text(logger_reference, "logger_reference", 80)
        if logger_reference.strip()
        else "",
        "note": note.strip(),
    }
    if reason:
        previous = specimen.arrival
        if not previous:
            raise ValidationError(_("There is no recorded condition to correct."))
        if all(getattr(previous, key) == value for key, value in values.items()):
            raise ValidationError(_("Change at least one arrival detail."))
    entry = Arrival.objects.create(specimen=specimen, recorded_by=actor, reason=reason, **values)
    record_event(
        actor=actor,
        obj=specimen,
        action="specimen.arrival_corrected" if reason else "specimen.arrival_recorded",
        after={"arrival": entry.pk},
    )


@transaction.atomic
def correct_arrival(
    *,
    actor,
    specimen_id,
    expected_revision,
    temperature,
    reason,
    conditions=(),
    logger_reference="",
    note="",
):
    actor = hold_actor(actor)
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, expected_revision=expected_revision)
    if not specimen.received_at or specimen.parent_id:
        raise ValidationError(_("There is no recorded condition to correct."))
    _record_arrival(
        actor,
        specimen,
        temperature,
        conditions,
        logger_reference,
        note,
        reason=_text(reason, "reason"),
    )
    _touch(specimen)
    specimen.discrepancies.filter(resolved_at__isnull=True).update(revision=F("revision") + 1)
    return specimen


def kit_problems(specimen):
    """Preview at receipt and repeat under lock. Expiry is inclusive of the printed day."""
    visit = specimen.visit
    if not specimen.kit_container_id:
        return [Kind.KIT_UNKNOWN] if visit.participant.study.uses_lab_kits else []
    container = specimen.kit_container
    kit = container.kit
    manifest = visit.shipment
    day = manifest.collection_date or timezone.localdate(manifest.dispatched_at)
    problems = []
    if kit.batch.expiry and kit.batch.expiry < day:
        problems.append(Kind.KIT_EXPIRED)
    if (
        kit.batch.definition.plan_id != visit.plan_id
        or container.line.container.specimen_type != specimen.specimen_type
        or (specimen.requirement_id and container.line.container_id != specimen.requirement_id)
    ):
        problems.append(Kind.KIT_MISMATCH)
    item = getattr(kit, "shipment_item", None)
    if (
        not item
        or item.shipment.study_site.site_id != visit.participant.site_id
        or item.shipment.dispatched_at > manifest.dispatched_at
    ):
        problems.append(Kind.KIT_SITE)
    return problems


def _check_kit(actor, specimen):
    for kind in kit_problems(specimen):
        _open(actor, specimen, kind, KIT_FINDINGS[kind])


def _after_acceptance(specimen):
    pending = set(
        specimen.discrepancies.filter(resolved_at__isnull=True).values_list("kind", flat=True)
    )
    if pending.intersection(KIT_KINDS):
        return Status.KIT
    if Kind.WINDOW in pending:
        return Status.TIMING
    return Status.ACCEPTED


@transaction.atomic
def receive(
    *,
    actor,
    specimen_id,
    expected_revision,
    barcode,
    received_at,
    location,
    decision,
    reason="",
    temperature=Temperature.UNKNOWN,
    conditions=(),
    logger_reference="",
    note="",
):
    """Accept a matched arrival or hold it. A late arrival closes its original missing query."""
    actor = hold_actor(actor)
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, expected_revision=expected_revision)
    if not specimen.can_receive:
        raise ValidationError(_("Only a declared or missing container can be received."))
    if _barcode(barcode) != specimen.barcode:
        raise ValidationError({"barcode": _("This barcode does not match the declared container.")})
    _check_time(received_at, "received_at", specimen.visit.shipment.dispatched_at)
    if decision not in (Status.ACCEPTED, Status.HELD):
        raise ValidationError({"decision": _("Choose whether to accept or hold the container.")})
    if specimen.status == Status.MISSING:
        issue = (
            specimen.discrepancies.select_for_update()
            .filter(kind=Kind.MISSING, resolved_at__isnull=True)
            .first()
        )
        if not issue:
            raise ValidationError(_("This missing container has already been reconciled."))
        _resolve(actor, issue, reason)
    elif decision == Status.ACCEPTED and reason.strip():
        raise ValidationError({"reason": _("Use a reason only for a hold or late receipt.")})
    _check_kit(actor, specimen)
    if decision == Status.ACCEPTED:
        decision = _after_acceptance(specimen)
    specimen.received_at = received_at
    _transition(actor, specimen, decision, action="specimen.received")
    _movement(actor, specimen, Movement.RECEIPT, received_at, location)
    _record_arrival(actor, specimen, temperature, conditions, logger_reference, note)
    if decision == Status.HELD:
        _open(actor, specimen, Kind.UNSUITABLE, reason)
    return specimen


@transaction.atomic
def record_unexpected(
    *,
    actor,
    visit_id,
    barcode,
    specimen_type,
    received_at,
    location,
    reason,
    temperature=Temperature.UNKNOWN,
    conditions=(),
    logger_reference="",
    note="",
):
    """Extras have no link to a planned test. They always open a hold."""
    actor = hold_actor(actor)
    visit = _visit(actor, visit_id, *RECEIVE_ROLES)
    if not hasattr(visit, "shipment"):
        raise ValidationError(_("Record the visit manifest before reconciling additional items."))
    _check_time(received_at, "received_at", visit.shipment.dispatched_at)
    barcode = _barcode(barcode)
    specimen = _create_specimen(
        actor,
        visit=visit,
        barcode=barcode,
        kit_container=_kit_containers(visit, [barcode]).get(barcode.upper()),
        specimen_type=_text(specimen_type, "specimen_type", 120),
        received_at=received_at,
        status=Status.HELD,
    )
    _movement(actor, specimen, Movement.RECEIPT, received_at, location)
    _record_arrival(actor, specimen, temperature, conditions, logger_reference, note)
    _open(actor, specimen, Kind.UNEXPECTED, reason)
    _check_kit(actor, specimen)
    return specimen


def _lock_query(actor, discrepancy_id, *, portal=False, expected_revision=_UNSET):
    specimen_id = (
        Discrepancy.objects.filter(pk=discrepancy_id).values_list("specimen_id", flat=True).first()
    )
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, allow_portal=portal)
    issue = Discrepancy.objects.select_for_update().get(pk=discrepancy_id, specimen=specimen)
    if issue.resolved_at or (
        expected_revision is not _UNSET and issue.revision != expected_revision
    ):
        raise ValidationError(STALE)
    return issue, specimen


@transaction.atomic
def answer_query(*, actor, discrepancy_id, answer, expected_arrival=_UNSET):
    actor = hold_actor(actor)
    if actor is None or actor.client_id is None:
        raise PermissionDenied
    issue, specimen = _lock_query(actor, discrepancy_id, portal=True)
    if specimen.parent_id or not issue.question:
        raise PermissionDenied
    if issue.answered_at:
        raise ValidationError(_("A site reply has already been recorded."))
    if expected_arrival is not _UNSET and expected_arrival != getattr(specimen.arrival, "pk", None):
        raise ValidationError(STALE)
    issue.answer = _text(answer, "answer")
    issue.answered_at = timezone.now()
    issue.answered_by = actor
    issue.revision += 1
    issue.save(update_fields=["answer", "answered_at", "answered_by", "revision"])
    _touch(specimen)
    record_event(actor=actor, obj=issue, action="discrepancy.answered", after={"answered": True})
    return issue


@transaction.atomic
def assign_query(*, actor, discrepancy_id, expected_revision, assignee, reason):
    held = {user.pk: user for user in hold_actors([actor, assignee])}
    actor, assignee = held.get(actor.pk), held.get(assignee.pk)
    issue, specimen = _lock_query(actor, discrepancy_id, expected_revision=expected_revision)
    if (
        not assignee
        or not has_role(assignee, *RECEIVE_ROLES)
        or not specimen.visit.participant.study.members.filter(
            user=assignee, is_active=True
        ).exists()
    ):
        raise ValidationError({"assignee": _("Choose an active member of this study's team.")})
    if issue.assigned_to_id == assignee.pk:
        raise ValidationError({"assignee": _("This person is already assigned.")})
    if reason not in ASSIGNMENT_REASONS:
        raise ValidationError({"reason": _("Choose an assignment reason.")})
    previous = issue.assigned_to_id
    issue.assigned_to = assignee
    issue.revision += 1
    issue.save(update_fields=["assigned_to", "revision"])
    _touch(specimen)
    record_event(
        actor=actor,
        obj=issue,
        action="discrepancy.assigned",
        before={"assigned_to": previous},
        after={"assigned_to": assignee.pk},
        reason=ASSIGNMENT_REASONS[reason],
    )
    return issue


def needs_decision(issue, specimen):
    return (issue.kind == Kind.WINDOW or issue.kit_problem) and specimen.status in (
        Status.TIMING,
        Status.KIT,
    )


@transaction.atomic
def resolve_query(*, actor, discrepancy_id, expected_revision, reason, decision=None):
    actor = hold_actor(actor)
    issue, specimen = _lock_query(actor, discrepancy_id, expected_revision=expected_revision)
    review = needs_decision(issue, specimen)
    if review:
        if decision not in (Status.ACCEPTED, Status.REJECTED):
            raise ValidationError(
                {"decision": _("Choose whether to accept or reject this specimen.")}
            )
    elif decision is not None:
        raise ValidationError(_("Only a received specimen on timing hold needs a timing decision."))
    _resolve(actor, issue, reason, decision=decision)
    if review:
        status = _after_acceptance(specimen) if decision == Status.ACCEPTED else Status.REJECTED
        action = "specimen.kit_reviewed" if issue.kit_problem else "specimen.timing_reviewed"
        _transition(actor, specimen, status, action=action)
    elif issue.kind in (Kind.UNSUITABLE, Kind.UNEXPECTED) and specimen.status == Status.HELD:
        _transition(actor, specimen, Status.REJECTED, action="specimen.rejected")
    else:
        _touch(specimen)
    return issue


@transaction.atomic
def record_custody(*, actor, specimen_id, expected_revision, occurred_at, location):
    actor = hold_actor(actor)
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, expected_revision=expected_revision)
    _require_available(specimen)
    if hasattr(specimen, "placement"):
        raise ValidationError(_("Move the container in storage or take it out for analysis."))
    if not specimen.can_move:
        raise ValidationError(_("Only a container held by the laboratory can be transferred."))
    latest = specimen.custody_events.last()
    _check_time(occurred_at, "occurred_at", latest.occurred_at if latest else specimen.received_at)
    location = _text(location, "location", 120)
    if latest and latest.location == location:
        raise ValidationError({"location": _("Enter a different location.")})
    _touch(specimen)
    return _movement(actor, specimen, Movement.TRANSFER, occurred_at, location)


@transaction.atomic
def record_aliquot(*, actor, specimen_id, expected_revision, barcode, occurred_at, location):
    actor = hold_actor(actor)
    specimen = _specimen(actor, specimen_id, *RECEIVE_ROLES, expected_revision=expected_revision)
    _require_available(specimen)
    if specimen.status != Status.ACCEPTED:
        raise ValidationError(_("Only an accepted primary container can have an aliquot."))
    _check_time(occurred_at, "occurred_at", specimen.received_at)
    child = _create_specimen(
        actor,
        visit_id=specimen.visit_id,
        parent=specimen,
        status=Status.ALIQUOT,
        specimen_type=specimen.specimen_type,
        barcode=_barcode(barcode),
        received_at=occurred_at,
    )
    _movement(actor, child, Movement.ALIQUOT, occurred_at, location)
    _touch(specimen)
    return child
