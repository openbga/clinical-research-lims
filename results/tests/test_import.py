"""CSV entry shares the same study, quality and independent review controls as manual work."""

import time

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import AuditEvent
from results import csv_entry, services
from results.models import Result, ResultReview
from results.selectors import released_results
from results.tests.factories import release_result
from specimens.models import Discrepancy
from specimens.tests.factories import make_specimen
from studies.models import StudyActivity, StudyMember
from studies.tests.factories import make_visit

FIRST = b"EX-123,MX1,AU,-0.012300,pass,\r\n"
SECOND = b'EX-456,MX2,AU,3.840,hold,"QC record incomplete, await source"\r\n'


@pytest.fixture
def second(team):
    return make_specimen(team.visit, barcode="EX-456", requirement=team.visit.requirements().last())


def preview(team, data=FIRST):
    return services.preview_import(
        actor=team.analyst, study_id=team.study.pk, content=csv_entry.HEADER + data
    )


def upload(client, team, rows=FIRST, name="test.csv"):
    return client.post(
        reverse("result-import"),
        {"study": team.study.pk, "file": SimpleUploadedFile(name, csv_entry.HEADER + rows)},
    )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"unexpected\n", "column names"),
        (csv_entry.HEADER, "at least one"),
        (csv_entry.HEADER + b"EX-123,MX1,AU,1,pass\n", "Line 2 needs six"),
        (csv_entry.HEADER + b'EX-123,MX1,AU,1,pass,"oops\n', "formatting at line 2"),
        (csv_entry.HEADER + b'EX-123,MX1,AU,1,pass,"two\nlines"\n', "line break"),
        (csv_entry.HEADER + FIRST * 101, "100 result rows"),
        (b"x" * (csv_entry.MAX_BYTES + 1), "128 KiB"),
        (csv_entry.HEADER + b"\xff", "UTF-8"),
        (csv_entry.HEADER + b"EX-123,MX1,AU,1,pass,\x00", "null character"),
    ],
)
def test_file_structure_and_limits(content, message):
    with pytest.raises(ValidationError, match=message):
        csv_entry.read_rows(content)


@pytest.mark.requirement("RES-022")
def test_row_errors_are_numbered_and_do_not_disclose_other_studies(team, second):
    foreign = make_specimen(make_visit(code="OTHER"), barcode="FOREIGN-01")
    with pytest.raises(ValidationError) as error:
        preview(
            team,
            b"EX-123,MX1,AU,NaN,pass,\n"
            b"EX-456,MX2,bad-unit,2.0,pass,\n"
            b"FOREIGN-01,MX1,AU,1,pass,\n"
            b"EX-123,MX1,AU,3,pass,\n",
        )
    messages = error.value.messages
    assert len(messages) == 4
    assert "Line 2" in messages[0] and "number" in messages[0]
    assert "Line 3" in messages[1] and "protocol" in messages[1]
    assert "Line 4" in messages[2] and "no specimen" in messages[2]
    assert "Line 5" in messages[3] and "repeats" in messages[3]
    assert foreign.barcode not in str(error.value)
    with pytest.raises(ValidationError, match="protocol"):
        preview(team, FIRST.replace(b"MX1", b"mx1"))
    with pytest.raises(ValidationError, match="quality control"):
        preview(team, FIRST.replace(b"pass", b""))
    with pytest.raises(ValidationError, match="reason"):
        preview(team, FIRST.replace(b"pass", b"hold"))
    assert not Result.objects.exists()


@pytest.mark.requirement("RES-025", "RES-026")
def test_confirm_checks_again_and_records_one_event_per_row_without_values(team, second):
    rows, token = services.preview_import(
        actor=team.analyst,
        study_id=team.study.pk,
        content=b"\xef\xbb\xbf" + csv_entry.HEADER + FIRST + SECOND,
    )
    assert len(rows) == 2
    assert not Result.objects.exists()
    assert services.confirm_import(actor=team.analyst, token=token) == 2
    assert_imported_batch(team, second)
    with pytest.raises(ValidationError, match="no specimen"):
        services.confirm_import(actor=team.analyst, token=token)
    assert Result.objects.count() == 2


def assert_imported_batch(team, second):
    passed, held = Result.objects.order_by("pk")
    assert (passed.specimen, passed.value, passed.unit) == (team.specimen, "-0.012300", "AU")
    assert (held.specimen, held.value, held.unit) == (second, "3.840", "AU")
    assert (passed.qc, held.qc) == ("pass", "hold")
    assert held.reason == "QC record incomplete, await source"
    assert all(entry.entered_by == team.analyst and entry.revision == 1 for entry in [passed, held])
    assert not ResultReview.objects.exists() and not released_results(team.manager).exists()
    assert StudyActivity.objects.get(study=team.study).revision == 1
    # Audit IDs are random UUIDs. Match each event to the result it actually describes.
    events = AuditEvent.objects.filter(action="result.submitted")
    assert len(events) == 2
    assert all(
        event.actor_id == team.analyst.pk and not event.before and not event.reason
        for event in events
    )
    by_result = {event.object_id: event.after for event in events}
    first, last = by_result[str(passed.pk)], by_result[str(held.pk)]
    assert first["csv_batch"]
    assert first == {"revision": 1, "qc": "pass", "line": 2, "csv_batch": last["csv_batch"]}
    assert last == {"revision": 1, "qc": "hold", "line": 3, "csv_batch": first["csv_batch"]}


@pytest.mark.requirement("RES-024")
def test_reuses_first_entry_rules_for_changed_eligibility_and_superseded_previews(team, second):
    _, token = preview(team, FIRST + SECOND)
    second.revision += 1
    second.save(update_fields=["revision"])
    with pytest.raises(ValidationError, match="changed"):
        services.confirm_import(actor=team.analyst, token=token)
    _, token = preview(team, FIRST + SECOND)
    Discrepancy.objects.create(
        specimen=second, opened_by=team.supervisor, kind="missing", question="Check receipt."
    )
    with pytest.raises(ValidationError, match="Line 3"):
        services.confirm_import(actor=team.analyst, token=token)
    assert not Result.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    _, token = preview(team)
    release_result(team.specimen, team.analyst, team.reviewer)
    with pytest.raises(ValidationError, match="no specimen"):
        services.confirm_import(actor=team.analyst, token=token)
    assert Result.objects.count() == 1
    with pytest.raises(ValidationError, match="no specimen"):
        preview(team)


@pytest.mark.requirement("RES-027")
def test_failed_second_audit_rolls_back_the_batch_and_allows_retry(team, second, monkeypatch):
    _, token = preview(team, FIRST + SECOND)
    original = services.record_event

    def fail_after_first(**kwargs):
        if kwargs["after"]["line"] == 3:
            raise RuntimeError("audit unavailable")
        return original(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_after_first)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            services.confirm_import(actor=team.analyst, token=token)
    assert not Result.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    assert not StudyActivity.objects.filter(study=team.study).exists()

    assert services.confirm_import(actor=team.analyst, token=token) == 2
    with pytest.raises(ValidationError, match="no specimen"):
        services.confirm_import(actor=team.analyst, token=token)
    assert_imported_batch(team, second)


@pytest.mark.requirement("RES-019")
def test_confirmation_belongs_to_one_actor_and_requires_current_assignment(team):
    _, token = preview(team)
    with pytest.raises(PermissionDenied):
        services.confirm_import(actor=team.supervisor, token=token)
    with pytest.raises(PermissionDenied):
        services.preview_import(
            actor=team.reviewer, study_id=team.study.pk, content=csv_entry.HEADER + FIRST
        )
    StudyMember.objects.filter(user=team.analyst).update(is_active=False)
    with pytest.raises(PermissionDenied):
        services.confirm_import(actor=team.analyst, token=token)
    with pytest.raises(PermissionDenied):
        preview(team)
    assert not Result.objects.exists()


@pytest.mark.requirement("RES-020")
def test_confirmation_rejects_changed_expired_and_oversized_tokens(team, monkeypatch):
    _, token = preview(team)
    for invalid in (token + "X", "X" * (csv_entry.MAX_TOKEN + 1)):
        with pytest.raises(ValidationError, match="invalid or expired"):
            services.confirm_import(actor=team.analyst, token=invalid)
    future = time.time() + 901
    monkeypatch.setattr(time, "time", lambda: future)
    with pytest.raises(ValidationError, match="expired"):
        services.confirm_import(actor=team.analyst, token=token)
    assert not Result.objects.exists()


def test_import_views_follow_role_and_file_limits(team, client):
    url = reverse("result-import")
    template = reverse("result-template")
    client.force_login(team.reviewer)
    assert url.encode() not in client.get(reverse("result-list")).content
    for endpoint in (url, template):
        assert client.get(endpoint).status_code == 403
    assert upload(client, team).status_code == 403
    client.force_login(team.analyst)
    assert url.encode() in client.get(reverse("result-list")).content
    response = client.get(template)
    assert response.content == b"barcode,test_code,unit,value,qc,reason\r\n"
    assert "attachment" in response["Content-Disposition"]
    page = client.get(url)
    assert template.encode() in page.content
    assert b"data-vr-keep" not in page.content
    for data, name, message in [
        (FIRST, "example.xls", ".csv extension"),
        (b"x" * csv_entry.MAX_BYTES, "example.csv", "128 KiB"),
        (FIRST + FIRST, "example.csv", "Line 3 repeats"),
    ]:
        page = upload(client, team, data, name=name)
        assert message in str(page.context["form"].errors["file"])
        assert b'name="preview"' not in page.content
    assert not Result.objects.exists()


def test_confirmation_is_no_store_and_uses_only_the_validated_preview(team, client):
    client.force_login(team.analyst)
    url = reverse("result-import")
    page = upload(client, team, b"EX-123,MX1,AU,-00.000,hold,<example>\n", "example.csv")
    assert b"0.000 AU" in page.content and b"-00.000" not in page.content
    assert b"&lt;example&gt;" in page.content and b"<example>" not in page.content
    assert b"example.csv" not in page.content and b"data-vr-keep" not in page.content
    assert "no-store" in page["Cache-Control"]
    token = page.context["form"]["preview"].value()
    assert token and token not in str(dict(client.session))
    assert not Result.objects.exists()
    assert client.post(url, {"preview": token + "X"}).url == url
    assert not Result.objects.exists()
    response = client.post(url, {"preview": token, "qc": "pass", "value": "99"})
    assert response.url == reverse("result-list")
    result = Result.objects.get()
    assert (result.qc, result.value, result.reason) == ("hold", "0.000", "<example>")


def test_full_batch_uses_bounded_reads_and_preserves_decimal_precision(
    team, django_assert_max_num_queries
):
    rows = []
    for _ in range(csv_entry.MAX_ROWS):
        specimen = make_specimen(make_visit(study=team.study, site=team.visit.participant.site))
        rows.append(f"{specimen.barcode},MX1,AU,-123456789012.300000000001,pass,\n")
    # One additional schedule read for all alert limits in the batch.
    with django_assert_max_num_queries(7):
        _, token = preview(team, "".join(rows).encode())
    # Two inserts per row (observation and audit). Access and locks are shared across all rows.
    with django_assert_max_num_queries(2 * csv_entry.MAX_ROWS + 22):
        assert services.confirm_import(actor=team.analyst, token=token) == csv_entry.MAX_ROWS
    assert {result.value for result in Result.objects.all()} == {"-123456789012.300000000001"}


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (b"EX-123,MX1,AU,-123456789012.1234567890123,pass,", "12 after the decimal"),
        (b"EX-123,MX1,AU,1,hold," + b"q" * 501, "500 characters"),
        (b"EX-123,MX1" + b"1" * 38 + b",AU,1,pass,", "protocol test code"),
    ],
)
def test_preview_never_truncates_a_csv_field_to_fit(team, row, message):
    with pytest.raises(ValidationError, match=message):
        preview(team, row)
    assert not Result.objects.exists()
