"""Fictional readings to try independent review, QC holds and sponsor corrections."""

from datetime import timedelta
from decimal import Decimal

from accounts.models import User
from core import release_signing
from studies.ranges import record_range

from .models import Decision, Quality
from .services import request_repeat, review_result, submit_result


def seed_setup(ctx):
    pass


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    analyst = User.objects.get(username="demo_analyst")
    reviewer = User.objects.get(username="demo_reviewer")
    samples = ctx.created["specimens"]
    release_signing.save_rule(
        actor=User.objects.get(username="demo_admin"),
        enabled=True,
        expected_revision=0,
        reason="Demonstrate signed result releases.",
    )

    setup = dict(
        actor=User.objects.get(username="demo_study_manager"),
        study_id=ctx.created["studies"]["AURORA-01"].pk,
        test_code="MX1",
        unit="AU",
        effective_on=ctx.day - timedelta(days=15),
        lower=Decimal("2.00"),
        source="laboratory",
    )
    original = record_range(
        **setup,
        upper=Decimal("4.00"),
        expected_version=0,
        reason="Synthetic comparison limits for MX1.",
    )

    def enter(index, value, *, reason="", previous=0, qc=Quality.PASS):
        return submit_result(
            actor=analyst,
            specimen_id=samples[index].pk,
            expected_revision=previous,
            value=value,
            qc=qc,
            reason=reason,
        )

    def release(entry, **choice):
        return review_result(
            actor=reviewer,
            specimen_id=entry.specimen_id,
            expected_revision=entry.revision,
            decision=Decision.RELEASE,
            confirm_password=ctx.password,
            **choice,
        ).result

    released = []
    for i, value in enumerate(("1.40", "3.72", "4.16", "7.50", "2.36", "6.19")):
        entry = enter(i, value)
        if i != 2:
            released.append(release(entry))
            continue
        repeat = request_repeat(
            actor=analyst,
            request_id=samples[i].test_requests.get().pk,
            expected_revision=1,
            category="qc",
            note="Control failed on the next run.",
        )
        second = submit_result(
            actor=analyst,
            specimen_id=entry.specimen_id,
            expected_revision=1,
            repeat_id=repeat.pk,
            value="4.20",
            qc=Quality.PASS,
            reason="Rechecked after QC.",
        )
        released.append(
            release(
                second,
                reported_id=entry.pk,
                reason="The first run passed its controls. The repeat confirmed the value.",
            )
        )

    record_range(
        **setup,
        upper=Decimal("4.50"),
        expected_version=1,
        replaces_id=original.pk,
        reason="Correct the example upper limit.",
    )
    release(enter(6, "1.83"))
    enter(6, "1.38", reason="Two digits were transposed in the entry.", previous=1)
    enter(7, "5.01")
    entry = enter(8, "7.8")
    review_result(
        actor=reviewer,
        specimen_id=entry.specimen_id,
        expected_revision=entry.revision,
        decision=Decision.RETURN,
        reason="Check the number of decimal places against the source record.",
    )
    enter(9, "3.70", qc=Quality.HOLD, reason="Awaiting the second QC record.")
    # Leave 10 and 11 ready for entry. The last two belong to the second study.
    orbit = [release(enter(12, "1.52")), release(enter(13, "3.15"))]
    ctx.created["results"] = {"released": released, "orbit": orbit}
