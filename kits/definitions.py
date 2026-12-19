"""Kit versions are scoped to a study. Each approval applies only to its published plan."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Value
from django.db.models.functions import Upper
from django.utils.translation import gettext as _

from accounts.acting import hold_actor
from core.audit import record_event, snapshot
from studies.models import VisitPlan
from studies.permissions import MANAGERS, lock_study
from studies.services import require_revision

from .models import KitDefinition, KitLine, Material
from .services import _quantity, _reason


def current_kit(plan):
    """For an already authorized visit. Never infer a kit from the latest protocol."""
    return plan.kits.filter(state=KitDefinition.State.APPROVED).first()


def _add_lines(definition, items):
    ids = {material.pk for _, material, _ in items}
    materials = {
        m.pk: m for m in Material.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    }
    lines = []
    for container_id, choice, quantity in items:
        material = materials.get(choice.pk)
        if not material or material.revision != choice.revision:
            raise ValidationError(_("The material changed. Choose it again."))
        if _quantity(quantity) <= 0:
            raise ValidationError(_("Enter a positive quantity."))
        line = KitLine(
            definition=definition,
            container_id=container_id,
            material=material,
            code=material.code,
            description=material.description,
            unit=material.unit,
            quantity=quantity,
        )
        # The service has already checked foreign keys and container uniqueness in bulk.
        line.full_clean(exclude=["container", "definition", "material"], validate_constraints=False)
        lines.append(line)
    KitLine.objects.bulk_create(lines)
    return [snapshot(line) for line in lines]


@transaction.atomic
def create_definition(actor, plan, *, code, agreement, reason, containers, extras=()):
    actor = hold_actor(actor)
    study = lock_study(actor, plan.protocol.study_id, *MANAGERS)
    plan = VisitPlan.objects.filter(
        pk=plan.pk, protocol__study=study, protocol__published_at__isnull=False
    ).first()
    if plan is None:
        raise ValidationError(_("Choose a visit from a published protocol."))
    roots = list(plan.requirements.filter(container__isnull=True).values_list("pk", flat=True))
    if not roots or set(roots) != set(containers):
        raise ValidationError(_("Choose one material for each expected container."))
    # The study lock serializes numbering across amendments, including the first draft.
    code = code.strip()
    versions = KitDefinition.objects.filter(study=study).alias(key=Upper("code"))
    previous = versions.filter(key=Upper(Value(code))).aggregate(last=Max("version"))["last"]
    definition = KitDefinition(
        study=study, plan=plan, code=code, version=(previous or 0) + 1, agreement=agreement.strip()
    )
    definition.full_clean()
    definition.save()
    items = [(pk, *containers[pk]) for pk in roots]
    items.extend((None, material, quantity) for material, quantity in extras)
    lines = _add_lines(definition, items)
    record_event(
        actor=actor,
        obj=definition,
        action="kit.drafted",
        reason=_reason(reason),
        after={**snapshot(definition), "lines": lines},
    )
    return definition


def _locked(actor, definition, expected_revision):
    actor = hold_actor(actor)
    study = lock_study(actor, definition.study_id, *MANAGERS)
    current = (
        KitDefinition.objects.select_for_update().filter(study=study, pk=definition.pk).first()
    )
    if current is None:
        raise PermissionDenied
    require_revision(current, expected_revision)
    if current.state == KitDefinition.State.RETIRED:
        raise ValidationError(_("This kit has been retired."))
    return actor, current


def _save(actor, kit, action, reason, *, state=None, component=None):
    before = snapshot(kit)
    kit.revision += 1
    if state:
        kit.state = state
    kit.save(update_fields=["state", "revision"])
    after = snapshot(kit)
    if component:
        after["component"] = component
    record_event(
        actor=actor, obj=kit, action=action, before=before, after=after, reason=_reason(reason)
    )
    return kit


@transaction.atomic
def add_component(actor, definition, *, expected_revision, reason, material, quantity):
    actor, kit = _locked(actor, definition, expected_revision)
    if kit.state != KitDefinition.State.DRAFT:
        raise ValidationError(_("Only a draft can gain components."))
    [component] = _add_lines(kit, [(None, material, quantity)])
    return _save(actor, kit, "kit.component_added", reason, component=component)


@transaction.atomic
def approve_definition(actor, definition, *, expected_revision, reason):
    actor, kit = _locked(actor, definition, expected_revision)
    if current_kit(kit.plan):
        raise ValidationError(_("Retire the approved kit for this visit plan first."))
    return _save(actor, kit, "kit.approved", reason, state=KitDefinition.State.APPROVED)


@transaction.atomic
def retire_definition(actor, definition, *, expected_revision, reason):
    actor, kit = _locked(actor, definition, expected_revision)
    return _save(actor, kit, "kit.retired", reason, state=KitDefinition.State.RETIRED)
