"""Result formats and ordered code lists are part of the published schedule."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from core.models import AuditEvent
from studies import protocols
from studies.models import Requirement
from studies.tests.factories import amend_result_formats, make_visit
from studies.views import _schedule_text


def test_schedule_history_predating_formats_is_numeric():
    old = {"test_code": "MX1", "specimen_type": "Matrix A", "unit": "AU"}
    assert _schedule_text(old) == "MX1 · Matrix A · Numeric · AU"


@pytest.fixture
def draft(study, manager):
    protocol = study.protocols.get()
    scope = {"actor": manager, "study_id": study.pk, "protocol_id": protocol.pk}
    plan = protocols.save_plan(**scope, expected_revision=1, name="Visit A", day=1)
    return scope, plan


def test_validate_format_and_each_exact_code_before_saving(draft, staff):
    scope, plan = draft
    fields = {
        **scope,
        "expected_revision": 2,
        "plan_id": plan.pk,
        "specimen_type": "Matrix A",
        "storage_condition": "ambient",
        "test_code": "EX1",
    }
    for result_format, unit, codes, field in [
        ("unknown", "", [], "result_format"),
        ("numeric", " ", [], "unit"),
        ("numeric", None, [], "unit"),
        ("numeric", "AU", ["01"], "allowed_codes"),
        ("qualitative", "AU", [], "unit"),
        ("qualitative", "", ["01"], "allowed_codes"),
        ("coded", "AU", ["01"], "unit"),
        ("coded", "", [], "allowed_codes"),
        *[
            ("coded", "", value, "allowed_codes")
            for value in [
                "ABC",
                [7],
                [""],
                ["A", "a"],
                ["SS", "ß"],
                ["-1"],
                ["=X"],
                ["@X"],
                ["X+"],
                ["X\tY"],
                ["A "],
                ["A" * 41],
                [str(n) for n in range(101)],
            ]
        ],
    ]:
        with pytest.raises(ValidationError) as exc:
            protocols.save_requirement(
                **fields, result_format=result_format, unit=unit, allowed_codes=codes
            )
        assert field in exc.value.message_dict
    codes = ["A" * 40, "Ä.1/X_2-3", *(str(n) for n in range(98))]
    with pytest.raises(PermissionDenied):
        protocols.save_requirement(
            **{**fields, "actor": staff("other", "supervisor")},
            result_format="coded",
            allowed_codes=codes,
        )
    assert not plan.requirements.exists()
    item = protocols.save_requirement(**fields, result_format="coded", allowed_codes=codes)
    item.refresh_from_db()
    assert item.allowed_codes == codes and item.unit == ""
    with pytest.raises(ValidationError, match="Reload"):
        protocols.save_requirement(**fields, result_format="qualitative")
    event = AuditEvent.objects.get(action="protocol.requirement_added")
    assert event.after["allowed_codes"] == codes
    assert event.after["result_format"] == "coded"


def test_database_checks_shape_and_publication_rechecks_code_contents(draft):
    scope, plan = draft
    # Simulate an insert from a still-running instance of the preceding release.
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO studies_requirement(plan_id, specimen_type, test_code, unit)
               VALUES (%s, 'Matrix A', 'MX1', 'AU')""",
            [plan.pk],
        )
    item = plan.requirements.get()
    assert (item.result_format, item.allowed_codes) == ("numeric", [])
    for changes in [
        {"unit": ""},
        {"result_format": "invalid"},
        {"result_format": "qualitative"},
        {"result_format": "coded", "unit": ""},
        {"result_format": "coded", "unit": "", "allowed_codes": [str(n) for n in range(101)]},
        {"allowed_codes": ["01"]},
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            plan.requirements.update(**changes)
    assert item.storage_condition == ""
    plan.requirements.update(storage_condition="frozen")
    for codes in [["A", "a"], ["+invalid"], ["A", "  "]]:
        plan.requirements.update(result_format="coded", unit="", allowed_codes=codes)
        with pytest.raises(ValidationError) as exc:
            protocols.publish_protocol(**scope, expected_revision=2, reason="Check schedule")
        assert "allowed_codes" in exc.value.message_dict
    assert plan.protocol.study.current_protocol() is None


def test_protocol_amendment_preserves_order_and_prior_formats(manager, client):
    visit = make_visit(manager)
    study = visit.participant.study
    original = visit.requirements().first()
    published = amend_result_formats(manager, study)
    assert original.result_format == "numeric" and original.unit == "AU"
    item = published.plans.get().requirements.get(test_code="MX1")
    assert item.allowed_codes == ["007", "A-2", "010"]
    with pytest.raises(DatabaseError), transaction.atomic():
        Requirement.objects.filter(pk=item.pk).update(allowed_codes=["X"])
    copy = protocols.amend_protocol(
        actor=manager, study_id=study.pk, source_id=published.pk, label="3.0", reason="New version"
    )
    copied = copy.plans.get().requirements.get(test_code="MX1")
    assert copied.pk != item.pk and copied.result_format == "coded"
    assert copied.allowed_codes == item.allowed_codes
    client.force_login(manager)
    page = client.get(reverse("protocol-detail", args=[published.pk]))
    assert (
        "Numeric · AU → MX1 · Matrix A · Ambient · Coded · 007, A-2, 010" in page.content.decode()
    )
    assert "Numeric · AU" in client.get(reverse("visit-detail", args=[visit.pk])).content.decode()
    form = client.get(reverse("requirement-edit", args=[copied.pk])).context["form"]
    assert form["allowed_codes"].value() == "007\nA-2\n010"


def test_coded_form_keeps_input_and_handles_crlf(draft, client):
    scope, plan = draft
    client.force_login(scope["actor"])
    url = reverse("requirement-add", args=[plan.pk])
    posted = {
        "expected_revision": 2,
        "specimen_type": "Matrix A",
        "storage_condition": "ambient",
        "test_code": "MX",
        "result_format": "coded",
        "unit": "AU",
        "allowed_codes": "007\r\nX\r\nx",
    }
    form = client.post(url, posted).context["form"]
    assert set(form.errors) == {"unit", "allowed_codes"}
    assert form["allowed_codes"].value() == posted["allowed_codes"]
    posted.update(unit="", allowed_codes="007\r\nA-2\r\n010\r\n")
    response = client.post(url, posted)
    assert response.url == reverse(
        "protocol-detail", args=[plan.protocol_id], query={"plan": plan.pk}
    )
    assert plan.requirements.get().allowed_codes == ["007", "A-2", "010"]
