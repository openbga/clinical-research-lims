"""Versioned visit schedules. All edits and publication require the draft revision shown."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch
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
        # A test moved to an existing container can predate its first test. Keep the
        # original keys until every first test has its own new, draft-local ID.
        first = {item.pk: item for item in requirements if item.container_id is None}
        additional = [item for item in requirements if item.container_id is not None]
        plan.pk = None
        plan.protocol = draft
        plan.save(force_insert=True)
        for item in requirements:
            item.pk = None
            item.plan = plan
        Requirement.objects.bulk_create(first.values())
        for item in additional:
            item.container = first[item.container_id]
        Requirement.objects.bulk_create(additional)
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
    item = plan.requirements.select_related("container").filter(pk=requirement_id).first()
    if item is None:
        raise ValidationError(_("This requirement is no longer in the visit."))
    return item


def _schedule_snapshot(record):
    values = snapshot(record)
    if isinstance(record, Requirement):
        # Test codes can recur at another visit. Both the plan and its first test
        # can be renamed or removed while the draft is open.
        values["plan_label"] = str(record.plan)
        if record.container_id is not None:
            values["container_code"] = record.container.test_code
    return values


def _save_change(actor, draft, record, action, *, before=None, reason="", remove=False):
    """Record the edited schedule row and the publication revision on the protocol's timeline."""
    before = before or {}
    test = isinstance(record, Requirement)
    if before or (test and record.container_id is not None):
        if test and (not isinstance(reason, str) or "\x00" in reason or len(reason.strip()) > 500):
            raise ValidationError(
                {"reason": _("Enter 1 to %(limit)s characters.") % {"limit": 500}}
            )
        reason = require_reason(reason)
    if remove:
        record.delete()
        after = {}
    else:
        record.full_clean()
        if before and before == _schedule_snapshot(record):
            raise ValidationError(_("Change at least one field before saving."))
        record.save()
        after = _schedule_snapshot(record)
        if (
            test
            and before
            and (
                before["specimen_type"] != record.specimen_type
                or before["storage_condition"] != record.storage_condition
            )
        ):
            members = record.additional_tests.filter(plan_id=record.plan_id)
            affected = list(members.values_list("pk", flat=True))
            if affected:
                members.update(
                    specimen_type=record.specimen_type, storage_condition=record.storage_condition
                )
                after["additional_test_ids"] = affected
    if action == "protocol.test_moved":
        # Make both ends legible even when this test starts or ends on its own.
        before.setdefault("container_code", before["test_code"])
        after.setdefault("container_code", after["test_code"])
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
    test_code,
    specimen_type=None,
    storage_condition=None,
    unit="",
    result_format=ResultFormat.NUMERIC,
    allowed_codes=(),
    requirement_id=None,
    container_id=None,
    reason="",
):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    plan = _plan(draft, plan_id)
    if requirement_id is not None:
        if container_id is not None:
            raise ValidationError(_("Use Move test to change the container."))
        item = _item(plan, requirement_id)
        action = "protocol.requirement_edited"
    elif container_id is not None:
        first = _item(plan, container_id)
        if first.container_id is not None:
            raise ValidationError(_("Add a test to the first test on the container."))
        item = Requirement(
            plan=plan,
            container=first,
            specimen_type=first.specimen_type,
            storage_condition=first.storage_condition,
        )
        action = "protocol.test_added"
    else:
        item = Requirement(plan=plan)
        action = "protocol.requirement_added"
    before = _schedule_snapshot(item) if item.pk else {}
    if item.container_id is not None:
        if specimen_type is None:
            specimen_type = item.specimen_type
        if not isinstance(specimen_type, str) or specimen_type.strip() != item.specimen_type:
            raise ValidationError(
                {"specimen_type": _("Edit the specimen type on the container’s first test.")}
            )
    if not isinstance(specimen_type, str):
        raise ValidationError({"specimen_type": _("Enter a specimen type.")})
    if not isinstance(test_code, str):
        raise ValidationError({"test_code": _("Enter a test code.")})
    if not isinstance(unit, str):
        raise ValidationError({"unit": _("Enter a reporting unit or leave the field blank.")})
    if not isinstance(allowed_codes, (list, tuple)) or not all(
        isinstance(code, str) for code in allowed_codes
    ):
        raise ValidationError({"allowed_codes": _("Enter a list of text codes.")})
    if storage_condition is not None:
        item.storage_condition = storage_condition
    item.result_format = result_format
    item.allowed_codes = list(allowed_codes)
    item.specimen_type, item.test_code, item.unit = (
        specimen_type.strip(),
        test_code.strip(),
        unit.strip(),
    )
    return _save_change(actor, draft, item, action, before=before, reason=reason)


def _require_no_dependents(item):
    if item.additional_tests.exists():
        raise ValidationError(
            _("Move or remove the additional tests before moving or removing the first test.")
        )


def move_destinations(item):
    """Only other first tests in this authorized draft visit can receive the test."""
    if not item.storage_condition:
        return item.plan.requirements.none()
    return (
        item.plan.requirements.filter(
            container__isnull=True,
            specimen_type=item.specimen_type,
            storage_condition=item.storage_condition,
        )
        .exclude(pk=item.pk)
        .exclude(pk=item.container_id)
    )


@transaction.atomic
def move_test(
    *,
    actor,
    study_id,
    protocol_id,
    expected_revision,
    plan_id,
    requirement_id,
    container_id,
    reason,
):
    """An explicit null destination gives an additional test its own expected container."""
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    item = _item(_plan(draft, plan_id), requirement_id)
    _require_no_dependents(item)
    if not item.storage_condition:
        raise ValidationError(_("Edit the first test to set the required condition."))
    before = _schedule_snapshot(item)
    if container_id is None:
        if item.container_id is None:
            raise ValidationError({"container_id": _("This test already has its own container.")})
        item.container = None
    else:
        first = move_destinations(item).filter(pk=container_id).first()
        if first is None:
            raise ValidationError(
                {
                    "container_id": _(
                        "Choose a container with the same specimen type and required "
                        "condition in this visit."
                    )
                }
            )
        item.container = first
    return _save_change(actor, draft, item, "protocol.test_moved", before=before, reason=reason)


@transaction.atomic
def remove_requirement(
    *, actor, study_id, protocol_id, expected_revision, plan_id, requirement_id, reason
):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    item = _item(_plan(draft, plan_id), requirement_id)
    _require_no_dependents(item)
    _save_change(
        actor,
        draft,
        item,
        "protocol.requirement_removed",
        before=_schedule_snapshot(item),
        reason=reason,
        remove=True,
    )


@transaction.atomic
def publish_protocol(*, actor, study_id, protocol_id, expected_revision, reason):
    actor, draft = _draft(actor, study_id, protocol_id, expected_revision)
    tests = Requirement.objects.select_related("container")
    plans = list(draft.plans.prefetch_related(Prefetch("requirements", queryset=tests)))
    if not plans or any(not plan.requirements.all() for plan in plans):
        raise ValidationError(
            _("Add at least one visit and a specimen requirement for every visit.")
        )
    # Recheck the text about to be frozen. Old drafts can predate today's transfer rules.
    draft.clean_fields(exclude=["study", "published_by"])
    for plan in plans:
        plan.clean_fields(exclude=["protocol"])
        for item in plan.requirements.all():
            # The parent is loaded above. Requirement.clean checks both ends of every
            # link, including missing, nested and cross-plan references.
            if not item.storage_condition:
                raise ValidationError(
                    _(
                        "Set the required transport and storage condition on each "
                        "container before publication."
                    )
                )
            item.clean_fields(exclude=["plan", "container"])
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
