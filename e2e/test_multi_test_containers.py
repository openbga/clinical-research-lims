"""Follow independent requests on one physical container through closeout and correction."""

import csv
import io
import re
import secrets
from urllib.parse import urlsplit

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from accounts.roles import MASKING_CAPABILITY
from clients.services import set_portal_access
from results.models import Disposition
from results.services import decide_request
from results.tests.factories import make_grouped_visit, release_result
from specimens.services import dispatch, receive
from specimens.tests.factories import arrival, manifest
from studies import masking
from transfers.layout import DEFAULT_HEADERS
from transfers.services import save_specification

pytestmark = pytest.mark.django_db(transaction=True)

BARCODE = "GROUP-SHARED"
SEPARATE = "GROUP-SEPARATE"
PRIVATE_CODE = "007"
PRIVATE_REASON = "Confirm the synthetic code from the source record"
CLOSE_REASON = "No observation available at the initial review"
REOPEN_REASON = "Approved follow-up observation is available"
CORRECTION_REASON = "Correct the synthetic transcription"
ORIGINAL = "6.250"
CORRECTION = "6.2750"
OBSERVATION = "Example observation present"
MAPPING = {"MX1": "EX01", "MX2": "EX02", "MX3": "EX03", "MX4": "EX04"}


@pytest.fixture
def grouped_study():
    password = secrets.token_urlsafe(24)
    users = {
        role: make_user(f"grouped_{role}", password, role)
        for role in ("supervisor", "analyst", "reviewer", "data_manager")
    }
    supervisor = users["supervisor"]
    visit = make_grouped_visit(*users.values())
    site = visit.participant.site
    study_id = visit.participant.study_id
    users["site"] = make_user("grouped_site", password, client=site.client)
    set_portal_access(
        actor=supervisor, user_id=users["site"].pk, sites=[site], expected_client_id=site.client_id
    )
    declaration = manifest(visit, "GROUP")
    declaration["barcodes"] = {
        requirement.pk: BARCODE if requirement.test_code == "MX1" else SEPARATE
        for requirement in visit.requirements()
    }
    dispatch(actor=users["site"], **declaration)
    for specimen in visit.specimens.all():
        receive(actor=supervisor, **arrival(specimen))
    shared = visit.specimens.get(barcode=BARCODE)
    release_result(
        shared.test_requests.get(requirement__test_code="MX2"),
        users["analyst"],
        users["reviewer"],
        value=PRIVATE_CODE,
        reason=PRIVATE_REASON,
    )
    separate = visit.specimens.get(barcode=SEPARATE).test_requests.get()
    decide_request(
        actor=users["reviewer"],
        request_id=separate.pk,
        expected_revision=0,
        expected_sequence=0,
        action=Disposition.CLOSE,
        reason="No usable observation for the separate container",
    )

    supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))

    def record_access(reason, **target):
        proposal = dict(actor=supervisor, study_id=study_id, **target)
        masking.decide(**proposal, token=masking.confirmation_token(**proposal), reason=reason)

    record_access("Protect the coded test", intent="protect", test_code="MX2")
    for role in ("reviewer", "data_manager"):
        record_access("Approve study access", intent="grant", user_id=users[role].pk)
    save_specification(
        actor=users["data_manager"],
        study_id=study_id,
        expected_version=0,
        headers=DEFAULT_HEADERS,
        test_codes=MAPPING,
        reason="Agree the synthetic test codes",
    )
    return visit, shared, users, password


def link(scope, label):
    return scope.get_by_role("link", name=label, exact=True).first


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True).first


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.url
    assert page.locator(
        ".vr-table-wrap:visible:not(:has(.vr-table-scroll)), .modal-body:visible"
    ).evaluate_all("els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"), page.url


def open_dialog(trigger):
    trigger.press("Enter")
    dialog = trigger.page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    # The dialog opens before HTMX settles and enables its controls.
    expect(dialog.locator("#vr-form-content")).to_have_attribute("aria-busy", "false")
    fits(trigger.page)
    return dialog


def press_submit(dialog, label):
    control = button(dialog, label)
    expect(control).to_be_enabled()
    control.press("Enter")


def submit(dialog, label):
    press_submit(dialog, label)
    expect(dialog).to_be_hidden()


def test_shared_container_request_to_relock(page, view, new_context, grouped_study):
    visit, shared, users, password = grouped_study
    study_id = visit.participant.study_id
    specimen_url = reverse("specimen-detail", args=[shared.pk])
    closeout_url = reverse("study-closeout", args=[study_id])
    transfer_url = reverse("transfer-study", args=[study_id])
    results_url = reverse("result-list", query={"study": study_id})
    errors = {"supervisor": page.console_errors}

    def sign_in_role(role):
        tab = page
        if role != "supervisor":
            tab = new_context().new_page()
            tab.set_viewport_size(view.viewport)
            tab.emulate_media(color_scheme=view.theme)
            errors[role] = []
            tab.on(
                "console",
                lambda msg: errors[role].append(msg.text) if msg.type == "error" else None,
            )
            tab.on("pageerror", lambda err: errors[role].append(str(err)))
        sign_in(tab, users[role].username, password)
        expect(tab.locator("html")).to_have_attribute("data-bs-theme", view.theme)
        return tab

    def request_link(tab, code):
        return link(tab, f"{BARCODE} · {code}")

    def open_request(tab, code):
        tab.goto(results_url)
        request_link(tab, code).press("Enter")
        expect(
            tab.get_by_role("heading", level=1, name=f"Result for {BARCODE} · {code}")
        ).to_be_visible()
        fits(tab)

    def enter(code, value, *, reason=""):
        open_request(analyst, code)
        dialog = open_dialog(link(analyst, "Amend result" if reason else "Record result"))
        expect(dialog.locator("legend")).to_have_text(f"{BARCODE} · {code}")
        field(dialog, "Result value").fill(value)
        pick(field(dialog, "Quality control"), "pass")
        if reason:
            field(dialog, "Reason").fill(reason)
        submit(dialog, "Save revision" if reason else "Save result")
        expect(
            analyst.get_by_text("Result saved for independent review.", exact=True)
        ).to_be_visible()
        expect(link(analyst, "Review result")).to_have_count(0)

    def release(code, displayed_value):
        open_request(reviewer, code)
        dialog = open_dialog(link(reviewer, "Review result"))
        expect(dialog.get_by_text(displayed_value, exact=True)).to_be_visible()
        pick(field(dialog, "Decision"), "release")
        submit(dialog, "Record decision")
        expect(reviewer.get_by_text("Result released.", exact=True)).to_be_visible()

    def count_outstanding(label, count):
        row = page.get_by_role("row").filter(
            has=page.get_by_role("rowheader", name=label, exact=True)
        )
        expect(
            row.get_by_role("cell", name=re.compile(rf"^(?:Outstanding )?{count}$"))
        ).to_be_visible()

    def closeout(label, reason, *, approval=""):
        dialog = open_dialog(button(page.get_by_role("main"), label))
        field(dialog, "Reason").fill(reason)
        if approval:
            field(dialog, "Approval reference").fill(approval)
        submit(dialog, label)
        expect(page.locator(".vr-timeline").get_by_text(reason, exact=True)).to_be_visible()
        fits(page)

    def download(label):
        with sponsor.expect_download() as pending:
            link(sponsor, label).press("Enter")
        return pending.value.path().read_bytes()

    def transfer_rows(title):
        return sponsor.get_by_role("table", name=title, exact=True).locator("tbody tr")

    def sponsor_row(rows, mapped_test):
        return rows.filter(has=link(sponsor, f"{BARCODE} · {mapped_test}"))

    def prepare():
        button(sponsor, "Prepare transfer").press("Enter")
        expect(sponsor.get_by_role("heading", name="Frozen results", exact=True)).to_be_visible()
        fits(sponsor)
        content = download("Download CSV")
        rows = list(csv.DictReader(io.StringIO(content.decode())))
        by_test = {row["TEST"]: row for row in rows}
        assert len(by_test) == len(rows)
        assert {row["SPECIMEN"] for row in rows} == {BARCODE}
        assert len({row["RELEASE"] for row in rows}) == len(rows)
        return content, by_test

    def accept_file(reference):
        dialog = open_dialog(link(sponsor, "Record handoff"))
        field(dialog, "Delivery reference").fill(f"{reference}-SEND")
        submit(dialog, "Record handoff")
        dialog = open_dialog(link(sponsor, "Record response"))
        pick(field(dialog, "Sponsor decision"), "accepted")
        field(dialog, "Response reference").fill(f"{reference}-ACCEPT")
        submit(dialog, "Record response")
        expect(
            sponsor.get_by_text("This file is the accepted archive.", exact=False)
        ).to_be_visible()

    sign_in_role("supervisor")
    analyst = sign_in_role("analyst")
    reviewer = sign_in_role("reviewer")
    sponsor = sign_in_role("data_manager")
    site = sign_in_role("site")

    # Each lab action identifies a request, even when the analyst only sees protected status.
    analyst.goto(specimen_url)
    request_targets = [
        link(analyst, f"Laboratory result · {BARCODE} · {code}").get_attribute("href")
        for code in ("MX1", "MX2", "MX3")
    ]
    assert len(set(request_targets)) == 3
    fits(analyst)
    analyst.goto(results_url)
    for code, status in (("MX1", "Awaiting entry"), ("MX2", "Released"), ("MX3", "Awaiting entry")):
        row = analyst.get_by_role("row").filter(has=request_link(analyst, code))
        expect(row.get_by_text(status, exact=True)).to_be_visible()
        expect(row.get_by_text("Masked", exact=True)).to_have_count(int(code == "MX2"))
    open_request(analyst, "MX2")
    expect(analyst.get_by_text("Masked", exact=True).first).to_be_visible()
    expect(analyst.get_by_text(PRIVATE_CODE, exact=True)).to_have_count(0)
    expect(analyst.get_by_text(PRIVATE_REASON, exact=True)).to_have_count(0)
    expect(analyst.get_by_role("heading", name="History", exact=True)).to_have_count(0)
    open_request(reviewer, "MX2")
    expect(reviewer.get_by_text(PRIVATE_CODE, exact=True)).to_be_visible()
    expect(reviewer.locator(".vr-timeline")).to_contain_text(PRIVATE_REASON)

    open_request(reviewer, "MX3")
    close = link(reviewer, "Close without result")
    dialog = open_dialog(close)
    expect(field(dialog, "Reason")).to_be_focused()
    reviewer.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(close).to_be_focused()
    dialog = open_dialog(close)
    press_submit(dialog, "Close without result")
    expect(field(dialog, "Reason")).to_have_attribute("aria-invalid", "true")
    expect(field(dialog, "Reason")).to_be_focused()
    field(dialog, "Reason").fill(CLOSE_REASON)
    submit(dialog, "Close without result")
    expect(reviewer.locator(".vr-timeline")).to_contain_text(CLOSE_REASON)
    open_request(analyst, "MX3")
    expect(analyst.locator(".vr-page-meta")).to_contain_text("Closed without result")
    expect(link(analyst, "Record result")).to_have_count(0)

    enter("MX1", ORIGINAL)
    release("MX1", f"{ORIGINAL} AU")
    expect(reviewer.locator(".vr-timeline")).not_to_contain_text(CLOSE_REASON)
    expect(reviewer.locator(".vr-timeline")).not_to_contain_text(PRIVATE_REASON)
    page.goto(closeout_url)
    count_outstanding("Releases without acceptance", 2)
    expect(button(page, "Lock study")).to_have_count(0)

    sponsor.goto(transfer_url)
    preview = transfer_rows("Released results")
    expect(preview).to_have_count(2)
    expect(sponsor_row(preview, "EX01")).to_contain_text(f"{ORIGINAL} AU")
    expect(sponsor_row(preview, "EX02")).to_contain_text(PRIVATE_CODE)
    first_file, first = prepare()
    first_url = sponsor.url
    first_path = urlsplit(first_url).path
    original_row_id = sponsor_row(transfer_rows("Frozen results"), "EX01").get_attribute("id")
    assert set(first) == {"EX01", "EX02"}
    assert (first["EX01"]["RESULT"], first["EX02"]["RESULT"]) == (ORIGINAL, PRIVATE_CODE)
    for row in first.values():
        assert (row["CHANGE"], row["REVISION"]) == ("NEW", "1")
        assert not any(row[key] for key in ("PRIOR_BATCH", "PRIOR_RELEASE", "PRIOR_REVISION"))
    accept_file("GROUP-01")

    page.goto(closeout_url)
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    expect(page.get_by_text("2 requests closed without a result", exact=True)).to_be_visible()
    closeout("Lock study", "Confirm the accepted releases and closed requests")
    open_request(reviewer, "MX3")
    expect(reviewer.get_by_text("Study locked", exact=True)).to_be_visible()
    expect(link(reviewer, "Reopen request")).to_have_count(0)
    closeout("Reopen study", "Approve follow-up work on two requests", approval="GROUP-APPROVAL")

    open_request(reviewer, "MX3")
    dialog = open_dialog(link(reviewer, "Reopen request"))
    expect(dialog.get_by_text(CLOSE_REASON, exact=True)).to_be_visible()
    field(dialog, "Reason").fill(REOPEN_REASON)
    submit(dialog, "Reopen request")
    expect(reviewer.locator(".vr-page-meta")).to_contain_text("Awaiting entry")
    expect(reviewer.locator(".vr-timeline")).to_contain_text(CLOSE_REASON)
    expect(reviewer.locator(".vr-timeline")).to_contain_text(REOPEN_REASON)
    page.goto(closeout_url)
    count_outstanding("Awaiting entry", 1)
    expect(button(page, "Lock study")).to_have_count(0)

    enter("MX3", OBSERVATION)
    release("MX3", OBSERVATION)
    enter("MX1", CORRECTION, reason=CORRECTION_REASON)
    release("MX1", f"{CORRECTION} AU")
    history = reviewer.locator(".vr-timeline")
    expect(history).to_contain_text(f"Revision 1 · {ORIGINAL} AU")
    expect(history).to_contain_text(f"Revision 2 · {CORRECTION} AU")
    expect(history).to_contain_text(CORRECTION_REASON)
    page.goto(closeout_url)
    count_outstanding("Releases without acceptance", 2)
    expect(button(page, "Lock study")).to_have_count(0)

    sponsor.goto(transfer_url)
    expect(preview).to_have_count(2)
    expect(sponsor_row(preview, "EX02")).to_have_count(0)
    _, next_file = prepare()
    assert set(next_file) == {"EX01", "EX03"}
    corrected, added = next_file["EX01"], next_file["EX03"]
    assert (corrected["RESULT"], corrected["REVISION"], corrected["CHANGE"]) == (
        CORRECTION,
        "2",
        "CORRECTION",
    )
    assert (corrected["PRIOR_RELEASE"], corrected["PRIOR_REVISION"]) == (
        first["EX01"]["RELEASE"],
        "1",
    )
    correction_row = sponsor_row(transfer_rows("Frozen results"), "EX01")
    prior = f"{corrected['PRIOR_BATCH']} · {BARCODE} · EX01"
    expect(link(correction_row, prior)).to_have_attribute("href", f"{first_path}#{original_row_id}")
    assert (added["RESULT"], added["REVISION"], added["CHANGE"]) == (OBSERVATION, "1", "NEW")
    assert not any(added[key] for key in ("PRIOR_BATCH", "PRIOR_RELEASE", "PRIOR_REVISION"))
    accept_file("GROUP-02")
    sponsor.goto(first_url)
    expect(sponsor_row(transfer_rows("Frozen results"), "EX01")).to_contain_text("Release changed")
    expect(sponsor_row(transfer_rows("Frozen results"), "EX02")).not_to_contain_text(
        "Release changed"
    )
    assert download("Download archive CSV") == first_file

    page.goto(closeout_url)
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    expect(page.get_by_text("3 current releases", exact=True)).to_be_visible()
    expect(page.get_by_text("1 request closed without a result", exact=True)).to_be_visible()
    closeout("Lock study", "Confirm the follow-up and correction delivery")
    expect(page.locator(".vr-timeline").get_by_text("Study locked", exact=True)).to_have_count(2)
    expect(page.locator(".vr-timeline")).to_contain_text("Approval reference · GROUP-APPROVAL")

    site.goto(reverse("portal-visit", args=[visit.pk]))
    expect(site.get_by_text("Study locked", exact=True)).to_be_visible()
    containers = site.locator("tbody tr")
    expect(containers).to_have_count(2)
    expect(containers.filter(has_text=BARCODE)).to_contain_text("MX1, MX2, MX3")
    expect(containers.filter(has_text=SEPARATE)).to_contain_text("MX4")
    for private in (CLOSE_REASON, REOPEN_REASON, PRIVATE_REASON, OBSERVATION, CORRECTION):
        expect(site.get_by_role("main")).not_to_contain_text(private)
    expect(site.locator(f'a[href^="{reverse("result-list")}"]')).to_have_count(0)
    fits(site)
    assert not any(errors.values()), errors
