"""Only assigned receiving staff and supervisors may read or act on a kit batch."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import AccessKind, AccessRecord
from kits import assembly, definitions, services
from kits.models import KitBatch
from kits.tests.test_assembly import ready_kit
from kits.tests.test_inventory import staff
from specimens.services import dispatch
from studies.models import StudyCloseout, Visit
from studies.tests.factories import make_visit

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(client):
    supervisor, receiver = staff("supervisor"), staff("client_services")
    visit = make_visit(supervisor, receiver)
    material = services.save_material(
        actor=supervisor, code="BC", description="Cap", unit="each", storage="Dry", expires=True
    )
    today = timezone.localdate()
    for number, days in (("SECOND", 6), ("OLD", 0), ("FIRST", 3)):
        lot = services.receive_lot(
            actor=receiver,
            material_id=material.pk,
            number=number,
            expiry=today + timedelta(days=days),
            quantity=Decimal(18),
            reference="REF",
            received=today,
        )
    kit = ready_kit(supervisor, visit, lot.material)
    client.force_login(receiver)
    return supervisor, receiver, kit, lot


@pytest.mark.requirement("KIT-055")
def test_assembly_form_defaults_stale_choices_and_label_sheet(client, setup):
    supervisor, receiver, kit, lot = setup
    assert b"Assemble kits" in client.get(reverse("kit-batches")).content
    url = reverse("kit-assemble", args=[kit.pk])
    response = client.get(url)
    assert b"OLD" not in response.content
    assert response.content.index(b"FIRST") < response.content.index(b"SECOND")
    data = {"count": 5}
    for line in kit.lines.all():
        key = f"lot_{line.pk}"
        data[key] = response.context["form"][key].value()
        assert data[key] == f"{lot.pk}:1"
    assert client.post(url, data).status_code == 302
    stale = client.post(url, data)
    assert b"This lot changed" in stale.content
    assert stale.context["form"].fields[key].choices[0][0] == ""
    batch = KitBatch.objects.get()
    detail = reverse("kit-batch", args=[batch.pk])
    assert client.post(detail + "?action=check").status_code == 403
    assert b"Another account" in client.get(detail).content
    assert AccessRecord.objects.filter(
        kind=AccessKind.HISTORY, object_type="kits.kitbatch", account=receiver
    ).exists()
    sheet = client.post(detail + "?action=labels")
    assert "no-store" in sheet.headers["Cache-Control"]
    assert sheet.content.count(b"data:image/png;base64,") == 15
    assert kit.study.code.encode() in sheet.content and b"Baseline" in sheet.content
    for item in batch.kits.all():
        assert item.code.encode() in sheet.content
        for code in item.containers.all():
            assert code.code.encode() in sheet.content
            assert code.line.container.specimen_type.encode() in sheet.content
    assert client.post(detail + "?action=labels").status_code == 302
    assert b"required" in client.post(detail + "?action=reprint").content
    reprint = client.post(detail + "?action=reprint", {"reprint-reason": "Damaged"})
    assert reprint.content.count(b"data:image/png;base64,") == 15
    client.force_login(supervisor)
    assert client.post(detail + "?action=reject", {"reject-reason": " "}).status_code == 200
    assert not hasattr(batch, "review")
    assert (
        client.post(detail + "?action=reject", {"reject-reason": "Wrong labels"}).status_code == 302
    )
    assert b"codes void" in client.get(detail).content
    assert client.post(detail + "?action=reprint", {"reprint-reason": "Damaged"}).status_code == 302
    assert assembly.history(batch).count() == 4


@pytest.mark.requirement("KIT-053", "KIT-054")
def test_scope_withdrawal_and_closeout(client, setup):
    supervisor, receiver, kit, lot = setup
    batch = assembly.assemble(
        receiver, kit, count=1, choices={line.pk: lot for line in kit.lines.all()}
    )
    code = batch.kits.get().code.encode()
    detail = reverse("kit-batch", args=[batch.pk])
    create = reverse("kit-assemble", args=[kit.pk])
    stock = reverse("kit-lot", args=[lot.pk])
    services.change_state(actor=supervisor, lot_id=lot.pk, state="withdrawn", reason="Recall")
    assert client.get(stock).content.count(code) == 1
    client.force_login(supervisor)
    response = client.get(detail)
    assert b"Check the lot details" in response.content
    assert b"?action=check" not in response.content
    assert b"?action=reject" in response.content
    manager = staff("study_manager")
    kit.study.members.create(user=manager)
    portal = User.objects.create_user("site", client=kit.study.study_sites.get().site.client)
    for user in (manager, portal):
        client.force_login(user)
        assert client.get(reverse("kit-batches")).status_code == 403
        assert client.get(create).status_code == 403
        assert client.get(detail).status_code == 403
        assert client.post(detail + "?action=labels").status_code == 403
    kit.study.members.filter(user=receiver).update(is_active=False)
    client.force_login(receiver)
    assert code not in client.get(stock).content
    assert kit.study.code.encode() not in client.get(reverse("kit-batches")).content
    assert client.get(detail).status_code == 404
    assert client.post(create, {}).status_code == 404
    assert client.post(detail + "?action=labels").status_code == 404
    StudyCloseout.objects.create(
        study=kit.study, actor=manager, revision=1, locked=True, checklist={}, reason="Done"
    )
    client.force_login(supervisor)
    assert code in client.get(detail).content
    assert client.post(detail + "?action=check").status_code == 302
    assert client.post(detail + "?action=labels").status_code == 302
    assert assembly.history(batch).count() == 1


def test_draft_and_retired_kits_never_expose_lots(client, setup):
    supervisor, receiver, kit, lot = setup
    definitions.retire_definition(supervisor, kit, expected_revision=2, reason="New agreement")
    draft = definitions.create_definition(
        supervisor,
        kit.plan,
        code="DRAFT",
        agreement="REF",
        reason="Proposed",
        containers={root.pk: (lot.material, Decimal("1")) for root in kit.plan.requirements.all()},
    )
    for definition in (draft, kit):
        url = reverse("kit-assemble", args=[definition.pk])
        assert client.get(url).status_code == 404
        assert client.post(url, {}).status_code == 404


def test_withdrawal_traces_each_container_lot_and_shared_components_in_scope(client, setup):
    supervisor, receiver, kit, lot = setup
    other = lot.material.lots.get(number="SECOND")
    extra = services.receive_lot(
        actor=receiver,
        material_id=lot.material_id,
        number="EXTRA",
        quantity=Decimal(10),
        received=lot.received,
        expiry=lot.expiry,
        reference="REF",
    )
    lines = kit.lines.exclude(container=None)
    batch = assembly.assemble(
        receiver,
        kit,
        count=1,
        choices={
            lines[0].pk: lot,
            lines[1].pk: other,
            kit.lines.get(container=None).pk: extra,
        },
    )
    assembly.review(supervisor, batch, accepted=True)
    item = batch.kits.get()
    first, second = (item.containers.get(line=line) for line in lines)
    dispatch(
        actor=receiver,
        visit_id=Visit.objects.get().pk,
        reference="VISIT-1",
        dispatched_at=timezone.now(),
        barcodes={lines[0].container_id: first.code, lines[1].container_id: second.code},
    )
    detail = reverse("kit-batch", args=[batch.pk])
    assert b"All kits in this batch have been used." in client.get(detail).content
    with pytest.raises(ValidationError, match="used"):
        assembly.issue_labels(receiver, batch)
    assert not assembly.history(batch).filter(action="kit.labels").exists()

    stock = reverse("kit-lot", args=[lot.pk])
    assert first.code.encode() not in client.get(stock).content
    for component in (lot, extra):
        services.change_state(
            actor=supervisor, lot_id=component.pk, state="withdrawn", reason="Recall"
        )
    page = client.get(stock)
    assert reverse("specimen-detail", args=[first.specimen.pk]).encode() in page.content
    assert first.code.encode() in page.content and second.code.encode() not in page.content
    shared = reverse("kit-lot", args=[extra.pk])
    page = client.get(shared)
    assert first.code.encode() in page.content and second.code.encode() in page.content

    manager = staff("study_manager")
    kit.study.members.create(user=manager)
    kit.study.members.filter(user=receiver).update(is_active=False)
    for account in (manager, receiver):
        client.force_login(account)
        page = client.get(shared)
        assert page.status_code == 200
        assert first.code.encode() not in page.content and second.code.encode() not in page.content
        assert item.code.encode() not in page.content
