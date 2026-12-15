"""A site records a partial dispatch and answers the resulting question."""

import re
import secrets

import pytest
from conftest import View
from helpers import field, grid_search, make_user, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def check_guide(page: Page, name: str, *, in_dialog=False):
    toolbar = page.locator("#vr-form-dialog" if in_dialog else ".vr-topbar")
    toolbar.locator("[data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    expect(panel.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", f"portalresearch-{name}"
    )
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    expect(panel).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def check_table_widths(page: Page):
    assert page.locator(".vr-table-wrap").evaluate_all(
        "tables => tables.length > 0 && tables.every(t => t.scrollWidth <= t.clientWidth)"
    )


def test_site_dispatch_and_reply(page: Page, view: View):
    from clients.services import set_portal_access
    from studies.tests.factories import make_visit

    password = secrets.token_urlsafe(18)
    staff = make_user("portal-supervisor", password, "supervisor")
    visit = make_visit(staff)
    site = visit.participant.site
    account = make_user("investigator", password, client=site.client)
    set_portal_access(
        actor=staff, user_id=account.pk, sites=[site], expected_client_id=site.client_id
    )
    sign_in(page, account.username, password)
    nav = page.get_by_role("navigation", name="Portal")
    nav.get_by_role("link", name="Study visits").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Study visits")
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    check_guide(page, "visits")
    if view.phone:
        page.get_by_role("button", name="Filter and sort").click()
    grid_search(page, "Filter study visits").fill("TRIAL-01")
    page.get_by_role("button", name="Apply", exact=True).click()
    page.get_by_role("link", name=re.compile("Baseline")).click()
    expect(page.get_by_role("heading", name="Expected containers")).to_be_visible()
    check_guide(page, "visit")

    page.get_by_role("link", name="Record dispatch").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    check_guide(page, "dispatch", in_dialog=True)
    expect(dialog.get_by_role("term").filter(has_text="Planned window")).to_be_visible()
    expect(field(dialog, "Collection time")).to_have_value("")
    # The longest valid codes must fit the phone layout, including the manifest header.
    reference = "M" * 80
    barcode = "A" * 80
    field(dialog, "Manifest reference").fill(reference)
    field(dialog, "Matrix A · MX1 barcode").fill(barcode)
    save = dialog.get_by_role("button", name="Record dispatch")
    save.click()
    expect(dialog).to_contain_text("Confirm the blank barcodes")
    expect(field(dialog, "Matrix A · MX1 barcode")).to_have_value(barcode)
    dialog.get_by_role("checkbox").check()
    save.click()

    expect(dialog).to_be_hidden()
    expect(page.get_by_role("link", name="Check the open queries")).to_be_visible()
    check_table_widths(page)
    page.get_by_role("link", name=re.compile("Answer query")).click()
    expect(dialog).to_be_visible()
    check_guide(page, "answer", in_dialog=True)
    reply = "The site confirms that <MX2> was omitted."
    field(dialog, "Site reply").fill(reply)
    dialog.get_by_role("button", name="Answer query").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("cell").filter(has_text=reply)).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("Answer query"))).to_have_count(0)
    check_table_widths(page)
    page.get_by_role("link", name="Dispatch manifest").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Dispatch manifest")
    check_guide(page, "manifest")
    check_table_widths(page)
    expect(page.get_by_role("definition").filter(has_text="Unknown")).to_be_visible()
    expect(page.get_by_role("definition").filter(has_text=reference)).to_be_visible()
    expect(page.get_by_role("cell", name=barcode)).to_be_visible()
    expect(page.get_by_role("cell", name="Not sent")).to_be_visible()
    expect(page.locator("main")).not_to_contain_text(reply)
    assert page.console_errors == []
