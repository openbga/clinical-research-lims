"""Draft grouping uses a direct link and a single, shared physical type."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.models.deletion import ProtectedError

from studies.models import Requirement


@pytest.fixture
def plan(study):
    plan = study.protocols.get().plans.create(name="Baseline", day=1)
    for code in ("MX1", "MX2", "MX3"):
        plan.requirements.create(
            test_code=code, storage_condition="ambient", specimen_type="Matrix A", unit="AU"
        )
    return plan


def test_only_direct_same_plan_same_type_links_are_valid(plan):
    first, second, third = plan.requirements.all()
    second.container = first
    second.full_clean()
    second.save()
    with pytest.raises(ProtectedError):
        first.delete()
    other = plan.protocol.plans.create(name="Follow-up", day=2)
    foreign = other.requirements.create(
        test_code="MX1", storage_condition="ambient", specimen_type="Matrix A", unit="AU"
    )
    different = plan.requirements.create(
        test_code="MX4", storage_condition="ambient", specimen_type="Matrix B", unit="AU"
    )
    for target in [third, second, foreign, different]:
        third.container = target
        with pytest.raises(ValidationError) as error:
            third.full_clean()
        assert "container" in error.value.message_dict
        with pytest.raises(DatabaseError, match="first test"), transaction.atomic():
            third.save()
            connection.check_constraints()
    # A valid target alone would not catch making an existing parent into a child.
    for target in [second, third]:
        with pytest.raises(DatabaseError, match="first test"), transaction.atomic():
            plan.requirements.filter(pk=first.pk).update(container=target)
            connection.check_constraints()
    with pytest.raises(DatabaseError), transaction.atomic():
        plan.requirements.create(
            test_code="mx1",
            storage_condition="ambient",
            specimen_type=first.specimen_type,
            container=first,
            unit="AU",
        )
    assert first.additional_tests.get() == second
    assert plan.requirements.filter(container__isnull=True).count() == 3


def test_check_uses_the_final_group_after_an_atomic_type_edit_or_move(plan):
    first, second, third = plan.requirements.all()
    second.container = first
    second.save()
    connection.check_constraints()
    with pytest.raises(DatabaseError, match="first test"), transaction.atomic():
        plan.requirements.filter(pk=first.pk).update(specimen_type="Matrix B")
        connection.check_constraints()
    with transaction.atomic():
        plan.requirements.filter(pk=first.pk).update(specimen_type="Matrix B")
        first.additional_tests.update(specimen_type="Matrix B")
        connection.check_constraints()
    assert plan.requirements.filter(specimen_type="Matrix B").count() == 2
    with transaction.atomic():
        plan.requirements.filter(pk=second.pk).update(container=third, specimen_type="Matrix A")
        plan.requirements.filter(pk=first.pk).update(container=third, specimen_type="Matrix A")
        connection.check_constraints()
    assert list(third.additional_tests.all()) == [first, second]
    assert Requirement.objects.filter(container__isnull=True).get() == third
