"""Follow the demo study's counts to matching records and the downloaded figures."""

import csv

import pytest
from conftest import View
from django.urls import reverse
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)


def test_study_metrics(page: Page, view: View, sign_in_as):
    from studies.models import Study

    study = Study.objects.get(code="AURORA-01")
    sign_in_as("study_manager")
    page.goto(reverse("study-detail", args=[study.pk]))
    tab = page.locator(".vr-section-tabs").get_by_role("link", name="Metrics")
    tab.press("Enter")
    expect(tab).to_have_attribute("aria-current", "page")
    page.get_by_role("button", name="Apply", exact=True).press("Enter")

    def rows(section):
        return page.locator(f'table[aria-labelledby="{section}"] tbody tr')

    def counts(row):
        return [int(link.text_content().split(" · ")[0]) for link in row.get_by_role("link").all()]

    expect(rows("containers").locator("th")).to_have_text(["S01", "S02", "S03", "Total"])
    assert counts(rows("containers").last) == [18, 1, 1, 3]
    assert counts(rows("results").last) == [1, 1, 1, 2]
    expect(rows("times").last.locator("td").first).to_have_text("1.50")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    with page.expect_download() as download:
        page.get_by_role("link", name="Download CSV").click()
    with download.value.path().open(encoding="utf-8") as file:
        exported = {(r["site"], r["metric"]): r["value"] for r in csv.DictReader(file)}
    assert exported["", "received"] == "18"
    assert exported["S01", "received"] == "16"
    assert exported["S03", "collection_receipt_hours"] == ""

    rows("containers").first.get_by_role("link").first.press("Enter")
    expect(rows("matches")).to_have_count(16)
    expect(rows("matches").locator("td:nth-child(2)")).to_have_text(["S01"] * 16)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    tab.click()
    age_count = counts(rows("ages").last)[0]
    assert age_count > 0
    rows("ages").last.get_by_role("link").click()
    expect(rows("matches")).to_have_count(age_count)
    rows("matches").get_by_role("link", name="C000000000801 · Expired kit").click()
    expect(page.locator("main")).to_contain_text("C000000000801")
