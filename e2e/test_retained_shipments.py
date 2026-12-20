"""Follow a box pick through dispatch, manifest download and the recipient's exception."""

import csv
import io
from hashlib import sha256

import pytest
from django.urls import reverse
from helpers import field
from playwright.sync_api import expect

from specimens.models import RetainedShipment, StoragePlacement

pytestmark = pytest.mark.django_db(transaction=True)


def test_dispatch_and_resolve_missing_container(page, view, sign_in_as):
    shipment = RetainedShipment.objects.get(instruction__reference="SHIP-01")
    study = shipment.instruction.study
    dialog = page.locator("#vr-form-dialog")
    main = page.get_by_role("main")
    sign_in_as("client_services")
    page.goto(reverse("disposition", args=[study.pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(main).to_contain_text("Being packed")
    main.get_by_role("link", name=str(shipment), exact=True).press("Enter")
    expect(page).to_have_url(reverse("retained-shipment", args=[study.pk, shipment.pk]))
    expect(main).to_contain_text("DEPOT-01")
    expect(main).to_contain_text("BOX-4")
    picks = {"AUR-001-A", "AUR-001-A-01", "AUR-002-A"}
    for code in picks:
        expect(main).to_contain_text(code)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.get_by_role("link", name="Dispatch shipment").press("Enter")
    field(dialog, "Courier reference").fill("COURIER-17")
    dialog.get_by_role("checkbox").check()
    dialog.get_by_role("button", name="Dispatch shipment").press("Enter")
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("COURIER-17")
    assert not StoragePlacement.objects.filter(specimen__barcode__in=picks).exists()
    with page.expect_download() as download:
        page.get_by_role("link", name="Download manifest").click()
    content = download.value.path().read_bytes()
    expect(main).to_contain_text(sha256(content).hexdigest())
    rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    assert len(rows) == len(picks) and {row["barcode"] for row in rows} == picks
    assert all(row["study"] == study.code and row["participant"] == "A-001" for row in rows)
    assert [(row["barcode"], row["parent_barcode"]) for row in rows if row["parent_barcode"]] == [
        ("AUR-001-A-01", "AUR-001-A")
    ]

    page.get_by_role("link", name="Record receipt").press("Enter")
    field(dialog, "Reply reference").fill("REPLY-17")
    field(dialog, "Missing barcodes").fill("AUR-002-A")
    dialog.get_by_role("checkbox").check()
    dialog.get_by_role("button", name="Record receipt").press("Enter")
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("With discrepancies")
    expect(main).to_contain_text("Follow-up required")
    missing = main.get_by_role("row").filter(has_text="AUR-002-A")
    expect(missing).to_contain_text("Missing")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    page.get_by_role("link", name="Resolve follow-up").press("Enter")
    field(dialog, "Reason").fill("Container located in second pouch")
    dialog.get_by_role("button", name="Resolve follow-up").press("Enter")
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Follow-up resolved")
    expect(main).to_contain_text("Container located in second pouch")
    expect(missing).to_contain_text("Missing")
    expect(page.get_by_role("link", name="Resolve follow-up")).to_have_count(0)
    with page.expect_download() as archive:
        page.get_by_role("link", name="Download manifest").click()
    assert archive.value.path().read_bytes() == content
    for width in (360, 430, 1280):
        page.set_viewport_size({"width": width, "height": 850})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []
