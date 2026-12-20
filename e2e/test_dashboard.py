"""The overview keeps its queues and directory usable as the available space changes."""

import re

import pytest
from conftest import View
from helpers import sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_research_queues_and_assigned_studies(page: Page, demo, view: View):
    sign_in(page, "demo_supervisor", demo.password)
    panel = page.get_by_role("region", name="Your work queues")
    recent = page.get_by_role("region", name="Your studies")
    queues = panel.locator(".vr-queue-link")
    expect(queues.first).to_contain_text("Protocol drafts")
    expect(queues).to_have_count(16)
    expect(queues.filter(has_text="Awaiting repeat")).to_have_count(1)
    expect(panel.get_by_role("link", name=re.compile("Acknowledgements to review"))).to_be_visible()
    expect(recent.locator("tbody tr")).to_have_count(3)
    expect(recent).to_contain_text("AURORA-01")
    expect(recent).to_contain_text("ORBIT-02")
    expect(recent).to_contain_text("ZENITH-03")
    expect(page.get_by_role("region", name="Visits awaiting dispatch")).to_be_visible()

    def box(locator):
        return locator.bounding_box()

    assert all(box(row)["height"] >= 44 for row in queues.all())
    if view.phone:
        assert box(recent)["y"] >= box(panel)["y"] + box(panel)["height"]
        recent.scroll_into_view_if_needed()
        expect(recent.locator("tbody tr").first).to_be_in_viewport()
    else:
        assert box(recent)["x"] >= box(panel)["x"] + box(panel)["width"]
        # Help reduces the content width independently of the viewport.
        page.get_by_role("button", name="Help", exact=True).click()
        expect(page.locator("#vr-documentation")).to_be_visible()
        assert box(recent)["y"] >= box(panel)["y"] + box(panel)["height"]
        page.locator("[data-vr-documentation-close]:visible").click()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]

    control = panel.get_by_role("button", name="Queue definitions")
    control.click()
    sheet = page.get_by_role("dialog", name="Queue definitions")
    expect(sheet).to_be_focused()
    expect(sheet).to_contain_text("Add the people the laboratory deals with there.")
    expect(sheet).to_contain_text("Studies with unresolved row findings")
    page.keyboard.press("Escape")
    expect(sheet).to_be_hidden()
    expect(control).to_be_focused()

    queues.last.locator(".vr-queue-count").click()
    expect(page).to_have_url(re.compile(r"/clients/\?active=yes&contacts=none$"))
    expect(page.get_by_role("heading", level=1, name="Client organizations")).to_be_visible()


def test_a_role_that_only_reads_organizations_sees_no_queue_or_add_button(page: Page, demo):
    sign_in(page, "demo_billing", demo.password)
    expect(page.get_by_role("heading", level=1, name="Dashboard")).to_be_visible()
    expect(page.get_by_role("region", name="Recently added organizations")).to_be_visible()
    expect(page.get_by_role("region", name="Your work queues")).to_have_count(0)
    expect(page.get_by_role("link", name="New organization")).to_have_count(0)
