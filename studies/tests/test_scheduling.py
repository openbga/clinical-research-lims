from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core.models import AuditEvent
from studies import protocols, scheduling, services
from studies.models import Participant, StudyActivity, Visit
from studies.tests.factories import make_visit


def scheduled_plan(manager, draft, *, day, name, timepoint=""):
    key = {"actor": manager, "study_id": draft.study_id, "protocol_id": draft.pk}
    plan = protocols.save_plan(
        **key,
        expected_revision=draft.revision,
        name=name,
        day=day,
        timepoint=timepoint,
        early_days=1,
        late_days=2,
    )
    protocols.save_requirement(
        **key,
        expected_revision=draft.revision + 1,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="X",
        unit="AU",
    )
    draft.refresh_from_db()
    return plan


@pytest.mark.requirement("STU-013", "STU-015")
def test_register_computes_signed_days_and_inclusive_windows_without_exposing_values(
    manager, study, site
):
    draft = study.protocols.get()
    for name, day in [("Before", -1), ("Start", 1), ("Next", 2)]:
        scheduled_plan(manager, draft, day=day, name=name)
    key = {"actor": manager, "study_id": study.pk, "protocol_id": draft.pk}
    args = {**key, "code": "CODED-01", "site_id": site.pk, "reference_on": date(2024, 3, 1)}
    with pytest.raises(ValidationError, match="current protocol"):
        scheduling.register_participant(**args)
    protocols.publish_protocol(**key, expected_revision=draft.revision, reason="Approved")
    participant = scheduling.register_participant(**args)
    visits = list(participant.visits.select_related("plan"))
    assert [v.scheduled_on for v in visits] == [
        date(2024, 2, 29),
        date(2024, 3, 1),
        date(2024, 3, 2),
    ]
    assert visits[0].window_from == date(2024, 2, 28)
    assert visits[0].window_to == date(2024, 3, 2)
    assert visits[1].window_from == date(2024, 2, 29)
    assert visits[1].window_to == date(2024, 3, 3)
    assert all(v.requirements().count() == 1 for v in visits)
    events = AuditEvent.objects.filter(object_type__in=["studies.participant", "studies.visit"])
    assert events.count() == 4
    registration = events.get(action="participant.registered", object_type="studies.participant")
    assert registration.object_id == str(participant.pk)
    assert registration.after == {"study_id": study.pk, "protocol_id": draft.pk, "site_id": site.pk}
    for visit in visits:
        event = events.get(
            action="visit.scheduled", object_type="studies.visit", object_id=str(visit.pk)
        )
        assert event.after == {"plan_id": visit.plan_id}
    for event in events:
        assert event.actor_id == manager.pk and event.study_id == study.pk
        assert not event.before and not event.reason
    with pytest.raises(ValidationError, match="already in the study"):
        scheduling.register_participant(**{**args, "code": "coded-01"})
    with pytest.raises(ValidationError, match="supported date range"):
        scheduling.register_participant(**{**args, "code": "LIMIT", "reference_on": date.max})
    assert Participant.objects.count() == 1
    assert events.count() == 4


@pytest.mark.requirement("STU-014")
def test_later_window_overflow_rolls_back_registration_and_allows_retry(manager, study, site):
    draft = study.protocols.get()
    scheduled_plan(manager, draft, day=1, name="Start")
    scheduled_plan(manager, draft, day=2, name="Next")
    key = {"actor": manager, "study_id": study.pk, "protocol_id": draft.pk}
    protocols.publish_protocol(**key, expected_revision=draft.revision, reason="Approved")
    args = {**key, "code": "LIMIT", "site_id": site.pk}
    events = AuditEvent.objects.filter(study_id=study.pk)
    count = events.count()
    revision = StudyActivity.objects.get(study=study).revision

    # Both targets fit, but only the first visit has room for its two late days.
    with pytest.raises(ValidationError, match="supported date range"):
        scheduling.register_participant(**args, reference_on=date.max - timedelta(days=2))
    assert not Participant.objects.exists()
    assert not Visit.objects.exists()
    assert events.count() == count
    assert StudyActivity.objects.get(study=study).revision == revision

    participant = scheduling.register_participant(**args, reference_on=date.max - timedelta(days=3))
    assert participant.visits.count() == 2
    assert participant.visits.last().window_to == date.max
    assert events.count() == count + 3
    assert StudyActivity.objects.get(study=study).revision == revision + 1


@pytest.mark.requirement("STU-003", "STU-016")
def test_amendment_adds_only_new_timepoints_to_existing_participant_by_explicit_choice(manager):
    first = make_visit(manager)
    participant = first.participant
    study = participant.study
    site = participant.site
    draft = protocols.amend_protocol(
        actor=manager,
        study_id=study.pk,
        source_id=first.plan.protocol_id,
        label="2",
        reason="New time",
    )
    key = {"actor": manager, "study_id": study.pk, "protocol_id": draft.pk}
    protocols.save_plan(
        **key,
        expected_revision=draft.revision,
        plan_id=draft.plans.get().pk,
        name=first.plan.name.upper(),
        timepoint=first.plan.timepoint.lower(),
        day=first.plan.day,
        reason="Update capitalization",
    )
    draft.refresh_from_db()
    added = scheduled_plan(manager, draft, day=2, name=first.plan.name, timepoint="Afternoon")
    protocols.publish_protocol(**key, expected_revision=draft.revision, reason="Approved")
    assert participant.visits.count() == 1
    assert list(scheduling.remaining_plans(participant, draft)) == [added]
    with pytest.raises(ValidationError, match="schedule has changed"):
        scheduling.register_participant(
            actor=manager,
            study_id=study.pk,
            site_id=site.pk,
            protocol_id=first.plan.protocol_id,
            code="P-LATE",
            reference_on=participant.reference_on,
        )
    visit = scheduling.add_visit(**key, participant_id=participant.pk, plan_id=added.pk)
    assert visit.scheduled_on == participant.reference_on + timedelta(days=1)
    assert visit.plan.protocol == draft
    assert participant.visits.get(pk=first.pk).plan.protocol_id == first.plan.protocol_id
    for plan in draft.plans.all():
        with pytest.raises(ValidationError, match="not been scheduled"):
            scheduling.add_visit(**key, participant_id=participant.pk, plan_id=plan.pk)
    current = scheduling.register_participant(
        **key, site_id=site.pk, code="P-NEW", reference_on=participant.reference_on
    )
    assert list(current.visits.values_list("plan__protocol_id", flat=True)) == [draft.pk, draft.pk]


@pytest.mark.requirement("STU-004")
def test_scheduling_requires_live_assignment_and_active_linked_site(manager, staff):
    visit = make_visit(manager)
    other = make_visit(manager, code="TRIAL-2")
    study = visit.participant.study
    form = {
        "study_id": study.pk,
        "protocol_id": visit.plan.protocol_id,
        "code": "P-4",
        "site_id": visit.participant.site_id,
        "reference_on": date(2026, 1, 1),
    }
    colleague = staff("new", "client_services")
    analyst = staff("analyst", "analyst")
    services.add_member(actor=manager, study_id=study.pk, user_id=analyst.pk)
    for actor in [colleague, analyst]:
        with pytest.raises(PermissionDenied):
            scheduling.register_participant(actor=actor, **form)
    services.add_member(actor=manager, study_id=study.pk, user_id=colleague.pk)
    with pytest.raises(ValidationError, match="linked"):
        scheduling.register_participant(
            actor=colleague, **{**form, "site_id": other.participant.site_id}
        )
    services.change_site(
        actor=manager,
        study_id=study.pk,
        site_id=visit.participant.site_id,
        expected_revision=1,
        reason="Close enrollment",
    )
    with pytest.raises(ValidationError, match="linked"):
        scheduling.register_participant(actor=colleague, **form)
    services.change_site(
        actor=manager,
        study_id=study.pk,
        site_id=visit.participant.site_id,
        expected_revision=2,
        reason="Open enrollment",
    )
    added = scheduling.register_participant(actor=colleague, **form)
    assert added.site == visit.participant.site
