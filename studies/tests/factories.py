"""Small published schedules shared by tests for downstream workflows."""

from itertools import count

from django.utils import timezone

from clients.models import Client, ClientSite
from studies.models import (
    Participant,
    Protocol,
    Requirement,
    Study,
    StudyMember,
    StudySite,
    Visit,
    VisitPlan,
)

_counter = count(1)


def make_visit(*staff_users, site=None, study=None, code="TRIAL-01", scheduled_on=None):
    n = next(_counter)
    if site is None:
        site = ClientSite.objects.create(
            client=Client.objects.create(name=f"Example {n}"), name="Main", code="MAIN"
        )
    if study is None:
        study, _ = Study.objects.get_or_create(
            code=code, defaults={"title": "Example trial", "sponsor": "Example sponsor"}
        )
    StudySite.objects.get_or_create(study=study, site=site, defaults={"code": f"S{n}"})
    for user in staff_users:
        StudyMember.objects.get_or_create(study=study, user=user)
    protocol = study.current_protocol()
    if protocol is None:
        from accounts.models import User

        publisher = (
            staff_users[0]
            if staff_users
            else User.objects.create_user(f"publisher{n}", f"publisher{n}@example.invalid")
        )
        protocol = Protocol.objects.create(study=study, number=1, label="Version 1")
        plan = VisitPlan.objects.create(
            protocol=protocol, day=1, name="Baseline", timepoint="Morning"
        )
        Requirement.objects.create(
            plan=plan,
            storage_condition="ambient",
            specimen_type="Matrix A",
            test_code="MX1",
            unit="AU",
        )
        Requirement.objects.create(
            plan=plan,
            storage_condition="ambient",
            specimen_type="Matrix B",
            test_code="MX2",
            unit="AU",
        )
        protocol.published_at = timezone.now()
        protocol.published_by = publisher
        protocol.save()
    else:
        plan = protocol.plans.first()
    date = scheduled_on or timezone.localdate()
    participant = Participant.objects.create(
        study=study, site=site, code=f"P{n:04}", reference_on=date
    )
    return Visit.objects.create(participant=participant, plan=plan, scheduled_on=date)


def amend_result_formats(actor, study):
    """Keep the two test codes but change the formats for newly scheduled visits."""
    from studies import protocols

    source = study.current_protocol()
    draft = protocols.amend_protocol(
        actor=actor,
        study_id=study.pk,
        source_id=source.pk,
        label=f"Version {source.number + 1}",
        reason="Use the new result formats",
    )
    scope = {"actor": actor, "study_id": study.pk, "protocol_id": draft.pk}
    plan = draft.plans.get()
    for revision, (test, result_format, codes) in enumerate(
        [("MX1", "coded", ["007", "A-2", "010"]), ("MX2", "qualitative", [])], 1
    ):
        item = plan.requirements.get(test_code=test)
        protocols.save_requirement(
            **scope,
            expected_revision=revision,
            plan_id=plan.pk,
            requirement_id=item.pk,
            specimen_type=item.specimen_type,
            test_code=test,
            result_format=result_format,
            allowed_codes=codes,
            reason="Use the revised format",
        )
    return protocols.publish_protocol(**scope, expected_revision=3, reason="Checked both formats")
