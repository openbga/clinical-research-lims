"""Follow one coded visit through the published demo roles and the actual sponsor file."""

import csv
import io
import re
from datetime import UTC, datetime

from conftest import View
from django.utils import timezone
from helpers import field, grid_search, pick, sign_out
from playwright.sync_api import Page, expect


def test_site_to_sponsor_delivery(page: Page, sign_in_as, view: View, demo):
    barcode = "ORB-DELIVERY-A"
    dialog = page.locator("#vr-form-dialog")

    def switch_to(role, section):
        sign_out(page, who=r"^(Demo |Account$)")
        sign_in_as(role)
        menu = page.get_by_role("button", name="Menu", exact=True)
        if menu.is_visible():
            menu.click()
        page.locator("#vr-nav").get_by_role("link", name=section, exact=True).click()

    sign_in_as("client")
    portal = page.get_by_role("navigation", name="Portal")
    portal.get_by_role("link", name="Study visits").click()
    page.get_by_role("link", name=re.compile(r"Follow-up.*O-001 in ORBIT-02")).click()
    page.get_by_role("link", name="Record dispatch", exact=True).click()
    field(dialog, "Manifest reference").fill("ORB-DELIVERY")
    # Exercise both a known collection on the visit day and a genuinely unknown time.
    expected_collection = ""
    if view.phone:
        timestamp = field(dialog, "Dispatch time").input_value()
        field(dialog, "Collection time").fill(timestamp)
        collected = timezone.make_aware(datetime.fromisoformat(timestamp))
        expected_collection = collected.astimezone(UTC).isoformat().replace("+00:00", "Z")
    field(dialog, "Matrix A · MX1 barcode").fill(barcode)
    field(dialog, "Matrix B · MX2 barcode").fill("ORB-DELIVERY-B")
    dialog.get_by_role("button", name="Record dispatch").click()
    expect(page.get_by_role("row").filter(has_text=barcode)).to_contain_text("Awaiting receipt")

    switch_to("client_services", "Specimens")
    filters = page.get_by_role("button", name="Filter and sort")
    if filters.is_visible():
        filters.click()
    grid_search(page, "Filter specimens").fill(barcode)
    page.get_by_role("button", name="Apply", exact=True).click()
    page.get_by_role("link", name=barcode, exact=True).click()
    page.get_by_role("link", name="Record receipt", exact=True).first.click()
    field(dialog, "Scan or enter barcode").fill(barcode)
    field(dialog, "Receipt location").fill("Example receiving desk")
    pick(field(dialog, "Temperature on arrival"), "unknown")
    pick(field(dialog, "Suitability decision"), "accepted")
    dialog.get_by_role("button", name="Record receipt").click()
    expect(page.locator(".vr-page-meta")).to_contain_text("Accepted")

    switch_to("analyst", "Results")
    page.get_by_role("link", name=barcode, exact=True).click()
    page.get_by_role("link", name="Record result", exact=True).first.click()
    field(dialog, "Result value").fill("6.250")
    pick(field(dialog, "Quality control"), "pass")
    dialog.get_by_role("button", name="Save result").click()
    expect(page.get_by_text("Result saved for independent review.")).to_be_visible()

    switch_to("reviewer", "Results")
    page.get_by_role("link", name=barcode, exact=True).click()
    page.get_by_role("link", name="Review result", exact=True).first.click()
    expect(dialog.get_by_text("6.250 AU", exact=True)).to_be_visible()
    pick(field(dialog, "Decision"), "release")
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record decision").click()
    expect(page.get_by_text("Result released.")).to_be_visible()

    switch_to("data_manager", "Sponsor transfers")
    page.get_by_role("link", name="ORBIT-02", exact=True).click()
    expect(page.get_by_role("row").filter(has_text=barcode)).to_contain_text("EX01")
    page.get_by_role("button", name="Prepare transfer", exact=True).first.click()
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download CSV", exact=True).first.click()

    # A single new release. The other barcode is still in transit and older releases were sent.
    content = pending.value.path().read_text(encoding="utf-8")
    (row,) = csv.DictReader(io.StringIO(content))
    assert row.pop("RELEASE").isdigit()
    assert row.pop("RELEASED_AT").endswith("Z")
    assert row == {
        "STUDY": "ORBIT-02",
        "PROTOCOL": "1.0",
        "SITE": "S01",
        "PARTICIPANT": "O-001",
        "VISIT": "Follow-up",
        "TIMEPOINT": "Afternoon",
        "COLLECTED_AT": expected_collection,
        "SPECIMEN": barcode,
        "MATERIAL": "Matrix A",
        "TEST": "EX01",
        "RESULT": "6.250",
        "UNIT": "AU",
        "REVISION": "1",
        "CHANGE": "NEW",
        "PRIOR_BATCH": "",
        "PRIOR_RELEASE": "",
        "PRIOR_REVISION": "",
    }
    assert page.console_errors == []
