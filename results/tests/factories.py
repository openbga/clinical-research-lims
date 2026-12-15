"""A release through both authorized services, including any requested amendment."""

from django.contrib.auth.models import Group

from accounts.models import User
from results import instruments
from results.models import Decision, Quality, Result
from results.services import review_result, submit_result


def worker(role, name=None):
    user = User.objects.create_user(name or role, email=f"{name or role}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


def instrument_file(*rows, run=17, attempt=1, study="TRIAL-01"):
    return (
        instruments.HEADER
        + "".join(f"INS1,{study},SIM01,{run},{attempt},{row}\r\n" for row in rows).encode()
    )


def release_result(specimen, analyst, reviewer, *, value="3.40", reason=""):
    previous = Result.objects.filter(specimen=specimen).order_by("-revision").first()
    entry = submit_result(
        actor=analyst,
        specimen_id=specimen.pk,
        value=value,
        qc=Quality.PASS,
        reason=reason,
        expected_revision=previous.revision if previous else 0,
    )
    decision = review_result(
        actor=reviewer,
        specimen_id=specimen.pk,
        expected_revision=entry.revision,
        decision=Decision.RELEASE,
    )
    return decision.result
