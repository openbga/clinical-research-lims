"""Record a call, release the amended result, then check exactly what the site sees."""

from datetime import timedelta

from django.urls import reverse
from helpers import field, local_input, pick, sign_out
from playwright.sync_api import expect


def test_notify_and_release(page, sign_in_as, view, demo):
    from results.models import Result

    result = Result.objects.get(is_alert=True)
    visit = reverse("portal-visit", args=[result.specimen.visit_id])
    sign_in_as("reviewer")
    page.locator(".vr-queue-link").filter(has_text="Alert values to notify").press("Enter")
    page.locator('[data-vr-grid="results.alerts"] .vr-row-link').press("Enter")
    main = page.get_by_role("main")
    expect(main).to_contain_text("1.38 AU")
    page.get_by_role("link", name="Record notification").first.press("Enter")
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Status"), "yes")
    field(dialog, "Contact role").fill("Site coordinator")
    pick(field(dialog, "Channel"), "telephone")
    when = local_input(timedelta()).replace("T", " ")
    field(dialog, "Notification time").fill(when)
    field(dialog, "Notification time").press("Tab")
    pick(field(dialog, "Read back"), "yes")
    dialog.get_by_role("button", name="Record notification").press("Enter")
    expect(page.get_by_text("Notification saved.", exact=True)).to_be_visible()
    expect(main).to_contain_text("Site coordinator")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(reverse("alert-list"))
    expect(main).to_contain_text("No alerts to notify")
    page.goto(reverse("result-detail", args=[result.specimen_id]))
    page.get_by_role("link", name="Review result", exact=True).first.click()
    pick(field(dialog, "Decision"), "release")
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record decision").press("Enter")
    expect(page.get_by_text("Result released.")).to_be_visible()
    sign_out(page, who=r"^(Demo |Account$)")
    sign_in_as("client")
    page.goto(reverse("portal-results"))
    row = page.locator("tbody tr").filter(has_text="1.38 AU")
    expect(row).to_contain_text("Alert value")
    row.locator(".vr-row-link").press("Enter")
    expect(main).to_contain_text("Alert value")
    page.goto(visit)
    expect(main).to_contain_text("Site notified")
    expect(main).to_contain_text("Telephone")
    expect(main).to_contain_text(when)
    expect(main).not_to_contain_text("Site coordinator")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.console_errors == []
