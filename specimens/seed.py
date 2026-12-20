"""Synthetic manifests matching the published study schedules from studies.seed."""

from datetime import datetime, time, timedelta

from django.utils import timezone

from accounts.models import User

from . import disposition, outbound, services, storage
from .models import Specimen


def seed_setup(ctx):
    """No specimen catalogs are needed before the study visits exist."""


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    receiver = User.objects.get(username="demo_client_services")
    supervisor = User.objects.get(username="demo_supervisor")
    site = User.objects.get(username="demo_client")
    hospital = User.objects.get(username="demo_client_site")
    now = timezone.now().replace(second=0, microsecond=0)
    accepted = []
    for index, visit in enumerate(ctx.created["visits"]):
        if index in (8, 11):
            continue  # One visit at each portal site still needs a dispatch.
        prefix = f"{'ORB' if index == 10 else 'AUR'}-{index + 1:03}"
        requirements = list(visit.requirements())
        # Keep historical visits on their scheduled day even on resets just after midnight.
        hour = 14 if visit.plan.timepoint == "Afternoon" else 10
        scheduled = timezone.make_aware(datetime.combine(visit.scheduled_on, time(hour)))
        sent = min(scheduled, now - timedelta(hours=2))
        collected = sent - timedelta(minutes=30)
        signer = hospital if index in (6, 7) else receiver if index == 9 else site
        services.dispatch(
            actor=signer,
            visit_id=visit.pk,
            reference=f"MAN-{prefix}",
            collected_at=collected if timezone.localdate(collected) == visit.scheduled_on else None,
            dispatched_at=sent,
            barcodes={
                requirements[0].pk: f"{prefix}-A",
                requirements[1].pk: "" if index == 7 else f"{prefix}-B",
            },
            confirm_omissions=index == 7,
        )
        if index in (7, 9):
            continue
        for number, item in enumerate(visit.specimens.order_by("requirement_id")):
            if index == 5 and number == 0:
                issue = services.mark_missing(
                    actor=receiver,
                    specimen_id=item.pk,
                    expected_revision=item.revision,
                    reason="No matching container at check-in.",
                )
                services.assign_query(
                    actor=receiver,
                    discrepancy_id=issue.pk,
                    assignee=supervisor,
                    expected_revision=issue.revision,
                    reason="follow_up",
                )
                continue
            conditions = []
            if index == 5:
                conditions = ["label_damaged"]
            elif index == 0 and number == 0:
                conditions = ["haemolysed"]
            item = services.receive(
                actor=receiver,
                specimen_id=item.pk,
                expected_revision=item.revision,
                barcode=item.barcode,
                received_at=sent + timedelta(hours=1),
                location="Receiving desk",
                decision=Specimen.Status.HELD if index == 5 else Specimen.Status.ACCEPTED,
                temperature="outside" if index == 5 else "as_required",
                conditions=conditions,
                logger_reference="LOG-006" if index == 5 else "",
                reason="Label requires confirmation." if index == 5 else "",
            )
            if item.status == Specimen.Status.HELD:
                services.answer_query(
                    actor=site,
                    discrepancy_id=item.discrepancies.get().pk,
                    answer="A replacement label was recorded at the site.",
                )
            else:
                accepted.append(item)
        if index == 5:
            extra = services.record_unexpected(
                actor=receiver,
                visit_id=visit.pk,
                barcode=f"{prefix}-X",
                specimen_type="Matrix X",
                received_at=sent + timedelta(hours=1),
                location="Receiving desk",
                reason="Extra container absent from manifest.",
            )
            issue = extra.discrepancies.get()
            services.resolve_query(
                actor=supervisor,
                discrepancy_id=issue.pk,
                expected_revision=issue.revision,
                reason="The site confirmed that the extra container was sent in error.",
            )

    parent = accepted[0]
    child = services.record_aliquot(
        actor=receiver,
        specimen_id=parent.pk,
        expected_revision=parent.revision,
        barcode=f"{parent.barcode}-01",
        occurred_at=parent.received_at + timedelta(minutes=15),
        location="Bench A",
    )
    services.record_custody(
        actor=receiver,
        specimen_id=child.pk,
        expected_revision=child.revision,
        occurred_at=parent.received_at + timedelta(minutes=30),
        location="Archive 1",
    )
    freezer = storage.create_unit(
        actor=supervisor, code="FZ-01", name="Archive", condition="frozen"
    )
    storage.create_unit(
        actor=supervisor, code="RF-01", name="Refrigerator", condition="refrigerated"
    )
    retained = accepted[1]
    for index in (1, 2):
        box = storage.create_box(
            actor=supervisor, unit_id=freezer.pk, code=f"BOX-{index}", rows=4, columns=5
        )
        storage.store(
            actor=receiver,
            specimen_id=retained.pk,
            expected_revision=retained.revision,
            occurred_at=retained.received_at + timedelta(hours=index),
            unit_id=freezer.pk,
            box_id=box.pk,
            row=1,
            column=1,
        )
        retained.refresh_from_db()
    # One participant with two retained containers for the withdrawal journey.
    orbit = ctx.created["studies"]["ORBIT-02"]
    disposition.record_retention(
        actor=User.objects.get(username="demo_study_manager"),
        study_id=orbit.pk,
        kind="instruction",
        agreement="RET-02",
        expected_previous=None,
    )
    box = storage.create_box(actor=supervisor, unit_id=freezer.pk, code="BOX-3", rows=4, columns=5)
    for column, item in enumerate(
        orbit.participants.get().visits.get(plan__day=1).specimens.order_by("barcode"), 1
    ):
        storage.store(
            actor=receiver,
            specimen_id=item.pk,
            expected_revision=item.revision,
            occurred_at=now,
            unit_id=freezer.pk,
            box_id=box.pk,
            row=1,
            column=column,
            reason="Archive agreement RET-02"
            if item.requirement.storage_condition != freezer.condition
            else "",
        )
    ctx.created["specimens"] = accepted


def seed_retained_shipment(ctx):
    """Pack the first participant's Matrix A containers after the example results are released."""
    manager = User.objects.get(username="demo_study_manager")
    receiver = User.objects.get(username="demo_client_services")
    supervisor = User.objects.get(username="demo_supervisor")
    first = ctx.created["specimens"][0]
    instruction = disposition.record_instruction(
        actor=manager,
        study_id=ctx.created["studies"]["AURORA-01"].pk,
        source="sponsor",
        reference="SHIP-01",
        action="ship",
        destination="DEPOT-01",
        participant_id=first.visit.participant_id,
        specimen_types=[first.specimen_type],
    )
    disposition.approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    unit = storage.create_unit(
        actor=supervisor, code="AM-01", name="Dispatch room", condition="ambient"
    )
    box = storage.create_box(actor=supervisor, unit_id=unit.pk, code="BOX-4", rows=4, columns=5)
    items = instruction.items.select_related("specimen").order_by("specimen__barcode")
    for column, item in enumerate(items, 1):
        storage.store(
            actor=receiver,
            specimen_id=item.specimen_id,
            expected_revision=item.specimen.revision,
            occurred_at=timezone.now(),
            unit_id=unit.pk,
            box_id=box.pk,
            row=1,
            column=column,
        )
    outbound.pack(
        actor=receiver,
        study_id=instruction.study_id,
        instruction_id=instruction.pk,
        barcodes=[item.specimen.barcode for item in items],
        condition=unit.condition,
    )
