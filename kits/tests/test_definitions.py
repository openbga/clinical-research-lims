"""A published visit plan fixes the container lines. Later decisions preserve that record."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse

from accounts.models import User
from core.models import AccessKind, AccessRecord, AuditEvent
from kits import definitions, services
from kits.models import KitDefinition, KitLine, Material
from kits.tests.test_inventory import staff
from studies.locking import StudyLocked
from studies.models import Protocol, Requirement, StudyCloseout, VisitPlan
from studies.protocols import publish_protocol
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager():
    return staff("study_manager")


@pytest.fixture
def plan(manager):
    return make_visit(manager).plan


@pytest.fixture
def material():
    return Material.objects.create(code="C1", description="Blue cap", unit="each", storage="Dry")


def values(plan, material):
    return dict(
        code="BL",
        agreement="REF-1",
        reason="Agreed list",
        containers={
            r.pk: (material, Decimal("1.125")) for r in plan.requirements.filter(container=None)
        },
    )


@pytest.fixture
def draft(manager, plan, material):
    return definitions.create_definition(manager, plan, **values(plan, material))


@pytest.mark.requirement("KIT-002")
def test_one_line_per_published_container(manager, plan, material):
    protocol = Protocol.objects.create(study=plan.protocol.study, number=2, label="Amended")
    revised = VisitPlan.objects.create(protocol=protocol, day=1, name="Baseline")
    root = Requirement.objects.create(
        plan=revised, test_code="X1", specimen_type="A", unit="AU", storage_condition="ambient"
    )
    shared = Requirement.objects.create(
        plan=revised,
        test_code="X2",
        container=root,
        specimen_type="A",
        unit="AU",
        storage_condition="ambient",
    )
    data = values(revised, material)
    with pytest.raises(ValidationError, match="published"):
        definitions.create_definition(manager, revised, **data)

    publish_protocol(
        actor=manager,
        study_id=protocol.study_id,
        protocol_id=protocol.pk,
        reason="New schedule",
        expected_revision=1,
    )
    for bad in ({}, {shared.pk: data["containers"][root.pk]}, values(plan, material)["containers"]):
        with pytest.raises(ValidationError, match="expected container"):
            definitions.create_definition(manager, revised, **{**data, "containers": bad})
    kit = definitions.create_definition(manager, revised, **data)
    assert kit.lines.get().container == root
    with pytest.raises(DatabaseError), transaction.atomic():
        KitLine.objects.create(definition=kit, container=shared, material=material, quantity=1)


@pytest.mark.requirement("KIT-062")
def test_stale_approval_keeps_the_reason_and_leaves_the_changed_kit_in_draft(
    client, manager, material, draft
):
    client.force_login(manager)
    url = reverse("kit-definition-approve", args=[draft.pk])
    revision = client.get(url).context["form"]["expected_revision"].value()
    definitions.add_component(
        manager,
        draft,
        expected_revision=1,
        material=material,
        quantity=Decimal("1"),
        reason="Add a spare cap",
    )
    response = client.post(url, {"expected_revision": revision, "reason": "Checked first draft"})
    assert response.status_code == 200
    assert b"record changed" in response.content and b"Checked first draft" in response.content
    draft.refresh_from_db()
    assert (draft.state, draft.revision) == ("draft", 2)
    assert draft.lines.get(container=None).quantity == Decimal("1")
    assert not AuditEvent.objects.filter(action="kit.approved").exists()


@pytest.mark.requirement("KIT-060", "KIT-062", "KIT-064")
def test_versions_approval_history_and_exact_quantities(manager, material, draft):
    plan = draft.plan
    assert definitions.current_kit(plan) is None
    actor = staff("supervisor")
    plan.protocol.study.members.create(user=actor)
    with pytest.raises(ValidationError):
        definitions.add_component(
            manager,
            draft,
            expected_revision=1,
            material=material,
            quantity=Decimal("1"),
            reason=" ",
        )
    assert draft.lines.count() == 2
    changed = definitions.add_component(
        manager,
        draft,
        expected_revision=1,
        material=material,
        quantity=Decimal("0.250"),
        reason="Extra cap",
    )
    with pytest.raises(ValidationError, match="changed"):
        definitions.approve_definition(actor, draft, expected_revision=1, reason="Stale")
    approved = definitions.approve_definition(actor, changed, expected_revision=2, reason="Checked")
    assert definitions.current_kit(plan) == approved
    assert list(approved.lines.values_list("quantity", flat=True)) == [
        Decimal("1.125"),
        Decimal("1.125"),
        Decimal("0.250"),
    ]
    with pytest.raises(ValidationError):
        definitions.add_component(
            manager,
            approved,
            expected_revision=3,
            material=material,
            quantity=Decimal("1"),
            reason="Too late",
        )
    second = definitions.create_definition(
        manager, plan, **{**values(plan, material), "code": "bl"}
    )
    assert second.version == 2
    with pytest.raises(ValidationError, match="Retire"):
        definitions.approve_definition(actor, second, expected_revision=1, reason="Conflict")
    assert definitions.current_kit(plan) == approved
    retired = definitions.retire_definition(
        manager, approved, expected_revision=3, reason="Replace"
    )
    with pytest.raises(ValidationError, match="retired"):
        definitions.approve_definition(actor, retired, expected_revision=4, reason="Restore")
    assert definitions.current_kit(plan) is None
    definitions.approve_definition(actor, second, expected_revision=1, reason="Checked again")
    assert definitions.current_kit(plan) == second
    events = list(
        AuditEvent.objects.filter(object_type="kits.kitdefinition", object_id=str(draft.pk))
    )
    assert [(e.actor, e.action, e.reason) for e in events] == [
        (manager, "kit.drafted", "Agreed list"),
        (manager, "kit.component_added", "Extra cap"),
        (actor, "kit.approved", "Checked"),
        (manager, "kit.retired", "Replace"),
    ]
    assert events[0].after["lines"][0]["quantity"] == "1.125"
    assert events[1].after["component"]["quantity"] == "0.250"
    assert events[2].before["state"] == "draft" and events[2].after["state"] == "approved"


def test_immutable_contents_and_material_corrections(manager, draft, material):
    approved = definitions.approve_definition(manager, draft, expected_revision=1, reason="Viewed")
    with pytest.raises(DatabaseError), transaction.atomic():
        approved.lines.update(quantity=2)
    with pytest.raises(DatabaseError), transaction.atomic():
        approved.lines.all().delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        KitLine.objects.create(definition=approved, material=material, quantity=1)
    with pytest.raises(DatabaseError), transaction.atomic():
        KitDefinition.objects.filter(pk=approved.pk).update(agreement="Rewrite")
    with pytest.raises(DatabaseError), transaction.atomic():
        KitDefinition.objects.filter(pk=approved.pk).update(state="draft")
    services.save_material(
        actor=staff("supervisor"),
        material_id=material.pk,
        code="RED",
        description="Red cap",
        unit="box",
        storage="Dry",
        expires=True,
        reason="Correct",
    )
    line = approved.lines.first()
    assert (line.code, line.description, line.unit) == ("C1", "Blue cap", "each")
    with pytest.raises(ValidationError, match="material changed"):
        definitions.create_definition(manager, draft.plan, **values(draft.plan, material))


@pytest.mark.parametrize(
    "bad", [Decimal("0"), Decimal("-1"), Decimal("0.0001"), Decimal("NaN"), 0.5]
)
def test_reject_bad_quantity_and_roll_back(manager, plan, material, bad):
    with pytest.raises(ValidationError):
        definitions.create_definition(
            manager, plan, **values(plan, material), extras=[(material, bad)]
        )
    assert (
        not KitDefinition.objects.exists()
        and not AuditEvent.objects.filter(action="kit.drafted").exists()
    )


@pytest.mark.requirement("KIT-060", "KIT-061")
def test_scope_and_locked_study(client, manager, draft, material):
    study = draft.study
    overview = reverse("study-kits", args=[study.pk])
    create = reverse("kit-definition-create", args=[draft.plan_id])
    approve = reverse("kit-definition-approve", args=[draft.pk])
    retire = reverse("kit-definition-retire", args=[draft.pk])
    receiver = staff("client_services")
    study.members.create(user=receiver)
    outsider = staff("supervisor")
    portal = User.objects.create_user("site", client=study.study_sites.get().site.client)
    for account, status in [(receiver, 403), (portal, 403), (outsider, 404)]:
        client.force_login(account)
        assert client.get(overview).status_code == status
        assert client.get(create).status_code == status
        for url in (approve, retire):
            assert client.post(url, {"reason": "No", "expected_revision": 1}).status_code == status
        for decide in (definitions.approve_definition, definitions.retire_definition):
            with pytest.raises(PermissionDenied):
                decide(account, draft, expected_revision=1, reason="No")
        with pytest.raises(PermissionDenied):
            definitions.create_definition(account, draft.plan, **values(draft.plan, material))
    client.force_login(manager)
    assert client.get(overview, {"kit": "999999"}).status_code == 404
    assert client.get(overview).status_code == 200
    assert AccessRecord.objects.filter(kind=AccessKind.HISTORY).exists()
    assignment = study.members.filter(user=manager)
    assignment.update(is_active=False)
    for decide in (definitions.approve_definition, definitions.retire_definition):
        with pytest.raises(PermissionDenied):
            decide(manager, draft, expected_revision=1, reason="Assignment ended")
    assignment.update(is_active=True)
    StudyCloseout.objects.create(
        study=study, actor=manager, revision=1, locked=True, checklist={}, reason="Done"
    )
    assert b"New kit" not in client.get(overview).content.split(b"<main")[-1].split(b"</main>")[0]
    response = client.post(approve, {"reason": "Keep this", "expected_revision": 1})
    assert b"Keep this" in response.content and b"Study locked" in response.content
    with pytest.raises(StudyLocked):
        definitions.create_definition(manager, draft.plan, **values(draft.plan, material))
    for decide in [definitions.approve_definition, definitions.retire_definition]:
        with pytest.raises(StudyLocked):
            decide(manager, draft, expected_revision=1, reason="No")
    with pytest.raises(StudyLocked):
        definitions.add_component(
            manager, draft, expected_revision=1, material=material, quantity=Decimal(1), reason="No"
        )
    assert KitDefinition.objects.get().revision == 1
    assert AuditEvent.objects.filter(object_type="kits.kitdefinition").get().action == "kit.drafted"


def test_lookup_and_stale_selection(client, manager, plan, material):
    url = reverse("lookup", args=["kit-components"])
    client.force_login(staff("analyst"))
    assert client.get(url).status_code == 403
    client.force_login(manager)
    Material.objects.bulk_create(
        Material(code=f"M{i}", description="Plain", unit="each", storage="Dry") for i in range(25)
    )
    assert client.get(url).json()["more"]
    assert len(client.get(url, {"page": 2}).json()["results"]) == 6
    [option] = client.get(url, {"q": "c1 cap"}).json()["results"]
    assert option["text"] == "C1 · Blue cap · each"
    data = {"code": "NEW", "agreement": "SP-11", "reason": "Plan"}
    for root in plan.requirements.all():
        data[f"material_{root.pk}"] = option["value"]
        data[f"quantity_{root.pk}"] = "1.100"
    other = Material.objects.get(code="M0")
    data[f"material_{root.pk}"] = f"{other.pk}:1"
    Material.objects.filter(pk=material.pk).update(revision=2)
    response = client.post(reverse("kit-definition-create", args=[plan.pk]), data)
    assert b"The material changed." in response.content
    assert b"1.100" in response.content
    assert f'value="{material.pk}:2"'.encode() not in response.content
    assert f'value="{other.pk}:1" selected'.encode() in response.content
    assert not KitDefinition.objects.exists()


@pytest.mark.requirement("KIT-065")
@pytest.mark.django_db(transaction=True)
def test_concurrent_approvals_leave_one_kit_and_one_decision(manager, draft, material):
    other = definitions.create_definition(manager, draft.plan, **values(draft.plan, material))
    supervisor = staff("supervisor")
    draft.study.members.create(user=supervisor)
    ready = Barrier(2, timeout=10)

    def approve(actor, kit):
        try:
            ready.wait()
            definitions.approve_definition(actor, kit, expected_revision=1, reason="Reviewed")
        except ValidationError as error:
            assert "Retire" in str(error)
            return False
        finally:
            connections.close_all()
        return True

    actors = [manager, supervisor]
    kits = [draft, other]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(approve, actors, kits, timeout=30))
    assert outcomes.count(True) == 1
    winner = outcomes.index(True)
    assert definitions.current_kit(draft.plan) == kits[winner]
    remaining = KitDefinition.objects.get(state="draft")
    assert remaining == kits[outcomes.index(False)] and remaining.revision == 1
    event = AuditEvent.objects.get(action="kit.approved")
    assert (event.actor, event.object_id, event.reason) == (
        actors[winner],
        str(kits[winner].pk),
        "Reviewed",
    )
    assert (event.before["state"], event.after["state"]) == ("draft", "approved")


@pytest.mark.requirement("KIT-063", "KIT-066")
@pytest.mark.parametrize(
    ("decide", "action", "state"),
    [
        (definitions.approve_definition, "kit.approved", "approved"),
        (definitions.retire_definition, "kit.retired", "retired"),
    ],
    ids=["approve", "retire"],
)
def test_kit_decision_requires_a_reason_and_rolls_back_with_its_audit(
    manager, draft, monkeypatch, decide, action, state
):
    kit = draft
    if state == "retired":
        kit = definitions.approve_definition(manager, draft, expected_revision=1, reason="Checked")
    supervisor = staff("supervisor")
    kit.study.members.create(user=supervisor)
    original = (kit.state, kit.revision)
    history = AuditEvent.objects.filter(object_type="kits.kitdefinition", object_id=str(kit.pk))
    previous = set(history)
    with pytest.raises(ValidationError, match="reason"):
        decide(supervisor, kit, expected_revision=kit.revision, reason=" ")

    record = definitions.record_event

    def fail(**kwargs):
        record(**kwargs)
        raise RuntimeError("Audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(definitions, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit failed"):
            decide(supervisor, kit, expected_revision=kit.revision, reason="Agreement updated")
    kit.refresh_from_db()
    assert (kit.state, kit.revision) == original
    assert set(history.all()) == previous

    decide(supervisor, kit, expected_revision=kit.revision, reason="Agreement updated")
    kit.refresh_from_db()
    assert (kit.state, kit.revision) == (state, original[1] + 1)
    event = history.get(action=action)
    assert (event.actor, event.reason) == (supervisor, "Agreement updated")
    assert (event.before["state"], event.before["revision"]) == original
    assert (event.after["state"], event.after["revision"]) == (kit.state, kit.revision)
    assert set(history.all()) == previous | {event}
