"""A release through both authorized services, including any requested amendment."""

from types import SimpleNamespace

from django.contrib.auth.models import Group
from django.utils import timezone

from accounts.models import User
from results import instruments
from results.models import Decision, Quality, TestRequest
from results.services import review_result, submit_result
from specimens.tests.factories import make_specimen
from studies.models import Protocol, ResultFormat, Study, VisitPlan
from studies.tests.factories import make_visit


def worker(role, name=None):
    user = User.objects.create_user(name or role, email=f"{name or role}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


def instrument_file(*rows, run=17, attempt=1, study="TRIAL-01"):
    return (
        instruments.HEADER
        + "".join(f"INS1,{study},SIM01,{run},{attempt},{row}\r\n" for row in rows).encode()
    )


def make_grouped_visit(*staff_users, site=None, code="GROUP-01"):
    """Three formats on one container plus a separate container of the same type."""
    study = Study.objects.create(code=code, title="Example group", sponsor="Example sponsor")
    protocol = Protocol.objects.create(study=study, number=1, label="Version 1")
    plan = VisitPlan.objects.create(protocol=protocol, name="Baseline", day=1)
    first = plan.requirements.create(
        storage_condition="ambient", specimen_type="Matrix A", test_code="MX1", unit="AU"
    )
    first.additional_tests.create(
        plan=plan,
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        test_code="MX2",
        result_format=ResultFormat.CODED,
        allowed_codes=["007", "A-2"],
    )
    first.additional_tests.create(
        plan=plan,
        storage_condition="ambient",
        specimen_type=first.specimen_type,
        test_code="MX3",
        result_format=ResultFormat.QUALITATIVE,
    )
    plan.requirements.create(
        storage_condition="ambient", specimen_type=first.specimen_type, test_code="MX4", unit="AU"
    )
    protocol.published_at = timezone.now()
    protocol.published_by = (
        staff_users[0] if staff_users else worker("study_manager", f"publisher{study.pk}")
    )
    protocol.save()
    return make_visit(*staff_users, site=site, study=study)


def make_grouped_team():
    """A single eligible container with three independent requests."""
    team = SimpleNamespace(
        analyst=worker("analyst"),
        reviewer=worker("reviewer"),
        supervisor=worker("supervisor"),
        manager=worker("data_manager"),
    )
    team.visit = make_grouped_visit(
        team.analyst, team.reviewer, team.supervisor, team.manager, code="TRIAL-01"
    )
    team.study = team.visit.participant.study
    team.specimen = make_specimen(team.visit, barcode="EX-123")
    team.numeric, team.coded, team.text = team.specimen.test_requests.select_related(
        "requirement"
    ).order_by("requirement__test_code")
    return team


def release_result(specimen, analyst, reviewer, *, value="3.40", reason=""):
    if isinstance(specimen, TestRequest):
        request = specimen
        target = {"request_id": request.pk}
    else:
        request = specimen.test_requests.select_related("requirement").get()
        target = {"specimen_id": specimen.pk}
    target["expected_sequence"] = (
        request.dispositions.values_list("sequence", flat=True).last() or 0
    )
    previous = request.results().order_by("-revision").first()
    entry = submit_result(
        actor=analyst,
        **target,
        value=value,
        qc=Quality.PASS,
        reason=reason,
        expected_revision=previous.revision if previous else 0,
    )
    decision = review_result(
        actor=reviewer,
        **target,
        expected_revision=entry.revision,
        decision=Decision.RELEASE,
    )
    return decision.result
