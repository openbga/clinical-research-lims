"""Inventory belongs to the laboratory. Role checks and history follow every change."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client
from core.concurrency import record_token
from core.models import AuditEvent
from kits import services
from kits.models import Lot, Material

pytestmark = pytest.mark.django_db


def staff(role):
    user = User.objects.create_user(role, f"{role}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def supervisor():
    return staff("supervisor")


@pytest.fixture
def receiver():
    return staff("client_services")


MATERIAL = dict(code="C-14", description="Blue seal", storage="Dry", unit="roll", expires=True)


@pytest.fixture
def material(supervisor):
    return services.save_material(actor=supervisor, **MATERIAL)


@pytest.fixture
def receipt(material):
    today = timezone.localdate()
    return dict(
        material_id=material.pk,
        number="B-40",
        received=today,
        expiry=today + timedelta(days=30),
        reference="REF-1",
        quantity=Decimal("12.625"),
    )


@pytest.fixture
def lot(receiver, receipt):
    return services.receive_lot(actor=receiver, **receipt)


def test_receipt_rules_and_lot_number_per_material(supervisor, receiver, receipt, lot):
    with pytest.raises(ValidationError, match="code"):
        services.save_material(actor=supervisor, **MATERIAL)
    for invalid in (
        {"number": " B-40 "},
        {"expiry": None},
        {"received": timezone.localdate() + timedelta(days=1)},
        {"reference": " "},
        {"quantity": Decimal(0)},
        {"quantity": Decimal("-0.01")},
        {"quantity": Decimal("0.0001")},
        {"quantity": 0.125},
    ):
        with pytest.raises(ValidationError):
            services.receive_lot(actor=receiver, **{**receipt, "number": "B-41", **invalid})
    other = services.save_material(
        actor=supervisor, **{**MATERIAL, "code": "C-15", "expires": False}
    )
    with pytest.raises(ValidationError, match="expiry"):
        services.receive_lot(actor=receiver, **{**receipt, "material_id": other.pk})
    services.receive_lot(actor=supervisor, **{**receipt, "material_id": other.pk, "expiry": None})
    assert list(Lot.objects.values_list("number", flat=True)) == [lot.number, lot.number]
    with pytest.raises(ValidationError, match="expiry"):
        services.save_material(
            actor=supervisor, material_id=other.pk, reason="Rule", **{**MATERIAL, "code": "C-15"}
        )


@pytest.mark.requirement("KIT-001")
def test_corrections_preserve_original_values_and_require_reasons(
    client, supervisor, receiver, material, lot
):
    material_edit = dict(
        actor=supervisor, material_id=material.pk, **{**MATERIAL, "description": "Green seal"}
    )
    lot_edit = dict(
        actor=receiver,
        lot_id=lot.pk,
        number="B-42",
        received=lot.received,
        expiry=lot.expiry,
        reference="REF-2",
    )
    for service, data in [
        (services.save_material, material_edit),
        (services.correct_lot, lot_edit),
    ]:
        with pytest.raises(ValidationError, match="reason"):
            service(**data, reason=" ")
        service(**data, reason="Checked receipt")
        with pytest.raises(ValidationError):
            service(**data, reason="No change")
    event = AuditEvent.objects.get(action="kit.lot_corrected")
    assert event.before["number"] == "B-40" and event.after["number"] == "B-42"
    assert event.actor == receiver and event.reason == "Checked receipt"
    client.force_login(staff("study_manager"))
    page = client.get(reverse("kit-material", args=[material.pk]))
    assert b"Blue seal" in page.content and b"Green seal" in page.content
    page = client.get(reverse("kit-lot", args=[lot.pk]))
    for text in ("REF-1", "REF-2", "Checked receipt"):
        assert text in page.content.decode()


@pytest.mark.requirement("KIT-048")
def test_recount_keeps_quarantine_and_its_reason(supervisor, receiver, lot):
    services.change_state(
        actor=supervisor, lot_id=lot.pk, state=Lot.State.QUARANTINED, reason="Seal check"
    )
    services.adjust_stock(
        actor=receiver, lot_id=lot.pk, quantity=Decimal("8.125"), reason="Recount"
    )
    lot.refresh_from_db()
    assert lot.quantity == Decimal("8.125")
    assert (lot.state, lot.state_reason) == (Lot.State.QUARANTINED, "Seal check")


def assert_adjustment(lot, actor, quantity, reason):
    lot.refresh_from_db()
    assert (lot.quantity, lot.revision) == (quantity, 2)
    event = AuditEvent.objects.get(action="kit.stock_adjusted")
    assert (event.object_type, event.object_id) == ("kits.lot", str(lot.pk))
    assert (event.actor, event.reason) == (actor, reason)
    assert event.before["quantity"] == "12.625" and Decimal(event.after["quantity"]) == quantity


@pytest.mark.requirement("KIT-051")
@pytest.mark.django_db(transaction=True)
def test_competing_counts_save_only_one_adjustment(supervisor, receiver, lot):
    token = record_token(lot)
    ready = Barrier(2, timeout=10)

    def adjust(actor, quantity, reason):
        try:
            ready.wait()
            services.adjust_stock(
                actor=actor, lot_id=lot.pk, quantity=quantity, reason=reason, original_state=token
            )
            return True
        except ValidationError as error:
            assert "This record changed" in str(error)
            return False
        finally:
            connections.close_all()

    counts = [(receiver, Decimal("4.125"), "Recount"), (supervisor, Decimal("7.500"), "Damage")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(adjust, *count) for count in counts]
        outcomes = [future.result(timeout=30) for future in futures]
    assert outcomes.count(True) == 1
    assert_adjustment(lot, *counts[outcomes.index(True)])


@pytest.mark.requirement("KIT-052")
def test_stock_adjustment_and_audit_roll_back_together_before_retry(receiver, lot, monkeypatch):
    change = dict(
        actor=receiver,
        lot_id=lot.pk,
        quantity=Decimal("3.125"),
        reason="Recount",
        original_state=record_token(lot),
    )
    record = services.record_event

    def fail(**kwargs):
        record(**kwargs)
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            services.adjust_stock(**change)
    lot.refresh_from_db()
    assert lot.quantity == Decimal("12.625") and lot.revision == 1
    assert not AuditEvent.objects.filter(action="kit.stock_adjusted").exists()

    services.adjust_stock(**change)
    assert_adjustment(lot, receiver, change["quantity"], change["reason"])


@pytest.mark.requirement("KIT-049")
def test_adjustment_requires_reason_and_allows_zero_but_not_negative_stock(receiver, lot):
    change = dict(actor=receiver, lot_id=lot.pk, quantity=Decimal("0"))
    with pytest.raises(ValidationError, match="reason"):
        services.adjust_stock(**change, reason="  ")
    with pytest.raises(ValidationError, match="quantity"):
        services.adjust_stock(**{**change, "quantity": Decimal("-0.001")}, reason="Bad count")
    services.adjust_stock(**change, reason="Damaged")
    assert_adjustment(lot, receiver, Decimal("0"), "Damaged")
    assert lot.stock_status(timezone.localdate()) == "Used up"
    for data in ({"quantity": -1}, {"state": Lot.State.WITHDRAWN, "state_reason": ""}):
        with pytest.raises(IntegrityError), transaction.atomic():
            Lot.objects.filter(pk=lot.pk).update(**data)


def test_stale_material_and_lot_forms_cannot_overwrite_new_decisions(
    supervisor, receiver, material, receipt, lot
):
    material.refresh_from_db()
    material_token = record_token(material)
    lot_token = record_token(lot)
    services.save_material(
        actor=supervisor,
        material_id=material.pk,
        original_state=material_token,
        reason="Correct label",
        **{**MATERIAL, "code": "C-17"},
    )
    with pytest.raises(ValidationError, match="changed"):
        services.receive_lot(
            actor=receiver, original_state=material_token, **{**receipt, "number": "B-43"}
        )
    count = dict(actor=receiver, lot_id=lot.pk, quantity=Decimal("4.500"), reason="Count")
    with pytest.raises(ValidationError, match="changed"):
        services.adjust_stock(**count, material_state=material_token)
    for state in (Lot.State.QUARANTINED, Lot.State.WITHDRAWN, Lot.State.AVAILABLE):
        data = dict(actor=supervisor, lot_id=lot.pk, state=state)
        with pytest.raises(ValidationError, match="reason"):
            services.change_state(**data, reason="")
        services.change_state(**data, reason="Check recorded")
    with pytest.raises(ValidationError, match="changed"):
        services.adjust_stock(**count, original_state=lot_token)
    lot.refresh_from_db()
    assert lot.state == Lot.State.AVAILABLE and lot.quantity == receipt["quantity"]
    assert AuditEvent.objects.filter(action="kit.status_changed", actor=supervisor).count() == 3


@pytest.mark.requirement("KIT-046")
def test_laboratory_roles_on_reads_forms_and_services(client, receiver, material, lot, receipt):
    overview = reverse("kit-materials")
    detail = reverse("kit-material", args=[material.pk])
    record = reverse("kit-lot", args=[lot.pk])
    change_status = reverse("kit-status-change", args=[lot.pk])
    receive = reverse("kit-lot-receive", args=[material.pk])
    study_manager = staff("study_manager")
    client.force_login(study_manager)
    for path in (overview, detail, record):
        assert client.get(path).status_code == 200
    assert client.post(receive, receipt).status_code == 403
    with pytest.raises(PermissionDenied):
        services.receive_lot(actor=study_manager, **receipt)
    with pytest.raises(PermissionDenied):
        services.adjust_stock(
            actor=study_manager, lot_id=lot.pk, quantity=Decimal("1"), reason="Count"
        )
    client.force_login(receiver)
    assert client.get(receive).status_code == 200
    assert client.post(change_status, {"state": "withdrawn", "reason": "Review"}).status_code == 403
    with pytest.raises(PermissionDenied):
        services.change_state(actor=receiver, lot_id=lot.pk, state="withdrawn", reason="Review")
    with pytest.raises(PermissionDenied):
        services.save_material(actor=receiver, **MATERIAL)
    portal = User.objects.create_user(
        "portal", client=Client.objects.create(name="Demo site", account_number="Z-1")
    )
    for outsider in (portal, staff("analyst")):
        client.force_login(outsider)
        for path in (overview, detail, record, receive):
            assert client.get(path).status_code == 403
    adjust = reverse("kit-stock-adjust", args=[lot.pk])
    client.force_login(receiver)
    form = client.get(adjust).context["form"]
    data = {field.name: field.value() for field in form.hidden_fields()}
    receiver.groups.set(study_manager.groups.all())
    assert client.post(adjust, {**data, "quantity": "1", "reason": "Count"}).status_code == 403
    receiver.groups.clear()
    with pytest.raises(PermissionDenied):
        services.adjust_stock(actor=receiver, lot_id=lot.pk, quantity=Decimal("1"), reason="Count")
    lot.refresh_from_db()
    assert lot.quantity == receipt["quantity"]
    assert not AuditEvent.objects.filter(action="kit.stock_adjusted").exists()


@pytest.mark.requirement("KIT-047")
def test_expiry_window_and_stock_exclusions(client, supervisor, receiver, settings, receipt):
    today = timezone.localdate()
    for number, days, count in [
        ("Today", 0, "1"),
        ("Held", 1, "2"),
        ("Gone", 10, "4"),
        ("Limit", 60, "12.625"),
        ("Later", 61, "8"),
    ]:
        lot = services.receive_lot(
            actor=receiver,
            **{
                **receipt,
                "number": number,
                "expiry": today + timedelta(days=days),
                "quantity": Decimal(count),
            },
        )
        if number == "Today":
            assert lot.stock_status(today) == "Expired"
        elif number == "Held":
            services.change_state(
                actor=supervisor, lot_id=lot.pk, state="quarantined", reason="Seal check"
            )
        elif number == "Gone":
            services.adjust_stock(
                actor=receiver, lot_id=lot.pk, quantity=Decimal("0"), reason="Damaged"
            )
        elif number == "Later":
            services.change_state(
                actor=supervisor, lot_id=lot.pk, state="withdrawn", reason="Recall"
            )
    client.force_login(receiver)
    overview = reverse("kit-materials")
    settings.KIT_EXPIRY_DAYS = 60
    page = client.get(overview)
    assert [lot.number for lot in page.context["expiring"]] == ["Held", "Limit"]
    (stock,) = page.context["materials"]
    assert stock.on_hand == Decimal("23.625")
    assert stock.available == Decimal("12.625")
    settings.KIT_EXPIRY_DAYS = 30
    page = client.get(overview)
    assert [lot.number for lot in page.context["expiring"]] == ["Held"]


@pytest.mark.requirement("KIT-046", "KIT-050")
def test_stock_form_requires_a_reason_and_keeps_stale_input(client, receiver, lot):
    client.force_login(receiver)
    url = reverse("kit-stock-adjust", args=[lot.pk])
    form = client.get(url).context["form"]
    data = {field.name: field.value() for field in form.hidden_fields()}
    data["quantity"] = "5.625"
    assert "reason" in client.post(url, data).context["form"].errors
    data["reason"] = "Recount"
    assert client.post(url, data).url == reverse("kit-lot", args=[lot.pk])
    data["quantity"] = "3.125"
    stale = client.post(url, data)
    assert b"This record changed" in stale.content and b"3.125" in stale.content
    assert_adjustment(lot, receiver, Decimal("5.625"), "Recount")


def test_overview_query_budget(client, receiver, receipt, django_assert_max_num_queries):
    materials = Material.objects.bulk_create(
        [Material(**{**MATERIAL, "code": f"M-{i}"}) for i in range(50)]
    )
    Lot.objects.bulk_create([Lot(**{**receipt, "material_id": item.pk}) for item in materials])
    client.force_login(receiver)
    with django_assert_max_num_queries(42):
        assert client.get(reverse("kit-materials")).status_code == 200


@pytest.mark.requirement("KIT-045")
def test_first_receipt_locks_unit_and_expiry_and_invalidates_open_edit(
    client, supervisor, receiver, material, receipt
):
    client.force_login(supervisor)
    url = reverse("kit-material-correct", args=[material.pk])
    token = client.get(url).context["form"]["original_state"].value()
    services.receive_lot(actor=receiver, **receipt)
    data = {**MATERIAL, "unit": "case", "description": "Seals", "reason": "Recount"}
    del data["expires"]
    stale = client.post(url, {**data, "original_state": token})
    assert b"This record changed" in stale.content
    assert stale.context["form"]["unit"].value() == "case"
    material.refresh_from_db()
    assert material.unit == "roll" and material.description == "Blue seal" and material.expires
    form = client.get(url).context["form"]
    assert form.fields["expires"].disabled and form.fields["unit"].disabled
    with pytest.raises(ValidationError, match="unit"):
        services.save_material(actor=supervisor, material_id=material.pk, expires=True, **data)
    with pytest.raises(ValidationError, match="expiry"):
        services.save_material(
            actor=supervisor, material_id=material.pk, expires=False, **{**data, "unit": "roll"}
        )
    assert not AuditEvent.objects.filter(action="kit.material_corrected").exists()

    # A later correction opened after receipt posts neither disabled field.
    data.pop("unit")
    data["original_state"] = form["original_state"].value()
    assert client.post(url, data).status_code == 302
    data["description"] = "Older form"
    stale = client.post(url, data)
    assert b"This record changed" in stale.content
    form = stale.context["form"]
    assert form["unit"].value() == "roll" and form["expires"].value() is True
    assert form["description"].value() == "Older form"
