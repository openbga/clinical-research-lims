"""Protect an existing test, grant independent access and revoke it in Chromium."""

import csv
import io
import re
import secrets
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from urllib.parse import urljoin

import pytest
from conftest import View
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from accounts.models import User
from accounts.roles import MASKING_CAPABILITY
from clients.services import set_portal_access
from results import instruments
from results.tests.factories import instrument_file, make_grouped_visit, release_result
from specimens.services import dispatch, receive
from specimens.tests.factories import arrival, make_specimen, manifest
from studies.tests.factories import make_visit
from transfers.layout import DEFAULT_HEADERS
from transfers.models import State
from transfers.selectors import preview
from transfers.services import prepare, record_step, save_specification

pytestmark = [
    pytest.mark.django_db(transaction=True, reset_sequences=True),
    pytest.mark.confirmation,
]

STUDY = "MASK-01"
PROTECTED_BARCODE = "MASK-0"
OPEN_BARCODE = "MASK-1"
ORIGINAL = "781.2340"
BEFORE = "782.4560"
AFTER = "783.6780"
UNSAVED = "784.9010"
OPEN_VALUE = "19.0250"
OLD_REASON = "Correct original synthetic observation"
NEW_REASON = "Amend the synthetic observation after review"
DRAFT_REASON = "Correction left in the open form"
PRIVATE = (ORIGINAL, BEFORE, AFTER, UNSAVED, OLD_REASON, NEW_REASON, DRAFT_REASON)


@dataclass(frozen=True)
class Account:
    user: User
    password: str = dataclass_field(repr=False)

    def enter(self, page: Page):
        sign_in(page, self.user.username, self.password)
        expect(page.get_by_role("heading", name="Sign in", exact=True)).to_have_count(0)


@pytest.fixture
def masked_study():
    def account(role, *, client=None):
        password = secrets.token_urlsafe(24)
        roles = () if client else (role,)
        user = make_user(f"mask_{role}", password, *roles, client=client)
        return Account(user, password)

    users = {
        name: account(role)
        for name, role in (
            ("manager", "supervisor"),
            ("analyst", "analyst"),
            ("reviewer", "reviewer"),
            ("sponsor", "data_manager"),
            ("admin", "admin"),
        )
    }
    manager = users["manager"].user
    manager.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    analyst = users["analyst"].user
    reviewer = users["reviewer"].user
    sponsor = users["sponsor"].user
    visit = make_visit(manager, analyst, reviewer, sponsor, code=STUDY)
    study = visit.participant.study
    site = visit.participant.site
    users["portal"] = account("site", client=site.client)
    set_portal_access(
        actor=manager,
        user_id=users["portal"].user.pk,
        sites=[site],
        expected_client_id=site.client_id,
    )

    # Offset request and specimen IDs in a study outside the analyst's worklist.
    make_specimen(make_grouped_visit(), barcode="MASK-GROUP")
    dispatch(actor=manager, **manifest(visit, "MASK"))
    for specimen in visit.specimens.all():
        receive(actor=manager, **arrival(specimen))
    protected = visit.specimens.get(barcode=PROTECTED_BARCODE)
    release_result(protected, analyst, reviewer, value=ORIGINAL)
    release_result(protected, analyst, reviewer, value=BEFORE, reason=OLD_REASON)

    # Even rejected instrument attempts carry study-specific metadata.
    receipt = instruments.check_file(
        actor=analyst,
        study_id=study.pk,
        content=instrument_file("UNKNOWN,MX1,AU,2.05,pass,", study=STUDY, run=91),
    ).attempt
    assert not receipt.lines.filter(result__isnull=False).exists()

    scope = dict(actor=sponsor, study_id=study.pk)
    save_specification(
        **scope,
        expected_version=0,
        headers=DEFAULT_HEADERS,
        test_codes={"MX1": "EX01", "MX2": "EX02"},
        reason="Use the agreed synthetic layout",
    )
    batch = prepare(**scope, token=preview(sponsor, study).token)
    record_step(**scope, transfer_id=batch.pk, action=State.SENT, reference="EX-FIRST-SEND")
    record_step(**scope, transfer_id=batch.pk, action=State.ACCEPTED, reference="EX-FIRST-ACCEPT")
    return users, visit, protected, receipt, batch


def link(scope, label):
    return scope.get_by_role("link", name=label, exact=True).first


def button(scope, label):
    return scope.get_by_role("button", name=label, exact=True).first


def dialog_for(page, trigger):
    trigger.press("Enter")
    dialog = page.get_by_role("dialog").filter(has=page.locator("form.vr-form"))
    expect(dialog).to_be_visible()
    return dialog


def download(page, label):
    with page.expect_download() as pending:
        link(page, label).click()
    return pending.value.path().read_bytes()


def assert_no_private_text(response, *more):
    body = response.text()
    for text in (*PRIVATE, *more):
        assert text not in body, f"Unexpected protected text in HTTP {response.status}"


def denied(page, route, pk, status, *more):
    response = page.goto(reverse(route, args=[pk]))
    assert response.status == status
    assert_no_private_text(response, *more)


def decide(page, action, target, reason):
    dialog = dialog_for(page, link(page, f"{action} {target}"))
    field(dialog, "Reason").fill(reason)
    button(dialog, action).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(reason, exact=True).first).to_be_visible()


def no_horizontal_scroll(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def open_result(page, barcode):
    page.goto(reverse("result-list"))
    item = link(page, barcode)
    item.press("Enter")
    expect(page.get_by_role("heading", name=f"Result for {barcode}", level=1)).to_be_visible()


def masked_result(page, specimen):
    worklist = page.goto(reverse("result-list"))
    expect(page.get_by_role("row").filter(has=link(page, specimen.barcode))).to_contain_text(
        "Masked"
    )
    expect(page.get_by_role("row").filter(has=link(page, OPEN_BARCODE))).not_to_contain_text(
        "Masked"
    )
    assert_no_private_text(worklist)
    with page.expect_navigation() as navigation:
        link(page, specimen.barcode).press("Enter")
    expect(page.get_by_text("Masked", exact=True).first).to_be_visible()
    expect(page.get_by_text("Released", exact=True)).to_be_visible()
    expect(page.get_by_text(re.compile("Ask a study manager for access"))).to_be_visible()
    expect(link(page, "Amend result")).to_have_count(0)
    expect(link(page, "Review result")).to_have_count(0)
    assert_no_private_text(navigation.value, "Released for transfer", "Revision 1", "Revision 2")
    no_horizontal_scroll(page)


def fill_result(dialog, value, reason):
    field(dialog, "Result value").fill(value)
    pick(field(dialog, "Quality control"), "pass")
    if reason:
        field(dialog, "Reason").fill(reason)


def enter_result(page, barcode, value, *, reason=""):
    open_result(page, barcode)
    amend = bool(reason)
    dialog = dialog_for(page, link(page, "Amend result" if amend else "Record result"))
    fill_result(dialog, value, reason)
    button(dialog, "Save revision" if amend else "Save result").press("Enter")
    expect(page.get_by_text("Result saved for independent review.")).to_be_visible()


def review_result(page, barcode, value):
    open_result(page, barcode)
    dialog = dialog_for(page, link(page, "Review result"))
    expect(dialog.get_by_text(f"{value} AU", exact=True)).to_be_visible()
    pick(field(dialog, "Decision"), "release")
    button(dialog, "Record decision").press("Enter")
    expect(page.get_by_text("Result released.")).to_be_visible()


def test_result_masking_across_existing_records_and_files(
    page: Page, view: View, new_context, masked_study
):
    users, visit, protected, receipt, batch = masked_study
    study = visit.participant.study

    def open_tab(context):
        tab = context.new_page()
        tab.set_viewport_size(view.viewport)
        tab.emulate_media(color_scheme=view.theme)
        return tab

    def sign_in_separately(role):
        tab = open_tab(new_context())
        users[role].enter(tab)
        return tab

    analyst = sign_in_separately("analyst")
    sponsor = sign_in_separately("sponsor")
    receipt_url = reverse("instrument-receipt", args=[receipt.pk])
    archive_url = reverse("transfer-detail", args=[batch.pk])
    analyst.goto(receipt_url)
    receipt_bytes = download(analyst, "Download receipt")
    assert receipt.checksum.encode() in receipt_bytes
    sponsor.goto(archive_url)
    archive_bytes = download(sponsor, "Download archive CSV")
    (original_row,) = csv.DictReader(io.StringIO(archive_bytes.decode()))
    assert (original_row["SPECIMEN"], original_row["RESULT"]) == (PROTECTED_BARCODE, BEFORE)

    manager = users["manager"]
    manager.enter(page)
    study_url = reverse("study-detail", args=[study.pk])
    page.goto(study_url)
    link(page, "Result masking").press("Enter")
    expect(page.get_by_role("heading", name="Result masking", level=1)).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    settings_url = page.url
    protect = link(page, "Protect test MX1")
    dialog = dialog_for(page, protect)
    expect(field(dialog, "Reason")).to_be_focused()
    expect(dialog.get_by_text(re.compile("instrument.*sponsor", re.I))).to_be_visible()
    no_horizontal_scroll(page)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(protect).to_be_focused()

    dialog = dialog_for(page, protect)
    reason = "Protect the selected test throughout this study"
    field(dialog, "Reason").fill(reason)
    button(dialog, "Protect test").press("Enter")
    expect(dialog.get_by_text("Enter your password to save this change.")).to_be_visible()
    expect(field(dialog, "Reason")).to_have_value(reason)
    proof = field(dialog, "Your password")
    expect(proof).to_be_focused()
    expect(proof).to_have_attribute("type", "password")
    assert not study.protected_tests.exists()
    proof.fill(manager.password)
    button(dialog, "Protect test").press("Enter")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(settings_url)
    expect(page.get_by_text(reason, exact=True).first).to_be_visible()
    expect(link(page, "Protect test MX1")).to_have_count(0)
    expect(link(page, "Protect test MX2")).to_be_visible()

    masked_result(page, protected)
    denied(page, "result-entry", protected.pk, 403)
    page.goto(study_url)
    expect(link(page, "Study transfers")).to_have_count(0)

    analyst.goto(reverse("result-list"))
    expect(link(analyst, "Import results")).to_be_visible()
    expect(link(analyst, "Instrument files")).to_have_count(0)
    analyst.goto(reverse("instrument-list"))
    expect(analyst.get_by_role("link", name=re.compile("^Run 91"))).to_have_count(0)
    denied(analyst, "instrument-receipt", receipt.pk, 404, receipt.checksum)
    denied(analyst, "instrument-download", receipt.pk, 404, receipt.checksum)

    sponsor.goto(reverse("transfer-list"))
    expect(link(sponsor, STUDY)).to_have_count(0)
    denied(sponsor, "transfer-detail", batch.pk, 404, batch.checksum)
    denied(sponsor, "transfer-download", batch.pk, 404, batch.checksum)
    denied(sponsor, "transfer-edc-download", batch.pk, 404, batch.checksum)

    # The same visit's other test remains usable before either staff member gets a grant.
    reviewer = sign_in_separately("reviewer")
    enter_result(analyst, OPEN_BARCODE, OPEN_VALUE)
    review_result(reviewer, OPEN_BARCODE, OPEN_VALUE)
    denied(reviewer, "result-review", protected.pk, 403)

    page.goto(settings_url)
    for role in ("analyst", "reviewer", "sponsor"):
        decide(page, "Grant access", users[role].user.username, f"Approved study access for {role}")
    analyst.goto(receipt_url)
    assert download(analyst, "Download receipt") == receipt_bytes
    sponsor.goto(archive_url)
    assert download(sponsor, "Download archive CSV") == archive_bytes

    enter_result(analyst, PROTECTED_BARCODE, AFTER, reason=NEW_REASON)
    review_result(reviewer, PROTECTED_BARCODE, AFTER)
    expect(reviewer.get_by_text(f"Revision 1 · {ORIGINAL} AU · QC passed")).to_be_visible()
    expect(reviewer.get_by_text(OLD_REASON, exact=True)).to_be_visible()

    # Open amendments through both detail routes before the manager withdraws access.
    test_request = protected.test_requests.get()
    assert test_request.pk != protected.pk
    open_result(analyst, PROTECTED_BARCODE)
    expect(analyst).to_have_url(reverse("result-request-detail", args=[test_request.pk]))
    specimen_tab = open_tab(analyst.context)
    specimen_detail = reverse("result-detail", args=[protected.pk])
    specimen_tab.goto(specimen_detail)
    expect(specimen_tab).to_have_url(specimen_detail)

    amendments = []
    for tab, path in (
        (analyst, reverse("result-request-entry", args=[test_request.pk])),
        (specimen_tab, reverse("result-entry", args=[protected.pk])),
    ):
        target = urljoin(tab.url, path)
        stale = dialog_for(tab, link(tab, "Amend result"))
        expect(stale.locator("form.vr-form")).to_have_attribute("action", target)
        expect(stale.locator("legend")).to_have_text(f"{PROTECTED_BARCODE} · MX1")
        fill_result(stale, UNSAVED, DRAFT_REASON)
        amendments.append((tab, stale, target))

    revisions = protected.results.order_by("revision")
    history = list(revisions.values())
    assert [entry["revision"] for entry in history] == [1, 2, 3]
    decide(page, "Revoke access", users["analyst"].user.username, "Analyst assignment completed")
    for tab, stale, target in amendments:
        with tab.expect_response(
            lambda response, target=target: (
                response.request.method == "POST" and response.url == target
            )
        ) as posted:
            button(stale, "Save revision").press("Enter")
        response = posted.value
        assert response.status == 403
        assert re.search(
            r"<h1\b[^>]*>\s*You do not have access to this page\s*</h1>", response.text()
        )
        assert_no_private_text(response)
        assert list(revisions.values()) == history
    masked_result(analyst, protected)
    denied(analyst, "instrument-download", receipt.pk, 404, receipt.checksum)

    # Deliver both current releases and lock from the manager's status-only checklist.
    sponsor.goto(reverse("transfer-list"))
    link(sponsor, STUDY).click()
    button(sponsor, "Prepare transfer").click()
    dialog = dialog_for(sponsor, link(sponsor, "Record handoff"))
    field(dialog, "Delivery reference").fill("EX-FINAL-SEND")
    button(dialog, "Record handoff").press("Enter")
    dialog = dialog_for(sponsor, link(sponsor, "Record response"))
    pick(field(dialog, "Sponsor decision"), "accepted")
    field(dialog, "Response reference").fill("EX-FINAL-ACCEPT")
    button(dialog, "Record response").press("Enter")
    expect(sponsor.get_by_text("This file is the accepted archive.", exact=False)).to_be_visible()

    page.goto(reverse("study-closeout", args=[study.pk]))
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    dialog = dialog_for(page, button(page, "Lock study"))
    field(dialog, "Reason").fill("Checked every current release and sponsor response")
    button(dialog, "Lock study").press("Enter")
    expect(page.get_by_text("Study locked", exact=True).first).to_be_visible()
    sponsor.goto(archive_url)
    assert download(sponsor, "Download archive CSV") == archive_bytes
    page.goto(settings_url)
    expect(page.get_by_role("link", name=re.compile("^Grant access "))).to_have_count(0)
    decide(page, "Revoke access", users["sponsor"].user.username, "Sponsor archive work completed")
    denied(sponsor, "transfer-download", batch.pk, 404, batch.checksum)

    admin = sign_in_separately("admin")
    admin.goto(study_url)
    expect(link(admin, "Result masking")).to_have_count(0)
    masked_result(admin, protected)
    denied(admin, "transfer-detail", batch.pk, 404, batch.checksum)

    portal = sign_in_separately("portal")
    portal.get_by_role("navigation", name="Portal").get_by_role("link", name="Study visits").click()
    portal.get_by_role("link", name=re.compile("Baseline")).click()
    expect(portal.get_by_role("row").filter(has_text=PROTECTED_BARCODE)).to_contain_text("Accepted")
    expect(link(portal, "Dispatch manifest")).to_be_visible()
    expect(
        portal.get_by_role("link", name=re.compile("Result masking|Sponsor transfers"))
    ).to_have_count(0)
    for text in PRIVATE:
        expect(portal.locator("main")).not_to_contain_text(text)
    denied(portal, "result-detail", protected.pk, 403)
