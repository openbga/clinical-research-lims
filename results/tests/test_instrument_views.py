"""The instrument workspace must preserve scope and avoid retaining raw upload data."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from accounts.models import User
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord, AuditEvent
from results import instruments
from results.models import InstrumentAttempt, Result
from results.tests.factories import instrument_file, worker
from specimens.tests.factories import make_specimen
from studies.models import StudyActivity, StudyCloseout, StudyMember
from studies.tests.factories import make_visit

FILENAME = "SYN-SOURCE-FILE.csv"
FIRST = "EX-123,MX1,AU,-00.0300,hold,<Synthetic source>"
BAD = "EX-UNKNOWN,MX1,AU,84.900,pass,Synthetic note"


def upload(client, team, content):
    return client.post(
        reverse("instrument-check"),
        {"study": team.study.pk, "file": SimpleUploadedFile(FILENAME, content)},
    )


def route(action, receipt):
    return reverse(f"instrument-{action}", args=[receipt.pk])


def test_check_reject_correct_confirm_and_trace_each_sensitive_read(team, client, caplog):
    client.force_login(team.analyst)
    listing = reverse("instrument-list")
    check = reverse("instrument-check")
    template = reverse("instrument-template")
    assert listing.encode() in client.get(reverse("result-list")).content
    page = client.get(listing)
    assert check.encode() in page.content and b"No instrument receipts yet" in page.content
    page = client.get(check)
    assert template.encode() in page.content and b"rejection receipt" in page.content
    assert b"data-vr-keep" not in page.content and b"multipart/form-data" in page.content
    assert b"data-vr-kept" not in page.content
    assert client.get(template).content == instruments.HEADER

    invalid = instrument_file(FIRST, BAD)
    response = upload(client, team, invalid)
    rejected = InstrumentAttempt.objects.get()
    assert response.url == route("receipt", rejected)
    assert not response.wsgi_request.FILES
    assert upload(client, team, invalid).url == response.url
    receipt = client.get(response.url)
    assert b"Showing the original" in receipt.content and b"Withheld" in receipt.content
    assert b"unavailable" in receipt.content and rejected.checksum.encode() in receipt.content
    assert b"no-store" in receipt["Cache-Control"].encode()
    assert not Result.objects.exists()
    archive = client.get(route("download", rejected))
    assert archive.content == instruments.receipt_bytes(rejected, rejected.lines.all())
    assert "attachment" in archive["Content-Disposition"]
    assert "nosniff" == archive["X-Content-Type-Options"] and "no-store" in archive["Cache-Control"]
    logs = AccessRecord.objects.filter(
        object_type="results.instrumentattempt", object_id=str(rejected.pk)
    )
    assert set(logs.values_list("kind", flat=True)) == {
        AccessKind.RECORD,
        AccessKind.HISTORY,
        AccessKind.FILE,
    }
    assert logs.get(kind=AccessKind.FILE).request_ref == archive["X-Request-ID"]
    client.head(route("download", rejected))
    assert logs.count() == 3
    for marker in (
        "EX-UNKNOWN",
        "84.900",
        "Synthetic note",
        FILENAME,
        "Synthetic source",
        "EX-123",
    ):
        assert marker.encode() not in archive.content + receipt.content
        assert marker not in caplog.text and marker not in str(dict(client.session))
        assert marker not in str(list(AuditEvent.objects.values()))
        assert marker not in str(list(rejected.lines.values()))
    conflict = upload(client, team, instrument_file(FIRST))
    assert "different file" in str(conflict.context["form"].errors["file"])

    corrected = instrument_file(FIRST, attempt=2)
    preview = upload(client, team, corrected)
    assert b"-0.0300 AU" in preview.content and b"-00.0300" not in preview.content
    assert (
        b"&lt;Synthetic source&gt;" in preview.content and FILENAME.encode() not in preview.content
    )
    assert b"data-vr-keep" not in preview.content and "no-store" in preview["Cache-Control"]
    assert b"data-vr-kept" not in preview.content
    token = preview.context["form"]["preview"].value()
    assert token not in str(dict(client.session)) and not preview.wsgi_request.FILES
    assert AccessRecord.objects.get(request_ref=preview["X-Request-ID"]).object_id == str(
        team.specimen.pk
    )
    assert not Result.objects.exists()
    assert client.post(check, {"preview": token + "x"}).url == check
    assert (
        client.post(check, {"preview": token, "file": SimpleUploadedFile(FILENAME, invalid)}).url
        == check
    )
    assert not Result.objects.exists()
    confirmed = client.post(check, {"preview": token, "value": "101", "qc": "pass"})
    attempt = InstrumentAttempt.objects.get(status="accepted")
    assert confirmed.url == route("receipt", attempt)
    assert client.post(check, {"preview": token}).url == confirmed.url
    assert upload(client, team, corrected).url == confirmed.url
    assert (
        AuditEvent.objects.get(action="result.submitted").request_ref == confirmed["X-Request-ID"]
    )
    page = client.get(confirmed.url)
    assert route("receipt", rejected).encode() in page.content
    assert confirmed.url.encode() in client.get(route("receipt", rejected)).content
    assert route("download", attempt).encode() in page.content and b"On hold" in page.content
    assert reverse("result-detail", args=[team.specimen.pk]).encode() in page.content
    assert b"0.0300" not in page.content and b"Synthetic source" not in page.content
    assert Result.objects.get().value == "-0.0300"
    assert AccessRecord.objects.filter(
        request_ref=page["X-Request-ID"], object_type="results.result", kind=AccessKind.RECORD
    ).exists()
    assert StudyActivity.objects.get().revision == 2


def test_bad_uploads_and_denials_clear_original_filenames(team, client, caplog):
    client.force_login(team.analyst)
    content = instrument_file(FIRST)
    for files in (
        {"file": SimpleUploadedFile("SYN-SOURCE-FILE.txt", content)},
        {"file": SimpleUploadedFile(FILENAME, content + b"SECRET-MARKER")},
        {
            "file": [
                SimpleUploadedFile(FILENAME, content),
                SimpleUploadedFile("second.csv", content),
            ]
        },
        {
            "file": SimpleUploadedFile(FILENAME, content),
            "extra": SimpleUploadedFile("extra.csv", content),
        },
    ):
        page = client.post(reverse("instrument-check"), {"study": team.study.pk, **files})
        assert "file" in page.context["form"].errors and not page.wsgi_request.FILES
        assert b"SECRET-MARKER" not in page.content and b"SYN-SOURCE-FILE" not in page.content
        assert b'name="preview"' not in page.content
    client.force_login(team.reviewer)
    denied = upload(client, team, content)
    assert denied.status_code == 403 and not denied.wsgi_request.FILES
    assert "SYN-SOURCE-FILE" not in caplog.text and "SECRET-MARKER" not in caplog.text
    assert not InstrumentAttempt.objects.exists()


@pytest.mark.requirement("EXC-020")
def test_only_entry_staff_in_scope_can_see_or_download_a_receipt(team, client):
    bad = instrument_file(BAD)
    attempt, _ = instruments.check_file(actor=team.analyst, study_id=team.study.pk, content=bad)
    listing = reverse("instrument-list")
    check = reverse("instrument-check")
    template = reverse("instrument-template")
    detail = route("receipt", attempt)
    download = route("download", attempt)
    portal = User.objects.create_user(
        "site", "site@example.invalid", client=team.visit.participant.site.client
    )
    PortalAccess.objects.create(user=portal, client=portal.client, whole_organization=True)
    for actor in (portal, team.manager, team.reviewer):
        client.force_login(actor)
        for endpoint in (listing, check, template, detail, download):
            assert client.get(endpoint).status_code == 403
        assert upload(client, team, bad).status_code == 403
    assert listing.encode() not in client.get(reverse("result-list")).content
    client.force_login(worker("analyst", "elsewhere"))
    assert not list(client.get(listing).context["page_obj"])
    assert client.get(detail).status_code == client.get(download).status_code == 404
    assert "study" in upload(client, team, bad).context["form"].errors
    assert not AccessRecord.objects.exists()
    for actor in (team.supervisor, worker("admin")):
        client.force_login(actor)
        assert client.get(detail).status_code == 200
        assert client.get(download).content == instruments.receipt_bytes(
            attempt, attempt.lines.all()
        )
    StudyCloseout.objects.create(
        study=team.study,
        actor=team.supervisor,
        revision=1,
        checklist={},
        locked=True,
        reason="Complete",
    )
    client.force_login(team.analyst)
    assert listing.encode() in client.get(reverse("result-list")).content
    assert check.encode() not in client.get(listing).content
    unavailable = client.get(check, follow=True)
    assert unavailable.redirect_chain == [(listing, 302)]
    assert b"access to an open study" in unavailable.content
    assert b"multipart/form-data" not in unavailable.content
    assert "study" in upload(client, team, bad).context["form"].errors
    page = client.get(detail)
    assert b"Study locked" in page.content and download.encode() in page.content
    assert check.encode() not in page.content and client.get(download).status_code == 200
    StudyMember.objects.filter(user=team.analyst).update(is_active=False)
    assert client.get(detail).status_code == client.get(download).status_code == 404
    assert not list(client.get(listing).context["page_obj"])
    assert StudyActivity.objects.get().revision == 1


def test_instrument_history_filters_and_large_receipts_have_bounded_reads(
    team, client, django_assert_max_num_queries
):
    for run in range(1, 28):
        instruments.check_file(
            actor=team.supervisor, study_id=team.study.pk, content=instrument_file(BAD, run=run)
        )
    rows = []
    for _ in range(30):
        specimen = make_specimen(make_visit(study=team.study, site=team.visit.participant.site))
        rows.append(f"{specimen.barcode},MX1,AU,3.020,pass,")
    preview = instruments.check_file(
        actor=team.analyst, study_id=team.study.pk, content=instrument_file(*rows, run=367)
    )
    accepted, _ = instruments.confirm_file(actor=team.analyst, token=preview.token)
    client.force_login(team.analyst)
    listing = reverse("instrument-list")
    with django_assert_max_num_queries(45):
        page = client.get(listing)
    assert len(page.context["page_obj"]) == 25 and page.context["page_obj"].paginator.count == 28
    assert page.context["page_obj"][0] == accepted
    for query in (
        {"q": "367"},
        {"status": "accepted"},
        {"q": "trial", "status": "accepted", "study": team.study.pk},
    ):
        assert list(client.get(listing, query).context["page_obj"]) == [accepted]
    assert not list(client.get(listing, {"status": "withheld"}).context["page_obj"])
    with django_assert_max_num_queries(45):
        receipt = client.get(route("receipt", accepted), {"list": "q=367&other=1"})
    assert len(receipt.context["lines"]) == 30 and receipt.context["list_url"] == listing + "?q=367"
    assert receipt.content.count(b"3.020") == 0
