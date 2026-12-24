import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import AuditEvent
from results import csv_entry, services
from results.selectors import released_results
from results.tests.factories import release_result
from specimens.disposition import record_instruction


def restrict(team):
    record_instruction(
        actor=team.supervisor,
        study_id=team.study.pk,
        source="sponsor",
        reference="RET-1",
        action="return",
    )


@pytest.mark.requirement("RET-025")
def test_instruction_stops_first_entry_even_after_preview(client, team):
    payload = csv_entry.HEADER + b"EX-123,MX1,AU,1.20,pass,\r\n"
    rows, token = services.preview_import(
        actor=team.analyst, study_id=team.study.pk, content=payload
    )
    assert rows
    restrict(team)
    with pytest.raises(ValidationError, match="awaiting entry"):
        services.confirm_import(actor=team.analyst, token=token)
    with pytest.raises(ValidationError, match="disposition"):
        services.submit_result(
            actor=team.analyst,
            specimen_id=team.specimen.pk,
            value="1.20",
            qc="pass",
            expected_revision=0,
        )
    assert not team.specimen.results.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    client.force_login(team.analyst)
    response = client.get(reverse("result-detail", args=[team.specimen.pk]))
    assert b"covered by a disposition" in response.content
    assert "entry" not in response.context["actions"]
    services.decide_request(
        actor=team.reviewer,
        request_id=team.specimen.test_requests.get().pk,
        expected_revision=0,
        action="close",
        expected_sequence=0,
        reason="RET-1",
    )


@pytest.mark.requirement("RET-026")
def test_disposition_keeps_release_and_corrections_but_stops_new_repeat(team):
    result = release_result(team.specimen, team.analyst, team.reviewer)
    restrict(team)
    with pytest.raises(ValidationError, match="disposition"):
        services.request_repeat(
            actor=team.analyst,
            request_id=team.specimen.test_requests.get().pk,
            expected_revision=result.revision,
            category="qc",
        )
    assert not AuditEvent.objects.filter(action="result.repeat_requested").exists()
    assert released_results(team.manager).get() == result
    corrected = release_result(
        team.specimen, team.analyst, team.reviewer, value="3.44", reason="Transcription"
    )
    assert released_results(team.manager).get() == corrected


@pytest.mark.requirement("RET-027")
def test_pending_repeat_needs_confirmation_of_earlier_measurement(team, client):
    result = release_result(team.specimen, team.analyst, team.reviewer)
    request = team.specimen.test_requests.get()
    repeat = services.request_repeat(
        actor=team.analyst, request_id=request.pk, expected_revision=result.revision, category="qc"
    )
    restrict(team)
    values = dict(
        actor=team.analyst,
        request_id=request.pk,
        expected_revision=result.revision,
        value="3.43",
        qc="pass",
        reason="Prior repeat",
        repeat_id=repeat.pk,
    )
    with pytest.raises(ValidationError, match="disposition"):
        services.submit_result(**values)
    assert request.results().get() == result
    client.force_login(team.analyst)
    form = client.get(reverse("result-request-entry", args=[request.pk])).context["form"]
    assert form.fields["measured_before_instruction"].required
    entry = services.submit_result(**values, measured_before_instruction=True)
    event = AuditEvent.objects.get(action="result.submitted", object_id=str(entry.pk))
    assert event.actor == team.analyst
    assert (
        event.after["measured_before_instruction"] == team.study.disposition_instructions.get().pk
    )
