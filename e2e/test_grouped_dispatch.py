"""A site declares one barcode per physical item and corrects an error by keyboard."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import expect

from clients.services import set_portal_access
from results.tests.factories import make_grouped_visit

pytestmark = pytest.mark.django_db(transaction=True)


def check_width(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.locator(".vr-table-wrap").evaluate_all(
        "tables => tables.length > 0 && tables.every(t => t.scrollWidth <= t.clientWidth + 1)"
    )


def test_grouped_barcode_fields_and_manifest(page, view):
    password = secrets.token_urlsafe(24)
    staff = make_user("group-staff", password, "supervisor")
    visit = make_grouped_visit(staff)
    site = visit.participant.site
    user = make_user("group-site", password, client=site.client)
    set_portal_access(actor=staff, user_id=user.pk, sites=[site], expected_client_id=site.client_id)
    sign_in(page, user.username, password)
    if view.phone:
        page.set_viewport_size({**view.viewport, "width": 360})
    page.goto(reverse("portal-visit", args=[visit.pk]))
    codes = "MX1, MX2, MX3"
    expect(page.get_by_role("rowheader", name=codes, exact=True)).to_be_visible()
    page.get_by_role("link", name="Record dispatch").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.locator('input[name^="barcode_"]')).to_have_count(2)
    field(dialog, "Manifest reference").fill("GROUPED")
    shared = field(dialog, f"Matrix A · {codes} barcode")
    separate = field(dialog, "Matrix A · MX4 barcode")
    shared.fill("Invalid barcode")
    shared.press("Tab")
    expect(separate).to_be_focused()
    separate.fill("OTHER")
    save = dialog.get_by_role("button", name="Record dispatch")
    save.press("Enter")
    expect(shared).to_have_attribute("aria-invalid", "true")
    expect(shared).to_be_focused()
    expect(separate).to_have_value("OTHER")
    barcode = "G" * 80
    shared.fill(barcode)
    save.press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("row").filter(has_text=barcode)).to_contain_text(codes)
    check_width(page)
    if view.phone:
        page.set_viewport_size({**view.viewport, "width": 430})
    page.get_by_role("link", name="Dispatch manifest").press("Enter")
    expect(page.get_by_role("row").filter(has_text=codes)).to_contain_text(barcode)
    expect(page.get_by_role("row").filter(has_text="MX4")).to_contain_text("OTHER")
    expect(page.locator("tbody tr")).to_have_count(2)
    expect(page.locator(f'a[href^="{reverse("result-list")}"]')).to_have_count(0)
    check_width(page)

    page.context.clear_cookies()
    sign_in(page, staff.username, password)
    page.goto(reverse("reconcile-visit", args=[visit.pk]))
    expect(page.locator("tbody tr")).to_have_count(2)
    expect(page.get_by_role("row").filter(has_text=barcode)).to_contain_text(codes)
    check_width(page)
    page.get_by_role("link", name=barcode, exact=True).press("Enter")
    expect(page.get_by_role("definition").filter(has_text=codes)).to_be_visible()
    page.get_by_role("link", name="Record receipt", exact=True).press("Enter")
    expect(dialog).to_contain_text(codes)
    assert page.console_errors == []
