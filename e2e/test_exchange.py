"""Follow an invented instrument run into an accepted sponsor archive."""

import csv
import secrets
from codecs import BOM_UTF8
from datetime import UTC
from hashlib import sha256
from io import StringIO

import pytest
from django.urls import reverse
from django.utils import timezone
from exchange_receiver import SyntheticEdcReceiver
from helpers import field, make_user, pick, sign_in, sign_out
from playwright.sync_api import expect

from clients.services import create_client, create_site
from results.models import Result, ResultReview
from results.tests.factories import make_grouped_visit, release_result, worker
from specimens.services import dispatch, receive
from specimens.tests.factories import arrival, make_specimen, manifest
from studies import protocols
from studies.models import StudyActivity
from studies.scheduling import register_participant
from studies.services import add_member, add_site, create_study
from transfers.layout import DEFAULT_HEADERS
from transfers.models import State, Transfer
from transfers.services import save_specification

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]

STUDY = "EXCHANGE-01"
NUMBER_BARCODE = "EXCH-NUM"
CODE_BARCODE = "EXCH-CODE"
VISIT = {
    "STUDY": STUDY,
    "PROTOCOL": "1.0",
    "SITE": "S01",
    "PARTICIPANT": "EX-001",
    "VISIT": "Baseline",
    "TIMEPOINT": "Morning",
    "COLLECTED_AT": "",
}
TESTS = (
    (NUMBER_BARCODE, "MX1", "EX01", "6.250", "AU", "Matrix A"),
    (CODE_BARCODE, "MX2", "EX02", "007", "", "Matrix B"),
)
INSTRUMENT_HEADER = b"profile,study,source,run,attempt,barcode,test_code,unit,value,qc,reason\r\n"
RECEIPT_HEADER = ["source", "run", "attempt", "sha256", "line", "status", "reason_code"]


@pytest.fixture
def exchange_study():
    password = secrets.token_urlsafe(18)
    team = {
        role: make_user(f"exchange_{role}", password, role)
        for role in ("supervisor", "analyst", "reviewer", "data_manager")
    }
    lead = team["supervisor"]
    client = create_client(actor=lead, name="Example research centre")
    site = create_site(actor=lead, client_id=client.pk, code="SITE", name="Example receiving site")
    study = create_study(
        actor=lead,
        code=STUDY,
        title="Example exchange study",
        sponsor="Example sponsor",
        label="1.0",
    )
    add_site(actor=lead, study_id=study.pk, site_id=site.pk, code="S01")
    for role in ("analyst", "reviewer", "data_manager"):
        add_member(actor=lead, study_id=study.pk, user_id=team[role].pk)

    draft = study.protocols.get()
    protocol = {"actor": lead, "study_id": study.pk, "protocol_id": draft.pk}
    plan = protocols.save_plan(
        **protocol, expected_revision=1, name="Baseline", day=1, timepoint="Morning"
    )
    numeric = protocols.save_requirement(
        **protocol,
        expected_revision=2,
        plan_id=plan.pk,
        specimen_type="Matrix A",
        storage_condition="ambient",
        test_code="MX1",
        unit="AU",
    )
    coded = protocols.save_requirement(
        **protocol,
        expected_revision=3,
        plan_id=plan.pk,
        specimen_type="Matrix B",
        storage_condition="ambient",
        test_code="MX2",
        result_format="coded",
        allowed_codes=["007", "008"],
    )
    protocols.publish_protocol(**protocol, expected_revision=4, reason="Checked study schedule")
    participant = register_participant(
        **protocol, site_id=site.pk, code="EX-001", reference_on=timezone.localdate()
    )
    visit = participant.visits.get()
    dispatch(
        actor=lead,
        **(manifest(visit) | {"barcodes": {numeric.pk: NUMBER_BARCODE, coded.pk: CODE_BARCODE}}),
    )
    for specimen in visit.specimens.all():
        receive(actor=lead, **arrival(specimen))
    save_specification(
        actor=team["data_manager"],
        study_id=study.pk,
        expected_version=0,
        headers=DEFAULT_HEADERS | {"test": "EDC_TEST", "result": "EDC_VALUE"},
        test_codes={"MX1": "EX01", "MX2": "EX02"},
        reason="Agreed synthetic mapping",
    )
    return study, team, password


def link(scope, label):
    return scope.get_by_role("link", name=label, exact=True).first


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True).first


def widths_fit(page, view):
    for width in (360, 430) if view.phone else (1280, 1440):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        assert page.locator(".vr-table-wrap:visible").evaluate_all(
            "tables => tables.every(el => el.scrollWidth <= el.clientWidth + 1)"
        ), width
    page.set_viewport_size(view.viewport)


def navigate(page, section):
    menu = button(page, "Menu")
    if menu.is_visible():
        menu.click()
    link(page.locator("#vr-nav"), section).click()


def upload(form, label, content):
    control = field(form, label)
    control.set_input_files({"name": "example.csv", "mimeType": "text/csv", "buffer": content})
    return control


def download(page, label):
    with page.expect_download() as pending:
        link(page, label).click()
    downloaded = pending.value
    return downloaded.suggested_filename, downloaded.path().read_bytes()


def open_dialog(page, label):
    link(page, label).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    return dialog


def revision(study):
    return StudyActivity.objects.values_list("revision", flat=True).get(study=study)


def read_csv(content):
    return list(csv.reader(StringIO(content.decode("utf-8"), newline=""), strict=True))


def instrument_input(header, *, attempt, code):
    rows = (
        f"INS1,{STUDY},SIM01,81,{attempt},{NUMBER_BARCODE},MX1,AU,6.250,pass,\r\n"
        f"INS1,{STUDY},SIM01,81,{attempt},{CODE_BARCODE},MX2,,{code},pass,\r\n"
    )
    return BOM_UTF8 + header + rows.encode()


def instrument_receipt(content, downloaded, *, attempt, lines):
    digest = sha256(content).hexdigest()
    assert read_csv(downloaded) == [
        RECEIPT_HEADER,
        *[
            ["SIM01", "81", str(attempt), digest, str(number), status, reason]
            for number, (status, reason) in enumerate(lines, 2)
        ],
    ]


def instrument_run(page, view, study):
    navigate(page, "Results")
    link(page, "Instrument files").click()
    widths_fit(page, view)
    link(page, "Check instrument file").click()
    _, header = download(page, "Download CSV template")
    assert header == INSTRUMENT_HEADER

    def check(content):
        page.goto(reverse("instrument-check"))
        pick(field(page, "Study"), label=STUDY)
        control = upload(page, "CSV file", content)
        button(page, "Check file").click()
        return control

    bad = instrument_input(header, attempt=1, code="7")
    check(bad)
    expect(page.get_by_role("heading", name="Instrument receipt", level=1)).to_be_visible()
    rejected_url = page.url
    _, rejected = download(page, "Download receipt")
    instrument_receipt(bad, rejected, attempt=1, lines=[("withheld", ""), ("rejected", "value")])
    main = page.get_by_role("main")
    expect(main).not_to_contain_text("6.250")
    expect(main).not_to_contain_text("example.csv")
    expect(button(page, "Confirm import")).to_have_count(0)
    assert not Result.objects.exists()
    widths_fit(page, view)

    rejected_at = revision(study)
    changed = check(bad.replace(b"\r\n", b"\n"))
    expect(
        page.get_by_text(
            "This attempt already has a different file. Check the original receipt.", exact=True
        )
    ).to_be_visible()
    expect(changed).to_have_value("")
    assert revision(study) == rejected_at
    assert not Result.objects.exists()

    good = instrument_input(header, attempt=2, code="007")
    check(good)
    expect(main.get_by_text("6.250 AU", exact=True)).to_be_visible()
    expect(main.get_by_text("007", exact=True)).to_be_visible()
    assert not Result.objects.exists()
    assert revision(study) == rejected_at
    widths_fit(page, view)
    button(page, "Confirm import").press("Enter")
    expect(page.get_by_role("heading", name="Instrument receipt", level=1)).to_be_visible()
    accepted_url = page.url
    _, accepted = download(page, "Download receipt")
    instrument_receipt(good, accepted, attempt=2, lines=[("accepted", ""), ("accepted", "")])
    assert Result.objects.count() == 2
    assert not ResultReview.objects.exists()

    # Both attempts are still idempotent after the first results have been stored.
    saved_at = revision(study)
    for original, expected_url, receipt in (
        (bad, rejected_url, rejected),
        (good, accepted_url, accepted),
    ):
        check(original)
        expect(page).to_have_url(expected_url)
        assert download(page, "Download receipt")[1] == receipt
    assert revision(study) == saved_at
    assert Result.objects.count() == 2
    return accepted_url, accepted


def release_results(page, team):
    navigate(page, "Results")
    for barcode, displayed in ((NUMBER_BARCODE, "6.250 AU"), (CODE_BARCODE, "007")):
        link(page, barcode).click()
        dialog = open_dialog(page, "Review result")
        expect(dialog.get_by_text(displayed, exact=True)).to_be_visible()
        pick(field(dialog, "Decision"), "release")
        button(dialog, "Record decision").click()
        expect(page.get_by_text("Result released.", exact=True)).to_be_visible()
        page.goto(reverse("result-list"))
    releases = {
        (row.specimen.barcode, row.test_code): row
        for row in Result.objects.select_related("specimen", "review")
    }
    assert set(releases) == {(NUMBER_BARCODE, "MX1"), (CODE_BARCODE, "MX2")}
    assert all(
        row.entered_by_id == team["analyst"].pk and row.review.reviewer_id == team["reviewer"].pk
        for row in releases.values()
    )
    return releases


def expected_sponsor_rows(releases, prior_transfer="", *, context=VISIT, tests=TESTS):
    expected = {}
    for barcode, local, test, value, unit, material in tests:
        row = releases[barcode, local]
        expected[barcode, test] = {
            **context,
            "SPECIMEN": barcode,
            "MATERIAL": material,
            "EDC_TEST": test,
            "EDC_VALUE": value,
            "UNIT": unit,
            "RELEASE": str(row.pk),
            "REVISION": "1",
            "RELEASED_AT": row.released_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "CHANGE": "REISSUE" if prior_transfer else "NEW",
            "PRIOR_BATCH": prior_transfer,
            "PRIOR_RELEASE": str(row.pk) if prior_transfer else "",
            "PRIOR_REVISION": "1" if prior_transfer else "",
        }
    return expected


def prepare_and_download(page, view):
    button(page, "Prepare transfer").click()
    expect(page.get_by_role("heading", name="Frozen results", exact=True)).to_be_visible()
    batch = Transfer.objects.with_state().get(state=State.PREPARED)
    widths_fit(page, view)
    filename, package = download(page, "Download EDC package")
    assert filename == f"{batch}.edc"
    _, csv_file = download(page, "Download CSV")
    assert package.partition(b"\r\n")[2] == csv_file
    expect(page.get_by_text(sha256(package).hexdigest(), exact=True)).to_be_visible()
    expect(link(page, "Compare EDC receipt")).to_have_count(0)
    assert not batch.events.exists()
    return batch, package


def record_handoff(page, reference):
    dialog = open_dialog(page, "Record handoff")
    field(dialog, "Delivery reference").fill(reference)
    button(dialog, "Record handoff").click()
    expect(dialog).to_be_hidden()
    expect(link(page, "Compare EDC receipt")).to_be_visible()


def compare_receipt(page, receipt):
    dialog = open_dialog(page, "Compare EDC receipt")
    control = upload(dialog, "EDC receipt CSV", receipt)
    button(dialog, "Compare EDC receipt").click()
    return dialog, control


def record_response(page, *, decision, reference, reason=""):
    dialog = open_dialog(page, "Record response")
    pick(field(dialog, "Sponsor decision"), decision)
    field(dialog, "Response reference").fill(reference)
    if reason:
        field(dialog, "Reason").fill(reason)
    button(dialog, "Record response").click()
    expect(page.get_by_text(reference, exact=True)).to_be_visible()


def test_instrument_and_edc_exchange(page, view, exchange_study):
    study, team, password = exchange_study

    def act_as(role):
        sign_out(page, who=r"^(E2E |Account$)")
        sign_in(page, team[role].username, password)

    sign_in(page, team["analyst"].username, password)
    result_receipt_url, result_receipt = instrument_run(page, view, study)
    act_as("reviewer")
    releases = release_results(page, team)
    act_as("data_manager")
    navigate(page, "Sponsor transfers")
    link(page, STUDY).click()
    first, package = prepare_and_download(page, view)

    receiver = SyntheticEdcReceiver()
    expected = expected_sponsor_rows(releases)
    envelope, _, payload = package.partition(b"\r\n")
    prefix, _, _ = envelope.rpartition(b",")
    altered = payload.replace(b'"007"', b'"7"')
    assert altered != payload
    with pytest.raises(ValueError, match="checksum mismatch"):
        receiver.receive(envelope + b"\r\n" + altered, transfer=str(first), expected_rows=expected)
    with pytest.raises(ValueError, match="row mapping"):
        digest = sha256(altered).hexdigest().encode()
        receiver.receive(
            prefix + b"," + digest + b"\r\n" + altered, transfer=str(first), expected_rows=expected
        )

    # The receiver accepts the delivery, but the first reply is lost in transit.
    rejected_release = releases[CODE_BARCODE, "MX2"]
    dropped = receiver.receive(
        package,
        transfer=str(first),
        expected_rows=expected,
        reject_release=str(rejected_release.pk),
    )
    record_handoff(page, "EX-DELIVERY-01")
    assert list(first.events.values_list("action", flat=True)) == [State.SENT]
    assert not first.acknowledgements.exists()
    retry_package = download(page, "Download archived EDC package")[1]
    assert retry_package == package
    receipt = receiver.receive(retry_package, transfer=str(first), expected_rows=expected)
    assert receipt == dropped
    # Even an equivalent CSV with current checksums must not replace a delivered package.
    changed_csv = payload.replace(b"\r\n", b"\n")
    changed_package = (
        prefix + b"," + sha256(changed_csv).hexdigest().encode() + b"\r\n" + changed_csv
    )
    with pytest.raises(ValueError, match="Different bytes"):
        receiver.receive(changed_package, transfer=str(first), expected_rows=expected)

    compare_receipt(page, receipt)
    expect(page.get_by_text("Needs review", exact=True)).to_be_visible()
    expect(page.get_by_text(sha256(receipt).hexdigest(), exact=True)).to_be_visible()
    expect(page.get_by_text("EDC receipt number", exact=True)).to_be_visible()
    finding = (
        page.get_by_role("table", name="Findings").get_by_role("row").filter(has_text="Rejected")
    )
    expect(
        finding.get_by_role("link", name=f"Release {rejected_release.pk}", exact=True)
    ).to_be_visible()
    compared = first.acknowledgements.get()
    assert (compared.accepted, compared.rejected, compared.lines) == (1, 1, 2)
    assert list(first.events.values_list("action", flat=True)) == [State.SENT]
    acknowledgement_url = page.url
    compared_at = revision(study)
    widths_fit(page, view)
    first_url = reverse("transfer-detail", args=[first.pk])
    page.goto(first_url)
    dialog, upload_control = compare_receipt(page, receipt.replace(b"\r\n", b"\n"))
    expect(
        dialog.get_by_text(
            "This receipt number already identifies a different file. "
            "Ask the sponsor for a new number for a corrected receipt.",
            exact=True,
        )
    ).to_be_visible()
    expect(upload_control).to_have_value("")
    assert first.acknowledgements.count() == 1
    assert revision(study) == compared_at
    page.goto(first_url)
    compare_receipt(page, receipt)
    expect(page).to_have_url(acknowledgement_url)
    assert first.acknowledgements.count() == 1
    assert revision(study) == compared_at

    act_as("supervisor")
    closeout = reverse("study-closeout", args=[study.pk])
    page.goto(closeout)
    expect(link(page, "Acknowledgements to review")).to_be_visible()
    expect(button(page, "Lock study")).to_have_count(0)
    act_as("data_manager")
    page.goto(acknowledgement_url)
    dialog = open_dialog(page, "Review acknowledgement")
    field(dialog, "Review reason").fill("Sponsor confirmed the rejected line")
    button(dialog, "Review acknowledgement").click()
    expect(page.get_by_text("Sponsor confirmed the rejected line", exact=True)).to_be_visible()
    assert list(first.events.values_list("action", flat=True)) == [State.SENT]
    page.goto(first_url)
    record_response(
        page,
        decision=State.REJECTED,
        reference="EX-REJECT-01",
        reason="Sponsor requested a reissue",
    )
    assert list(first.events.values_list("action", flat=True)) == [State.SENT, State.REJECTED]

    page.goto(reverse("transfer-study", args=[study.pk]))
    reissue, reissue_package = prepare_and_download(page, view)
    assert reissue.pk != first.pk
    accepted_receipt = receiver.receive(
        reissue_package,
        transfer=str(reissue),
        expected_rows=expected_sponsor_rows(releases, str(first)),
    )
    record_handoff(page, "EX-DELIVERY-02")
    compare_receipt(page, accepted_receipt)
    expect(page.get_by_text("Every frozen release has one accepted reply.")).to_be_visible()
    assert list(reissue.events.values_list("action", flat=True)) == [State.SENT]
    record = reissue.acknowledgements.get()
    assert (record.accepted, record.rejected, record.lines) == (2, 0, 2)
    reissue_url = reverse("transfer-detail", args=[reissue.pk])
    page.goto(reissue_url)
    record_response(page, decision=State.ACCEPTED, reference="EX-ACCEPT-02")
    assert list(reissue.events.values_list("action", flat=True)) == [State.SENT, State.ACCEPTED]

    act_as("supervisor")
    page.goto(closeout)
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    button(page.get_by_role("main"), "Lock study").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Reason").fill("Both releases accepted in the reissue")
    button(dialog, "Lock study").click()
    expect(page.get_by_text("Both releases accepted in the reissue", exact=True)).to_be_visible()
    assert study.closeouts.get().locked
    widths_fit(page, view)

    for url, original in ((first_url, package), (reissue_url, reissue_package)):
        page.goto(url)
        expect(page.get_by_text("Study locked", exact=True)).to_be_visible()
        expect(link(page, "Compare EDC receipt")).to_have_count(0)
        assert download(page, "Download archived EDC package")[1] == original
    page.goto(result_receipt_url)
    assert download(page, "Download receipt")[1] == result_receipt
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    assert page.console_errors == []


def duplicate_cell(package, column):
    """Produce a second row repeating one cell, with a valid CSV digest."""
    envelope, _, payload = package.partition(b"\r\n")
    header, first, second = read_csv(payload)
    index = header.index(column)
    assert first[index] != second[index]
    second[index] = first[index]
    data = StringIO(newline="")
    csv.writer(data, quoting=csv.QUOTE_ALL).writerows((header, first, second))
    altered = data.getvalue().encode()
    return (
        envelope.rpartition(b",")[0]
        + b","
        + sha256(altered).hexdigest().encode()
        + b"\r\n"
        + altered
    )


def test_shared_barcode_edc_rejection_and_reissue(page, view):
    password = secrets.token_urlsafe(24)
    manager = make_user("exchange_manager", password, "data_manager")
    analyst, reviewer = worker("analyst"), worker("reviewer")
    visit = make_grouped_visit(manager, analyst, reviewer, code="EXCHANGE-02")
    study = visit.participant.study
    barcode = "EXCH-SHARED"
    specimen = make_specimen(visit, barcode=barcode)
    tests = (
        (barcode, "MX1", "EX01", "6.250", "AU", "Matrix A"),
        (barcode, "MX2", "EX02", "007", "", "Matrix A"),
    )
    site = study.study_sites.get(site=visit.participant.site)
    context = VISIT | {
        "STUDY": "EXCHANGE-02",
        "PROTOCOL": "Version 1",
        "SITE": site.code,
        "PARTICIPANT": visit.participant.code,
        "TIMEPOINT": "",
    }
    releases = {}
    for _, local, _, value, _, _ in tests:
        request = specimen.test_requests.get(requirement__test_code=local)
        releases[barcode, local] = release_result(request, analyst, reviewer, value=value)
    save_specification(
        actor=manager,
        study_id=study.pk,
        expected_version=0,
        headers=DEFAULT_HEADERS | {"test": "EDC_TEST", "result": "EDC_VALUE"},
        test_codes={"MX1": "EX01", "MX2": "EX02", "MX3": "EX03", "MX4": "EX04"},
        reason="Agreed synthetic mapping",
    )
    sign_in(page, manager.username, password)
    desk = reverse("transfer-study", args=[study.pk])
    page.goto(desk)
    for mapped in ("EX01", "EX02"):
        expect(link(page, f"{barcode} · {mapped}")).to_have_attribute(
            "href", reverse("specimen-detail", args=[specimen.pk])
        )
    first, package = prepare_and_download(page, view)
    receiver = SyntheticEdcReceiver()
    expected = expected_sponsor_rows(releases, context=context, tests=tests)
    for column, error in (("EDC_TEST", "Duplicate barcode"), ("RELEASE", "duplicate EDC release")):
        with pytest.raises(ValueError, match=error):
            receiver.receive(
                duplicate_cell(package, column), transfer=str(first), expected_rows=expected
            )
    with pytest.raises(ValueError, match="expected release"):
        receiver.receive(package, transfer=str(first), expected_rows=expected, reject_release="0")
    rejected = releases[barcode, "MX2"]
    receipt = receiver.receive(
        package, transfer=str(first), expected_rows=expected, reject_release=str(rejected.pk)
    )
    record_handoff(page, "EX-SHARED-01")
    assert receiver.receive(package, transfer=str(first), expected_rows=expected) == receipt
    compare_receipt(page, receipt)
    expect(page.get_by_text("Needs review", exact=True)).to_be_visible()
    original = page.url
    comparison = first.acknowledgements.get()
    assert (comparison.accepted, comparison.rejected, comparison.lines) == (1, 1, 2)
    finding = comparison.findings.get()
    assert finding.row == first.rows.get(result=rejected) and finding.rejected_lines == [3]
    detail = reverse("transfer-detail", args=[first.pk])
    target = link(page, f"Release {rejected.pk}")
    expect(target).to_have_attribute("href", f"{detail}#transfer-row-{finding.row_id}")
    target.press("Enter")
    expect(page.locator(f"#transfer-row-{finding.row_id}")).to_contain_text("007")
    page.goto(desk)
    expect(button(page, "Prepare transfer")).to_have_count(0)
    page.goto(detail)
    record_response(page, decision=State.REJECTED, reference="EX-REPLY", reason="Reissue file")
    page.goto(desk)
    reissue, replacement = prepare_and_download(page, view)
    for row in reissue.rows.select_related("previous"):
        previous = first.rows.get(result_id=row.result_id)
        assert row.previous == previous
        expect(link(page, f"{first} · {barcode} · {row.cells['test']}")).to_have_attribute(
            "href", f"{detail}#transfer-row-{previous.pk}"
        )
    reply = receiver.receive(
        replacement,
        transfer=str(reissue),
        expected_rows=expected_sponsor_rows(releases, str(first), context=context, tests=tests),
    )
    record_handoff(page, "EX-SHARED-02")
    compare_receipt(page, reply)
    expect(page.get_by_text("Every frozen release has one accepted reply.")).to_be_visible()
    assert reissue.acknowledgements.get().accepted == 2
    page.goto(detail)
    assert download(page, "Download archived EDC package")[1] == package
    compare_receipt(page, receipt)
    expect(page).to_have_url(original)
    assert first.acknowledgements.get().outstanding
    assert comparison.findings.get().row_id == finding.row_id
    assert page.console_errors == []
