"""Fictional studies, codes, sponsor names and laboratory requirements for the public tour."""

from datetime import timedelta

from accounts.models import User

from .protocols import (
    amend_protocol,
    publish_protocol,
    remove_plan,
    remove_requirement,
    save_plan,
    save_requirement,
)
from .scheduling import register_participant
from .services import add_member, add_site, create_study


def seed_setup(ctx):
    """All schedule setup belongs to a study and follows the client directory."""


def _create(manager, code, title, sponsor, sites):
    study = create_study(actor=manager, code=code, title=title, sponsor=sponsor, label="1.0")
    for role in ("supervisor", "client_services", "analyst", "reviewer", "data_manager"):
        add_member(
            actor=manager,
            study_id=study.pk,
            user_id=User.objects.get(username=f"demo_{role}").pk,
        )
    for index, site in enumerate(sites, start=1):
        add_site(actor=manager, study_id=study.pk, site_id=site.pk, code=f"S{index:02}")
    return study


def _initial_schedule(manager, study):
    draft = study.protocols.get()
    identity = {"actor": manager, "study_id": study.pk, "protocol_id": draft.pk}
    for day, name, point in [(1, "Baseline", "Morning"), (2, "Follow-up", "Afternoon")]:
        draft.refresh_from_db()
        plan = save_plan(
            **identity,
            expected_revision=draft.revision,
            name=name,
            timepoint=point,
            day=day,
            late_days=1,
        )
        for matrix, code in [("Matrix A", "MX1"), ("Matrix B", "MX2")]:
            draft.refresh_from_db()
            save_requirement(
                **identity,
                expected_revision=draft.revision,
                plan_id=plan.pk,
                specimen_type=matrix,
                storage_condition="frozen" if code == "MX2" else "ambient",
                test_code=code,
                unit="AU",
            )
    draft.refresh_from_db()
    return publish_protocol(
        **identity, expected_revision=draft.revision, reason="Example schedule ready for use."
    )


def _amend(manager, study, source):
    draft = amend_protocol(
        actor=manager,
        study_id=study.pk,
        source_id=source.pk,
        label="2.0",
        reason="Retire the follow-up visit for new participants.",
    )
    plan = draft.plans.get(day=2)
    identity = {"actor": manager, "study_id": study.pk, "protocol_id": draft.pk, "plan_id": plan.pk}
    for requirement in plan.requirements.all():
        draft.refresh_from_db()
        remove_requirement(
            **identity,
            expected_revision=draft.revision,
            requirement_id=requirement.pk,
            reason="Follow-up no longer required.",
        )
    draft.refresh_from_db()
    remove_plan(
        **identity,
        expected_revision=draft.revision,
        reason="Remove the retired follow-up.",
    )
    draft.refresh_from_db()
    return publish_protocol(
        actor=manager,
        study_id=study.pk,
        protocol_id=draft.pk,
        expected_revision=draft.revision,
        reason="New schedule approved for this example.",
    )


def seed_records(ctx):
    if not ctx.created.get("fresh"):
        return
    manager = User.objects.get(username="demo_study_manager")
    clients = ctx.created["clients"]
    main = clients["EXDERM"].sites.get(code="MAIN")
    surgery = clients["EXCH"].sites.get(code="SURG")
    hospital = clients["EXCH"].sites.get(code="MAIN")
    aurora = _create(
        manager,
        "AURORA-01",
        "Aurora longitudinal study",
        "Example Research Foundation",
        [main, surgery, hospital],
    )
    orbit = _create(manager, "ORBIT-02", "Orbit observational study", "Example University", [main])
    visits = []

    def register(study, protocol, site, code, *, days_ago):
        participant = register_participant(
            actor=manager,
            study_id=study.pk,
            protocol_id=protocol.pk,
            site_id=site.pk,
            code=code,
            reference_on=ctx.day - timedelta(days=days_ago),
        )
        visits.extend(
            participant.visits.select_related(
                "plan__protocol",
                "participant__site__client",
                "participant__study",
            )
        )

    first = _initial_schedule(manager, aurora)
    register(aurora, first, main, "A-001", days_ago=10)
    register(aurora, first, main, "A-002", days_ago=8)
    register(aurora, first, main, "A-003", days_ago=6)
    register(aurora, first, surgery, "A-004", days_ago=4)
    current = _amend(manager, aurora, first)
    register(aurora, current, surgery, "A-005", days_ago=2)
    register(aurora, current, hospital, "A-006", days_ago=1)
    second = _initial_schedule(manager, orbit)
    # The unsent Day 2 visit is in its window throughout the shared demo's reset cycle.
    register(orbit, second, main, "O-001", days_ago=1)
    amend_protocol(
        actor=manager,
        study_id=orbit.pk,
        source_id=second.pk,
        label="1.1",
        reason="Demonstration draft for reviewing visit windows.",
    )
    # Enrollment ended before the first participant. All closeout checks are clear.
    zenith = _create(manager, "ZENITH-03", "Zenith feasibility study", "Example University", [main])
    _initial_schedule(manager, zenith)
    ctx.created["studies"] = {s.code: s for s in [aurora, orbit, zenith]}
    ctx.created["visits"] = visits
