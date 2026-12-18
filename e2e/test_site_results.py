"""Follow a selected repeat from the seeded site through removal of its recipient."""

import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, sign_out
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_site_results_and_removal(page: Page, view: View, sign_in_as):
    from studies.models import Study

    study = Study.objects.get(code="AURORA-01")
    sign_in_as("client")
    home = reverse("portal:home")
    page.goto(home)
    corrections = page.locator('table[aria-labelledby="corrections-heading"]')
    expect(corrections).to_contain_text("A-002")
    corrections.get_by_role("link", name=re.compile("MX1")).press("Enter")
    expect(page.locator(".vr-facts")).to_contain_text("2.36 AU")
    expect(page.locator(".vr-facts")).to_contain_text("2.63 AU")
    expect(page.get_by_text("Corrected", exact=True).first).to_be_visible()
    page.get_by_role("button", name="Mark as seen").first.press("Enter")
    expect(page.get_by_text("Correction marked as seen.", exact=True)).to_be_visible()
    page.goto(home)
    expect(corrections).to_have_count(0)
    nav = page.get_by_role("navigation", name="Portal")
    nav.get_by_role("link", name="Results").click()
    table = page.locator('[data-vr-grid="portalresearch.results"]')
    expect(table.locator("tbody tr")).to_have_count(4)
    expect(table).not_to_contain_text("MX2")
    expect(table).not_to_contain_text("1.38 AU")
    expect(table).to_contain_text("1.83 AU")
    expect(table).to_contain_text("Correction in progress")
    expect(table).to_contain_text("Corrected")
    repeat = table.locator("tbody tr").filter(has_text="4.16 AU")
    expect(repeat).to_contain_text("Revision 2")
    expect(repeat).not_to_contain_text("4.20 AU")
    repeat.locator(".vr-row-link").press("Enter")
    facts = page.locator(".vr-facts")
    expect(facts).to_contain_text("4.16 AU")
    expect(facts).to_contain_text("Approved")
    expect(facts).to_contain_text("High")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    facts.get_by_role("link", name=re.compile("Follow-up|Baseline")).click()
    expect(page.get_by_role("main")).to_contain_text("4.16 AU")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    sign_out(page, who=r"^(Demo |Account$)")

    sign_in_as("study_manager")
    page.goto(reverse("study-detail", args=[study.pk]))
    page.get_by_role("link", name="Site results").click()
    expect(page.get_by_role("heading", name="Visible tests")).to_be_visible()
    expect(corrections).to_have_count(0)
    page.get_by_role("link", name=re.compile("Remove recipient")).press("Enter")
    dialog = page.locator("#vr-form-dialog")
    field(dialog, "Reason").fill("End of site assignment")
    dialog.get_by_role("button", name="Remove recipient").click()
    expect(page.get_by_text("No result recipients", exact=True)).to_be_visible()
    expect(page.get_by_text("End of site assignment", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    sign_out(page, who=r"^(Demo |Account$)")
    sign_in_as("client")
    expect(nav.get_by_role("link", name="Results")).to_have_count(0)
    assert page.goto(reverse("portal-results")).status == 404
