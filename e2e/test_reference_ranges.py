"""Record and correct a published test's limits at phone and desktop widths."""

import secrets

import pytest
from conftest import View
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect

from studies.tests.factories import make_visit


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "title,record,correct",
    [
        ("Reference ranges", "Record range", "Correct range"),
        ("Alert limits", "Record alert limits", "Correct alert limits"),
    ],
)
def test_record_and_correct_limits(page: Page, view: View, title, record, correct):
    password = secrets.token_urlsafe(18)
    manager = make_user("range_manager", password, "study_manager")
    visit = make_visit(manager, code="RANGE-01")
    sign_in(page, manager.username, password)
    page.goto(reverse("study-detail", args=[visit.participant.study_id]))
    page.get_by_role("link", name=title, exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name=f"{record} MX1 AU").press("Enter")
    expect(dialog).to_be_visible()
    field(dialog, "Effective from").fill("2026-04-01")
    field(dialog, "Effective from").press("Tab")
    lower = field(dialog, "Lower limit")
    expect(dialog.locator("#id_lower_unit")).to_have_text("AU")
    assert lower.get_attribute("inputmode") is None and lower.get_attribute("maxlength") is None
    lower.fill("-0.100")
    field(dialog, "Upper limit").fill("5.090")
    pick(field(dialog, "Source"), value="sponsor")
    field(dialog, "Reason").fill("Initial agreement")
    dialog.get_by_role("button", name=record, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    page.get_by_role("link", name=f"{correct} MX1 AU").press("Enter")
    expect(dialog).to_be_visible()
    expect(field(dialog, "Lower limit")).to_have_value("-0.100")
    field(dialog, "Upper limit").fill("5.900")
    field(dialog, "Reason").fill("Correct transposed digits")
    dialog.get_by_role("button", name=correct, exact=True).press("Enter")
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Replaced by version 2", exact=True)).to_be_visible()
    expect(page.get_by_text("Upper limit 5.090", exact=False).first).to_be_visible()
    expect(page.get_by_text("Upper limit 5.900", exact=False).first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
