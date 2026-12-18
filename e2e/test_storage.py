"""Find a retained container, record a move and take it out for analysis."""

import pytest
from django.urls import reverse
from helpers import field, pick, sign_in
from playwright.sync_api import expect

from specimens.models import StorageBox

pytestmark = pytest.mark.django_db(transaction=True)


def test_trace_storage(page, demo, view):
    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("storage-list"))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    page.get_by_role("link", name="BOX-2", exact=True).press("Enter")
    expect(page.get_by_role("heading", name="Box positions")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("link", name="AUR-001-B").click()
    expect(page.get_by_text("Moved in storage", exact=True)).to_be_visible()
    page.get_by_role("link", name="Store or move").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Storage unit"), label="RF-01 · Refrigerator · Refrigerated")
    dialog.get_by_role("button", name="Store or move").click()
    expect(dialog).to_contain_text("Explain why the storage condition differs")
    field(dialog, "Reason").fill("REF-23")
    dialog.get_by_role("button", name="Store or move").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("RF-01", exact=True)).to_be_visible()
    page.get_by_role("link", name="Take out for analysis").click()
    field(dialog, "New location").fill("BENCH-4")
    dialog.get_by_role("button", name="Take out for analysis").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("definition").filter(has_text="BENCH-4")).to_be_visible()
    page.get_by_role("link", name="Store or move").click()
    box = StorageBox.objects.get(code="BOX-1")
    pick(field(dialog, "Storage unit"), label=str(box.unit))
    pick(field(dialog, "Box"), label=str(box))
    field(dialog, "Row").fill("2")
    field(dialog, "Column").fill("3")
    dialog.get_by_role("button", name="Store or move").click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_role("definition").filter(has_text="FZ-01 · BOX-1 · 2,3")).to_be_visible()
    page.get_by_role("link", name="Study inventory", exact=True).click()
    expect(page.get_by_role("link", name="AUR-001-B")).to_be_visible()
    with page.expect_download() as downloaded:
        page.get_by_role("link", name="Download full CSV").click()
    assert '"AUR-001-B","FZ-01","BOX-1","2","3"' in downloaded.value.path().read_text()
    assert page.console_errors == []
