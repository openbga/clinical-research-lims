"""Only the appropriate study roles can see, approve and carry out a disposition."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AccessRecord
from specimens.models import DispositionExecution, DispositionInstruction
from studies.tests.factories import make_visit

from .factories import make_specimen

pytestmark = pytest.mark.django_db


def test_scope_form_never_defaults_to_the_whole_study(client, visit, account, receiver, site_user):
    study = visit.participant.study
    lead = account("lead", "study_manager")
    analyst = account("reader", "analyst")
    other = account("other", "supervisor")
    for person in (lead, analyst):
        study.members.create(user=person)
    first = make_specimen(visit)
    other_visit = make_visit(study=study)
    make_specimen(other_visit)
    instruction = reverse("instruction-record", args=[study.pk])
    overview = reverse("disposition", args=[study.pk])
    for user, code in ((analyst, 403), (site_user, 403), (other, 404)):
        client.force_login(user)
        assert client.get(overview).status_code == code
        assert client.post(instruction, {}).status_code == code
    client.force_login(receiver)
    assert client.get(overview).status_code == 200
    assert client.get(instruction).status_code == 403
    client.force_login(lead)
    fields = {
        "source": "sponsor",
        "reference": "INS-004",
        "action": "ship",
        "destination": "LAB-09",
    }
    for invalid in (
        {},
        {"scope": "site"},
        {"scope": "participant", "code": "UNKNOWN"},
        {"scope": "study", "code": "P3"},
    ):
        response = client.post(instruction, fields | invalid)
        assert response.context["form"].errors
        assert b"INS-004" in response.content
    assert not DispositionInstruction.objects.exists()
    response = client.post(
        instruction,
        fields | {"scope": "site", "code": study.study_sites.get(site=visit.participant.site).code},
    )
    record = DispositionInstruction.objects.get()
    assert record.items.get().specimen == first
    assert response.url == reverse("disposition-detail", args=[study.pk, record.pk])
    assert b"LAB-09" in client.get(response.url).content
    assert AccessRecord.objects.filter(
        object_type="specimens.dispositioninstruction", object_id=str(record.pk)
    ).exists()
    assert client.get(reverse("specimen-aliquot", args=[first.pk])).status_code == 403
    client.force_login(receiver)
    assert (
        reverse("specimen-aliquot", args=[first.pk]).encode()
        not in client.get(reverse("specimen-detail", args=[first.pk])).content
    )
    assert client.get(reverse("specimen-aliquot", args=[first.pk])).status_code == 302
    client.force_login(other)
    assert client.get(response.url).status_code == 404


def test_approval_and_execution_recheck_study_actor_and_container(client, visit, account, receiver):
    study = visit.participant.study
    item = make_specimen(visit)
    authors = [account(name, "supervisor") for name in ("lead", "second")]
    for person in authors:
        study.members.create(user=person)
    client.force_login(authors[0])
    created = client.post(
        reverse("instruction-record", args=[study.pk]),
        {
            "source": "sponsor",
            "reference": "D1",
            "scope": "participant",
            "code": visit.participant.code,
            "action": "destroy",
            "specimen_types": [item.specimen_type],
        },
    )
    instruction = DispositionInstruction.objects.get()
    approve = reverse("instruction-approve", args=[study.pk, instruction.pk])
    execute = reverse("disposition-execute", args=[study.pk, instruction.items.get().pk])
    assert client.get(approve).status_code == 405
    assert approve.encode() not in client.get(created.url).content
    client.post(approve)
    assert client.get(execute).status_code == 404
    client.force_login(receiver)
    assert client.post(approve).status_code == 403
    client.force_login(authors[1])
    assert client.post(approve).url == created.url
    client.force_login(receiver)
    assert client.get(execute).status_code == 200
    values = {
        "occurred_at": timezone.now().isoformat(),
        "method": "M1",
        "expected_revision": item.revision,
    }
    assert client.post(execute, values).context["form"].has_error("confirm")
    values["confirm"] = "on"
    assert (
        client.post(execute, values | {"expected_revision": 0}).context["form"].non_field_errors()
    )
    assert not DispositionExecution.objects.exists()
    assert client.post(execute, values).url == created.url
    stale = client.post(execute, values)
    assert stale.context["form"].non_field_errors() and b"M1" in stale.content
    assert client.get(execute).status_code == 404
    assert client.get(reverse("disposition-execute", args=[study.pk, 0])).status_code == 404
    assert DispositionExecution.objects.get().recorded_by == receiver


@pytest.mark.parametrize(
    ("language", "title"),
    [
        ("en", "Retention and disposition"),
        ("es", "Conservación y destino final"),
        ("de", "Aufbewahrung und Verbleib"),
        ("fr", "Conservation et devenir"),
    ],
)
def test_retention_history_on_study(client, visit, account, settings, language, title):
    study = visit.participant.study
    lead = account("lead", "study_manager")
    study.members.create(user=lead)
    client.force_login(lead)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    url = reverse("retention-record", args=[study.pk])
    terms = {"kind": "date", "until": "2030-02-01", "agreement": "RET-01"}
    assert client.post(url, terms).url == reverse("disposition", args=[study.pk])
    view = client.get(reverse("study-detail", args=[study.pk])).content.decode()
    assert "2030-02-01" in view and title in view
    changed = {
        "expected_previous": study.retention_rules.get().pk,
        "kind": "years",
        "years": 3,
        "agreement": "RET-02",
    }
    assert client.post(url, changed).context["form"].has_error("reason")
    updated = client.post(url, changed | {"reason": "REV-03"}, follow=True)
    assert all(text in updated.content.decode() for text in ("RET-01", "RET-02", "REV-03", title))


def test_instruction_pages_bound_queries_and_show_full_count(
    client, visit, account, receiver, django_assert_max_num_queries
):
    from specimens.disposition import record_instruction

    study = visit.participant.study
    lead = account("lead", "study_manager")
    study.members.create(user=lead)
    for number in range(26):
        make_specimen(
            make_visit(study=study, site=visit.participant.site), barcode=f"ROW-{number:02}"
        )
    instruction = record_instruction(
        actor=lead, study_id=study.pk, source="expiry", reference="END-01", action="return"
    )
    client.force_login(receiver)
    url = reverse("disposition-detail", args=[study.pk, instruction.pk])
    with django_assert_max_num_queries(32):
        response = client.get(url)
    assert b"ROW-00" in response.content and b"ROW-25" not in response.content
    assert response.context["instruction"].total == 26
    assert b"ROW-25" in client.get(url, {"page": "2"}).content
