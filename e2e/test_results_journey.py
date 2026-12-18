"""A synthetic result follows the same entry, review and amendment controls at phone widths."""

from django.urls import reverse
from helpers import field, pick, sign_out
from playwright.sync_api import expect


def _check_help(page, trigger, doc):
    trigger.locator("[data-vr-documentation-toggle]").click()
    drawer = page.locator("#vr-documentation")
    expect(drawer.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", f"results-{doc}"
    )
    drawer.get_by_role("button", name="Close documentation").click()
    expect(drawer).to_be_hidden()


def test_independent_result_review(page, sign_in_as, view, demo):
    sign_in_as("analyst")
    page.goto(reverse("result-list", query={"state": "new"}))
    topbar = page.locator(".vr-topbar")
    _check_help(page, topbar, "worklist")
    page.get_by_role("link", name="AUR-007-A", exact=True).click()
    _check_help(page, topbar, "detail")
    page.get_by_role("link", name="Record result", exact=True).first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    _check_help(page, dialog, "entry")
    indicator = dialog.locator("[data-range-limits]")
    for value, label in (("1.999999999999", "Low"), ("4.50", "Within range"), ("5.060", "High")):
        field(dialog, "Result value").fill(value)
        expect(indicator).to_have_text(label)
    pick(field(dialog, "Quality control"), "hold")
    dialog.get_by_role("button", name="Save result").click()
    expect(dialog.get_by_text("Give a reason for this change.")).to_be_visible()
    expect(field(dialog, "Result value")).to_have_value("5.060")
    pick(field(dialog, "Quality control"), "pass")
    dialog.get_by_role("button", name="Save result").click()
    expect(page.get_by_text("Result saved for independent review.")).to_be_visible()
    expect(page.get_by_text("5.060 AU", exact=True)).to_be_visible()
    sign_out(page, who="^Account$" if view.phone else "^Demo Analyst$")

    sign_in_as("reviewer")
    page.goto(reverse("result-list", query={"state": "review"}))
    page.get_by_role("link", name="AUR-007-A", exact=True).click()
    page.get_by_role("link", name="Review result", exact=True).first.click()
    _check_help(page, dialog, "review")
    expect(dialog.get_by_text("5.060 AU", exact=True)).to_be_visible()
    expect(dialog.get_by_text("High · 2.00 – 4.50 AU (version 2)")).to_be_visible()
    pick(field(dialog, "Decision"), "release")
    password = field(dialog, "Your password")
    password.fill(demo.password + "x")
    dialog.get_by_role("button", name="Record decision").press("Enter")
    expect(dialog.get_by_text("Incorrect password.")).to_be_visible()
    expect(password).to_have_value("")
    password.fill(demo.password)
    dialog.get_by_role("button", name="Record decision").click()
    expect(page.get_by_text("Result released.")).to_be_visible()
    expect(page.get_by_text("Released for transfer", exact=True)).to_be_visible()
    for area in (page.locator("dl.vr-facts").first, page.locator(".vr-timeline").first):
        expect(area).to_contain_text("Approved · Demo Reviewer")
        expect(area).to_contain_text("Signed facts match")
    # The demo also has a proposed amendment. Both observations belong in the
    # review dialog so the reviewer can compare them before committing a decision.
    page.goto(reverse("result-list", query={"state": "review"}))
    page.get_by_role("link", name="AUR-004-A", exact=True).click()
    page.get_by_role("link", name="Review result", exact=True).first.click()
    expect(dialog.get_by_text("1.38 AU", exact=True)).to_be_visible()
    expect(dialog.get_by_text("1.83 AU (revision 1)", exact=True)).to_be_visible()
    pick(field(dialog, "Decision"), "release")
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record decision").press("Enter")
    expect(page.locator(".vr-timeline").first.get_by_text("Approved", exact=True)).to_have_count(2)
    assert page.console_errors == []


def test_import_new_results(page, sign_in_as, view):
    sign_in_as("analyst")
    page.goto(reverse("result-list"))
    page.get_by_role("link", name="Import results", exact=True).first.click()
    _check_help(page, page.locator(".vr-topbar"), "import")
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download CSV template", exact=True).click()
    header = pending.value.path().read_bytes()
    assert header == b"barcode,test_code,unit,value,qc,reason\r\n"
    pick(field(page, "Study"), label="AURORA-01")

    def preview(unit):
        data = (
            f"AUR-007-A,MX1,{unit},4.500,pass,\nAUR-007-B,MX2,AU,2.90,hold,Review source record\n"
        )
        page.locator('input[type="file"]').set_input_files(
            {"name": "example.csv", "mimeType": "text/csv", "buffer": header + data.encode()}
        )
        page.get_by_role("button", name="Preview results", exact=True).click()

    preview("WRONG")
    expect(
        page.get_by_text("Line 2 must match the protocol test code and unit exactly.")
    ).to_be_visible()
    expect(page.get_by_role("button", name="Confirm import", exact=True)).to_have_count(0)
    preview("AU")
    table = page.get_by_role("table", name="Proposed results")
    expect(table.get_by_text("4.500 AU", exact=True)).to_be_visible()
    expect(table.get_by_text("Within range · 2.00 – 4.50 AU (version 2)")).to_be_visible()
    expect(table.get_by_text("Review source record", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Confirm import", exact=True).click()
    expect(
        page.get_by_text("Imported 2 results. Each passed result needs independent review.")
    ).to_be_visible()
    for barcode, status in (("AUR-007-A", "Awaiting review"), ("AUR-007-B", "QC hold")):
        row = page.get_by_role("link", name=barcode, exact=True).locator("xpath=ancestor::tr")
        expect(row.get_by_text(status, exact=True)).to_be_visible()
    assert page.console_errors == []


def test_paste_keeps_entire_result_for_validation(page, sign_in_as):
    """A pasted over-precision value must never become a valid observation in Chromium."""
    from results.models import Result

    sign_in_as("analyst")
    page.goto(reverse("result-list", query={"state": "new"}))
    page.get_by_role("link", name="AUR-007-A", exact=True).click()
    page.get_by_role("link", name="Record result", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    value = field(dialog, "Result value")
    reason = field(dialog, "Reason")
    allowed = "-123456789012.123456789012"
    excessive = allowed + "3"
    # Use a real paste. Playwright fill() alone would miss the browser shortening a paste.
    page.context.grant_permissions(["clipboard-write"])
    value.focus()
    page.evaluate("text => navigator.clipboard.writeText(text)", excessive)
    value.press("ControlOrMeta+v")
    expect(value).to_have_value(excessive)
    reason.focus()
    page.evaluate("text => navigator.clipboard.writeText(text)", "x" * 501)
    reason.press("ControlOrMeta+v")
    expect(reason).to_have_value("x" * 501)
    pick(field(dialog, "Quality control"), "pass")
    dialog.get_by_role("button", name="Save result").click()
    expect(
        dialog.get_by_text("Ensure this value has at most 26 characters (it has 27).")
    ).to_be_visible()
    expect(
        dialog.get_by_text("Ensure this value has at most 500 characters (it has 501).")
    ).to_be_visible()
    expect(value).to_have_value(excessive)
    expect(reason).to_have_value("x" * 501)
    assert not Result.objects.filter(specimen__barcode="AUR-007-A").exists()
    value.fill(allowed)
    reason.fill("Confirmed precision")
    dialog.get_by_role("button", name="Save result").click()
    expect(page.get_by_text(f"{allowed} AU", exact=True)).to_be_visible()
    assert Result.objects.get(specimen__barcode="AUR-007-A").value == allowed
    assert page.console_errors == []


def test_report_original_after_repeat(page, sign_in_as, view, demo):
    sign_in_as("analyst")
    page.goto(reverse("result-list", query={"state": "review"}))
    page.get_by_role("link", name="AUR-004-B", exact=True).click()
    detail = page.url
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Request repeat", exact=True).first.press("Enter")
    expect(dialog).to_be_visible()
    _check_help(page, dialog, "repeat")
    pick(field(dialog, "Repeat reason"), "sponsor")
    dialog.get_by_role("button", name="Request repeat", exact=True).click()
    expect(dialog.get_by_text("Give the sponsor reference or explain the reason.")).to_be_visible()
    field(dialog, "Reference or note").fill("EX-45")
    dialog.get_by_role("button", name="Request repeat", exact=True).click()
    expect(page.get_by_text("Repeat requested.", exact=True)).to_be_visible()
    page.get_by_role("link", name="Record repeat", exact=True).first.press("Enter")
    field(dialog, "Result value").fill("5.040")
    pick(field(dialog, "Quality control"), "pass")
    field(dialog, "Reason").fill("Second reading")
    dialog.get_by_role("button", name="Save revision").click()
    expect(page.get_by_text("Result saved for independent review.")).to_be_visible()
    sign_out(page, who="^Account$" if view.phone else "^Demo Analyst$")

    sign_in_as("reviewer")
    page.goto(detail)
    page.get_by_role("link", name="Review result", exact=True).first.press("Enter")
    expect(dialog.get_by_text("Sponsor request · EX-45")).to_be_visible()
    pick(field(dialog, "Decision"), "release")
    field(dialog, "Reason").fill("Original reading confirmed")
    dialog.get_by_role("button", name="Record decision").click()
    expect(dialog.get_by_text("Choose a reported observation.")).to_be_visible()
    expect(field(dialog, "Reason")).to_have_value("Original reading confirmed")
    selected = "Observation 1 · Revision 1 · 5.01 AU"
    pick(field(dialog, "Reported observation"), label=selected)
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record decision").click()
    expect(page.get_by_text("Result released.", exact=True)).to_be_visible()
    facts = page.locator("dl.vr-facts").first
    expect(facts).to_contain_text(selected)
    expect(facts).to_contain_text("Original reading confirmed")
    expect(facts).not_to_contain_text("5.040")
    expect(page.locator(".vr-timeline").first).to_contain_text("5.040 AU")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []
