"""The required transport and storage condition belongs to the published container."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from results.tests.factories import make_grouped_visit
from studies import protocols
from studies.tests.factories import make_visit


def test_required_choice_and_older_drafts_have_no_assumed_condition(study, manager, client):
    draft = study.protocols.get()
    plan = draft.plans.create(name="Baseline", day=1)
    scope = dict(actor=manager, study_id=study.pk, protocol_id=draft.pk, expected_revision=1)
    fields = dict(specimen_type="Matrix A", test_code="MX1", unit="AU")
    client.force_login(manager)
    url = reverse("requirement-add", args=[plan.pk])
    for value in ("", "incorrect"):
        form = client.post(
            url, {**fields, "storage_condition": value, "expected_revision": 1}
        ).context["form"]
        assert set(form.errors) == {"storage_condition"}
        assert form["test_code"].value() == "MX1"
        with pytest.raises(ValidationError, match="storage_condition"):
            protocols.save_requirement(**scope, **fields, plan_id=plan.pk, storage_condition=value)
    assert not plan.requirements.exists()
    # A draft created by an older deployment can be reviewed but needs an explicit choice.
    item = plan.requirements.create(**fields)
    page = client.get(reverse("protocol-detail", args=[draft.pk]))
    assert b"Not specified" in page.content and not page.context["ready"]
    assert b"Set the required transport" in page.content
    with pytest.raises(ValidationError, match="transport and storage"):
        protocols.publish_protocol(**scope, reason="Reviewed")
    assert not study.current_protocol()
    saved = client.post(
        reverse("requirement-edit", args=[item.pk]),
        {
            **fields,
            "expected_revision": 1,
            "storage_condition": "refrigerated",
            "reason": "Add condition",
        },
    )
    assert saved.status_code == 302
    assert b"Refrigerated" in client.get(saved.url).content
    assert plan.requirements.get().storage_condition == "refrigerated"


def test_amendment_updates_whole_group_and_only_new_visits(manager, staff, client):
    supervisor = staff("supervisor", "supervisor")
    reader = staff("reader", "analyst")
    old = make_grouped_visit(manager, supervisor, reader)
    study = old.participant.study
    draft = protocols.amend_protocol(
        actor=manager, study_id=study.pk, source_id=old.plan.protocol_id, label="2", reason="Revise"
    )
    plan = draft.plans.get()
    first, other = plan.requirements.filter(container=None)
    member = first.additional_tests.first()
    scope = dict(study_id=study.pk, protocol_id=draft.pk, plan_id=plan.pk)
    edit = dict(
        **scope,
        expected_revision=1,
        requirement_id=first.pk,
        specimen_type=first.specimen_type,
        test_code=first.test_code,
        storage_condition="deep_frozen",
        unit=first.unit,
        reason="Revised transport",
    )
    with pytest.raises(PermissionDenied):
        protocols.save_requirement(actor=reader, **edit)
    with pytest.raises(ValidationError, match="share"):
        protocols.save_requirement(
            actor=manager, **{**edit, "requirement_id": member.pk, "test_code": member.test_code}
        )
    with pytest.raises(DatabaseError, match="storage condition"), transaction.atomic():
        first.additional_tests.update(storage_condition="frozen")
        connection.check_constraints()
    protocols.save_requirement(actor=supervisor, **edit)
    connection.check_constraints()
    with pytest.raises(ValidationError, match="Reload"):
        protocols.save_requirement(actor=manager, **edit)
    event = AuditEvent.objects.get(action="protocol.requirement_edited")
    assert event.actor == supervisor and event.reason == "Revised transport"
    assert event.before["storage_condition"] == "ambient"
    assert event.after["storage_condition"] == "deep_frozen"
    assert event.after["additional_test_ids"] == list(
        first.additional_tests.values_list("pk", flat=True)
    )
    client.force_login(manager)
    form = client.get(reverse("requirement-test-add", args=[first.pk])).context["form"]
    assert form["storage_condition"].field.disabled
    assert form["storage_condition"].value() == "deep_frozen"
    with pytest.raises(ValidationError, match="required condition"):
        protocols.move_test(
            actor=manager,
            **scope,
            expected_revision=2,
            requirement_id=member.pk,
            container_id=other.pk,
            reason="Combine",
        )
    protocols.publish_protocol(
        actor=manager,
        study_id=study.pk,
        protocol_id=draft.pk,
        expected_revision=2,
        reason="Checked",
    )
    new = make_visit(study=study, site=old.participant.site)
    assert set(old.plan.requirements.values_list("storage_condition", flat=True)) == {"ambient"}
    assert list(
        new.plan.requirements.order_by("test_code").values_list("storage_condition", flat=True)
    ) == ["deep_frozen"] * 3 + ["ambient"]
    with pytest.raises(DatabaseError), transaction.atomic():
        new.requirements().update(storage_condition="frozen")


def test_set_condition_on_first_test_before_working_with_a_legacy_group(study, manager, client):
    draft = study.protocols.get()
    plan = draft.plans.create(name="Baseline", day=1)
    fields = dict(specimen_type="Matrix A", unit="AU")
    first = plan.requirements.create(**fields, test_code="MX1")
    member = plan.requirements.create(**fields, test_code="MX2", container=first)
    separate = plan.requirements.create(**fields, test_code="MX3")
    client.force_login(manager)
    path = reverse("protocol-detail", args=[draft.pk])
    edit = reverse("requirement-edit", args=[first.pk])
    blocked = [
        reverse("requirement-edit", args=[member.pk]),
        reverse("requirement-test-add", args=[first.pk]),
        reverse("requirement-move", args=[member.pk]),
    ]
    html = client.get(path).content.decode()
    assert edit in html and "Edit the first test to set the required condition." in html
    assert reverse("requirement-remove", args=[member.pk]) in html
    assert reverse("requirement-remove", args=[separate.pk]) in html
    assert reverse("requirement-move", args=[separate.pk]) not in html
    for url in blocked:
        assert url not in html and client.get(url).status_code == 404
        assert client.post(url, {"expected_revision": 1}).status_code == 404
    assert not protocols.move_destinations(member).exists()
    with pytest.raises(ValidationError, match="Edit the first test"):
        protocols.move_test(
            actor=manager,
            study_id=study.pk,
            protocol_id=draft.pk,
            expected_revision=1,
            plan_id=plan.pk,
            requirement_id=member.pk,
            container_id=None,
            reason="Separate",
        )
    saved = client.post(
        edit,
        {
            **fields,
            "test_code": first.test_code,
            "expected_revision": 1,
            "storage_condition": "frozen",
            "reason": "Confirm condition",
        },
    )
    assert saved.status_code == 302
    member.refresh_from_db()
    assert member.storage_condition == "frozen"
    html = client.get(path).content.decode()
    for url in blocked:
        assert url in html and client.get(url).status_code == 200
    assert reverse("requirement-move", args=[separate.pk]) not in html
