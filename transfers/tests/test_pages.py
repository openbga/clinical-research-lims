from hashlib import sha256

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from core.models import AccessKind, AccessRecord
from results.tests.factories import release_result
from studies.models import Study, StudyMember
from studies.tests.factories import make_visit
from transfers import layout
from transfers.forms import SpecificationForm
from transfers.layout import DEFAULT_HEADERS, REQUIRED_FIELDS
from transfers.models import Event, Specification, State, Transfer
from transfers.selectors import preview
from transfers.services import prepare, record_step

from .conftest import configure, staff

pytestmark = pytest.mark.django_db


def url(action, obj=None):
    return reverse(f"transfer-{action}", args=[obj.pk] if obj else [])


def test_filters_only_show_assigned_studies_and_valid_queues(client, ready):
    manager = ready.manager
    client.force_login(manager)
    other = make_visit(manager, code="SECOND-02").participant.study
    outsider = make_visit(manager, code="UNASSIGNED-09").participant.study
    outsider.members.update(is_active=False)
    response = client.get(url("list"))
    assert response.status_code == 200 and ready.study.code.encode() in response.content
    assert (
        other.code.encode() in response.content and outsider.code.encode() not in response.content
    )
    for query, expected in [
        ({"queue": "ready"}, [ready.study]),
        ({"q": "second-02"}, [other]),
        ({"queue": "setup"}, [other]),
        ({"queue": "prepared"}, []),
        ({"queue": "bad"}, []),
    ]:
        response = client.get(url("list"), query)
        assert list(response.context["page_obj"]) == expected
    assert response.context["filter_form"].errors
    assert client.get(url("study", outsider)).status_code == 404
    assert client.get(url("list"), {"per_page": "2500"}).status_code == 400


def test_mapping_form_blocks_duplicate_headers_and_prompts_for_reason(client, team):
    t = team
    client.force_login(t.manager)
    study_url, spec_url = url("study", t.study), url("specification", t.study)
    assert b"New specification" in client.get(study_url).content
    response = client.get(spec_url)
    assert response.status_code == 200
    form = response.context["form"]
    assert isinstance(form, SpecificationForm)
    data = {field.name: field.value() for field in form if field.value() is not None}
    data["header_result"] = "TEST"
    data[form.codes["MX1"]] = "EXAMPLE1"
    invalid = client.post(spec_url, data)
    assert b"EXAMPLE1" in invalid.content and invalid.context["form"].errors["reason"]
    data["reason"] = "First transfer"
    assert b"different heading" in client.post(spec_url, data).content
    assert not Specification.objects.exists()
    data["header_result"] = "READING"
    assert client.post(spec_url, data).url == study_url
    assert Specification.objects.get().test_codes["MX1"] == "EXAMPLE1"
    data["header_result"] = "MEASURE"
    assert b"specification changed" in client.post(spec_url, data).content
    assert b"Revise specification" in client.get(study_url).content


def test_download_requires_an_authorized_team_member_and_is_recorded(client, ready):
    t = ready
    client.force_login(t.manager)
    response = client.get(url("study", t.study))
    assert response.status_code == 200 and b"Prepare transfer" in response.content
    assert b"-0.3400" in response.content
    assert reverse("study-detail", args=[t.study.pk]).encode() in response.content
    assert (
        AccessRecord.objects.filter(kind=AccessKind.RECORD, object_type="results.result").count()
        == 1
    )
    prepare_url = url("prepare", t.study)
    assert client.get(prepare_url).status_code == 405
    assert client.post(prepare_url, {}).url == url("study", t.study)
    assert not Transfer.objects.exists()
    post = client.post(prepare_url, {"token": response.context["plan"].token})
    batch = Transfer.objects.get()
    assert post.url == url("detail", batch)
    detail = client.get(post.url)
    assert b"File prepared" in detail.content and batch.checksum.encode() in detail.content
    assert b"Download CSV" in detail.content
    assert AccessRecord.objects.filter(
        kind=AccessKind.HISTORY, object_type="transfers.transfer", object_id=str(batch.pk)
    ).exists()
    file_url = url("download", batch)
    assert client.head(file_url).status_code == 200
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    file = client.get(file_url)
    assert file.status_code == 200 and file["Content-Type"] == "text/csv; charset=utf-8"
    assert sha256(file.content).hexdigest() == batch.checksum
    assert file["Content-Disposition"] == f'attachment; filename="{batch}.csv"'
    assert "no-store" in file["Cache-Control"] and "private" in file["Cache-Control"]
    note = AccessRecord.objects.get(kind=AccessKind.FILE)
    assert note.object_type == "transfers.transfer" and note.object_id == str(batch.pk)
    assert note.account_id == t.manager.pk
    assert not Event.objects.exists()
    for role in ("analyst", "reviewer", "client_services", "study_manager", "billing"):
        user = staff(role, f"other-{role}")
        StudyMember.objects.create(user=user, study=t.study)
        client.force_login(user)
        assert client.get(file_url).status_code == 403
        assert client.get(url("list")).status_code == 403
    client.force_login(
        User.objects.create_user(
            "site", "site@example.invalid", client=t.visit.participant.site.client
        )
    )
    assert client.get(file_url).status_code == 403
    client.force_login(staff("supervisor"))
    for location in [post.url, file_url, url("specification", t.study), url("study", t.study)]:
        assert client.get(location).status_code == 404
    assert client.post(url("handoff", batch), {"reference": "EXAMPLE"}).status_code == 404
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 1
    assert not Event.objects.exists()


def test_record_external_delivery_and_response_never_resends_superseded_file(client, prepared):
    t = prepared
    client.force_login(t.manager)
    handoff = url("handoff", t.batch)
    reply = url("response", t.batch)
    detail = url("detail", t.batch)
    archive = client.get(url("download", t.batch)).content
    assert client.get(reply).url == detail
    assert client.post(handoff, {}).context["form"].errors["reference"]
    assert client.post(handoff, {"reference": "EX-1"}).url == detail
    assert b"Record response" in client.get(detail).content
    assert client.get(handoff).url == detail
    assert (
        client.post(reply, {"reference": "EX-2", "decision": "rejected"})
        .context["form"]
        .errors["reason"]
    )
    assert client.post(reply, {"reference": "EX-3", "decision": "accepted"}).url == detail
    assert b"EX-3" in client.get(detail).content
    release_result(t.first, t.analyst, t.reviewer, value="6.00", reason="Change for example")
    assert client.get(url("download", t.batch)).content == archive
    assert b"Historical results" in client.get(detail).content
    response = client.get(url("study", t.study))
    assert b"Correction" in response.content
    assert f"{detail}#transfer-row-{t.batch.rows.get().pk}".encode() in response.content
    assert f"Release {t.released.pk} / 1".encode() in response.content
    replacement = prepare(**t.scope, token=response.context["plan"].token)
    latest = client.get(detail)
    assert b"Later transfers" in latest.content
    assert url("detail", replacement).encode() in latest.content
    assert client.get(url("download", t.batch)).content == archive
    assert list(t.batch.events.values_list("action", flat=True)) == [State.SENT, State.ACCEPTED]


def test_stale_preparation_cannot_be_downloaded_or_marked_sent(client, prepared):
    t = prepared
    client.force_login(t.manager)
    release_result(t.first, t.analyst, t.reviewer, value="6.00", reason="Change for example")
    detail = url("detail", t.batch)
    assert b"Do not send" in client.get(detail).content
    assert client.get(url("download", t.batch)).url == detail
    assert client.post(url("handoff", t.batch), {"reference": "EX-1"}).url == detail
    assert not Event.objects.exists()
    with pytest.raises(ValidationError):
        record_step(**t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="EX-2")
    assert client.post(url("void", t.batch), {"reason": "Withdraw superseded file"}).url == detail
    assert b"Withdraw superseded file" in client.get(detail).content
    assert client.get(url("download", t.batch)).status_code == 404
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    assert preview(t.manager, t.study)


def test_queue_queries_are_bounded_for_more_than_one_page(client, team):
    studies = Study.objects.bulk_create(
        [Study(title="Example", code=f"EX-{n}", sponsor="Example sponsor") for n in range(30)]
    )
    StudyMember.objects.bulk_create([StudyMember(study=s, user=team.manager) for s in studies])
    client.force_login(team.manager)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url("list"))
    assert len(response.context["page_obj"]) == 25
    assert len(queries) < 35


@pytest.mark.requirement("TRF-019")
def test_new_columns_require_a_new_version_without_changing_the_archive(client, team, monkeypatch):
    t = team
    client.force_login(t.manager)
    release_result(t.first, t.analyst, t.reviewer)
    field_order = tuple(REQUIRED_FIELDS)
    older_fields = {
        key: label
        for key, label in REQUIRED_FIELDS.items()
        if key not in {"collected_at", "prior_revision"}
    }
    with monkeypatch.context() as older:
        # Replacing the mapping preserves column order when the mock is removed.
        older.setattr(layout, "REQUIRED_FIELDS", older_fields)
        configure(t, headers={key: DEFAULT_HEADERS[key] for key in older_fields})
        batch = prepare(**t.scope, token=preview(t.manager, t.study).token)
        record_step(**t.scope, transfer_id=batch.pk, action=State.SENT, reference="EX-OLD")
        original = client.get(url("download", batch)).content
        assert layout.checksum(original) == batch.checksum
        wrapped = client.get(url("edc-download", batch)).content
        assert wrapped == f"EDC1,{batch},1,1,{batch.checksum}\r\n".encode() + original
    assert tuple(REQUIRED_FIELDS) == field_order
    assert b"COLLECTED_AT" not in original
    assert b"confirm the updated file columns" in client.get(url("study", t.study)).content
    spec_url = url("specification", t.study)
    form = client.get(spec_url).context["form"]
    data = {field.name: field.value() for field in form if field.value() is not None}
    assert data["header_collected_at"] == "COLLECTED_AT"
    data["reason"] = "Approved additional timing and trace columns."
    assert client.post(spec_url, data).status_code == 302
    assert Specification.objects.count() == 2
    assert client.get(url("download", batch)).content == original
    assert client.get(url("edc-download", batch)).content == wrapped
