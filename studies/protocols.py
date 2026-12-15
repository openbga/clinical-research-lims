"""Versioned visit schedules. All edits and publication require the draft revision shown."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from accounts.acting import hold_actor
from core.audit import record_event, snapshot

from .models import Protocol, Requirement, ResultFormat, VisitPlan
from .permissions import MANAGERS, lock_study
from .services import require_reason, require_revision


@transaction.atomic
def amend_protocol(*, actor, study_id, source_id, label, reason):
    """Start an editable copy of the current schedule. Existing visits stay on the original."""
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    source = study.current_protocol()
    if source is None or source.pk != source_id:
        raise ValidationError(_("Start an amendment from the current published version."))
    draft = Protocol(study=study, number=source.number + 1, label=label.strip())
    draft.full_clean()
    draft.save()
    record_event(
        actor=actor,
        action="protocol.amendment_started",
        obj=draft,
        after={**snapshot(draft), "source_id": source_id},
        reason=require_reason(reason),
    )
    # The amendment event identifies the frozen source for every copied row.
    for plan in source.plans.prefetch_related("requirements"):
        requirements = list(plan.requirements.all())
        plan.pk = None
        plan.protocol = draft
        plan.save(force_insert=True)
        for item in requirements:
            item.pk = None
            item.plan = plan
        Requirement.objects.bulk_create(requirements)
    return draft


def _draft(actor, study_id, protocol_id, expected_revision):
    actor = hold_actor(actor)
    study = lock_study(actor, study_id, *MANAGERS)
    draft = study.protocols.select_for_update().filter(pk=protocol_id, published_at=None).first()
    if draft is None:
        raise ValidationError(_("Only an unpublished draft can be changed."))
    require_revision(draft, expected_revision)
    return actor, draft


@transaction.atomic
def rename_draft(*, actor, study_id, protocol_id, expected_revision, label, reason):
    """Correct a sponsor version label without changing its internal order or schedule."""
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    label = label.strip()
    if label == draft.label:
        raise ValidationError({"label": _("Enter a different label for this version.")})
    reason = require_reason(reason)
    before = snapshot(draft)
    draft.label = label
    draft.revision += 1
    draft.full_clean()
    draft.save(update_fields=["label", "revision"])
    record_event(
        actor=actor,
        action="protocol.version_edited",
        obj=draft,
        before=before,
        after=snapshot(draft),
        reason=reason,
    )
    return draft


def _plan(draft, plan_id):
    plan = draft.plans.filter(pk=plan_id).first()
    if plan is None:
        raise ValidationError(_("This visit is no longer in the draft."))
    return plan


def _item(plan, requirement_id):
    item = plan.requirements.filter(pk=requirement_id).first()
    if item is None:
        raise ValidationError(_("This requirement is no longer in the visit."))
    return item


def _save_change(actor, draft, record, action, *, before=None, reason="", remove=False):
    """Record the edited schedule row and the publication revision on the protocol's timeline."""
    before = before or {}
    if before:
        reason = require_reason(reason)
    if remove:
        record.delete()
        after = {}
    else:
        record.full_clean()
        if before and before == snapshot(record):
            raise ValidationError(_("Change at least one field before saving."))
        record.save()
        after = snapshot(record)
    draft.revision += 1
    draft.save(update_fields=["revision"])
    record_event(
        actor=actor,
        action=action,
        obj=draft,
        before=before,
        after={**after, "draft_revision": draft.revision},
        reason=reason,
    )
    return record


@transaction.atomic
def save_plan(
    *,
    actor,
    study_id,
    protocol_id,
    expected_revision,
    name,
    day,
    timepoint="",
    early_days=0,
    late_days=0,
    plan_id=None,
    reason="",
):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    plan = _plan(draft, plan_id) if plan_id is not None else VisitPlan(protocol=draft)
    before = snapshot(plan) if plan.pk else {}
    plan.name, plan.timepoint = name.strip(), timepoint.strip()
    plan.day, plan.early_days, plan.late_days = day, early_days, late_days
    action = "protocol.visit_edited" if before else "protocol.visit_added"
    return _save_change(actor, draft, plan, action, before=before, reason=reason)


@transaction.atomic
def remove_plan(*, actor, study_id, protocol_id, expected_revision, plan_id, reason):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    plan = _plan(draft, plan_id)
    if plan.requirements.exists():
        raise ValidationError(_("Remove this visit's requirements before removing the visit."))
    _save_change(
        actor,
        draft,
        plan,
        "protocol.visit_removed",
        before=snapshot(plan),
        reason=reason,
        remove=True,
    )


@transaction.atomic
def save_requirement(
    *,
    actor,
    study_id,
    protocol_id,
    expected_revision,
    plan_id,
    specimen_type,
    test_code,
    unit="",
    result_format=ResultFormat.NUMERIC,
    allowed_codes=(),
    requirement_id=None,
    reason="",
):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    plan = _plan(draft, plan_id)
    item = _item(plan, requirement_id) if requirement_id is not None else Requirement(plan=plan)
    before = snapshot(item) if item.pk else {}
    if not isinstance(unit, str):
        raise ValidationError({"unit": _("Enter a reporting unit or leave the field blank.")})
    if not isinstance(allowed_codes, (list, tuple)) or not all(
        isinstance(code, str) for code in allowed_codes
    ):
        raise ValidationError({"allowed_codes": _("Enter a list of text codes.")})
    item.result_format = result_format
    item.allowed_codes = list(allowed_codes)
    item.specimen_type, item.test_code, item.unit = (
        specimen_type.strip(),
        test_code.strip(),
        unit.strip(),
    )
    action = "protocol.requirement_edited" if before else "protocol.requirement_added"
    return _save_change(actor, draft, item, action, before=before, reason=reason)


@transaction.atomic
def remove_requirement(
    *, actor, study_id, protocol_id, expected_revision, plan_id, requirement_id, reason
):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    item = _item(_plan(draft, plan_id), requirement_id)
    _save_change(
        actor,
        draft,
        item,
        "protocol.requirement_removed",
        before=snapshot(item),
        reason=reason,
        remove=True,
    )


@transaction.atomic
def publish_protocol(*, actor, study_id, protocol_id, expected_revision, reason):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    plans = list(draft.plans.prefetch_related("requirements"))
    if not plans or any(not plan.requirements.all() for plan in plans):
        raise ValidationError(
            _("Add at least one visit and a specimen requirement for every visit.")
        )
    # Recheck the text about to be frozen. Old drafts can predate today's transfer rules.
    draft.clean_fields(exclude=["study", "published_by"])
    for plan in plans:
        plan.clean_fields(exclude=["protocol"])
        for item in plan.requirements.all():
            item.clean_fields(exclude=["plan"])
            item.clean()
    reason = require_reason(reason)
    before = snapshot(draft)
    draft.published_by = actor
    draft.published_at = timezone.now()
    draft.revision += 1
    draft.save(update_fields=["published_by", "published_at", "revision"])
    record_event(
        actor=actor,
        action="protocol.published",
        obj=draft,
        before=before,
        after=snapshot(draft),
        reason=reason,
    )
    return draft
