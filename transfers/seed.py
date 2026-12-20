"""Two synthetic sponsor deliveries: one returned for a new heading, one awaiting a reply."""

from accounts.models import User

from .layout import DEFAULT_HEADERS
from .models import State
from .selectors import preview
from .services import prepare, record_step, save_specification


def seed_setup(ctx):
    """Each specification follows its published study."""


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    actor = User.objects.get(username="demo_data_manager")
    for code in ("AURORA-01", "ORBIT-02", "ZENITH-03"):
        study = ctx.created["studies"][code]
        owner = {"actor": actor, "study_id": study.pk}
        spec = save_specification(
            **owner,
            expected_version=0,
            headers=DEFAULT_HEADERS,
            test_codes={"MX1": "EX01", "MX2": "EX02"},
            reason="Initial example file layout.",
        )
        if code == "ZENITH-03":
            continue  # No participants or releases. Ready for closeout.
        batch = prepare(**owner, token=preview(actor, study).token)
        record_step(
            **owner,
            transfer_id=batch.pk,
            action=State.SENT,
            reference=f"DEMO-{code}",
            confirm_password=ctx.password,
        )
        if code == "AURORA-01":
            record_step(
                **owner,
                transfer_id=batch.pk,
                action=State.REJECTED,
                reference="EXAMPLE-RETURN-01",
                reason="The sponsor expects ASSAY instead of TEST.",
            )
            save_specification(
                **owner,
                expected_version=spec.version,
                headers={
                    **DEFAULT_HEADERS,
                    "test": "ASSAY",
                    "range_lower": "RANGE_LOWER",
                    "range_upper": "RANGE_UPPER",
                    "range_indicator": "RANGE_INDICATOR",
                    "specimen_condition": "SPECIMEN_CONDITION",
                    "repeat_count": "REPEAT_COUNT",
                },
                test_codes=spec.test_codes,
                reason="Use ASSAY and include ranges, specimen condition and repeat count.",
            )
