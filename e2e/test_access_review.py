"""An administrator reviews the complete synthetic directory and downloads both CSVs."""

import csv

import pytest
from conftest import View
from django.urls import reverse
from helpers import field
from playwright.sync_api import Page, expect

from accounts.models import User

pytestmark = pytest.mark.django_db(transaction=True)


def test_access_review(page: Page, view: View, sign_in_as):
    sign_in_as("admin")
    page.goto(reverse("access-review"))
    main = page.get_by_role("main")
    accounts = main.locator('table[aria-labelledby="accounts"]')
    expect(accounts.locator("tbody tr")).to_have_count(User.objects.count())
    expect(accounts).to_contain_text("AURORA-01")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    if view.phone:
        # Each phone cell is a flex row. Keep the site names one below the other.
        main_site = accounts.get_by_text("Main office (MAIN)", exact=False).bounding_box()
        north_site = accounts.get_by_text("Northside office (NORTH)", exact=False).bounding_box()
        assert north_site["y"] >= main_site["y"] + main_site["height"]
    else:
        assert accounts.evaluate("el => el.offsetWidth <= el.parentElement.clientWidth")

    def download(label):
        with page.expect_download() as event:
            main.get_by_role("link", name=label).click()
        with event.value.path().open(encoding="utf-8") as source:
            return {row["username"]: row for row in csv.DictReader(source)}

    current = download("Download accounts CSV")
    assert current.keys() == set(User.objects.values_list("username", flat=True))
    assert current["demo_client"]["organization"]
    assert current["demo_admin"]["roles"] == "admin"

    field(main, "Days since last sign-in (at least)").fill("1")
    main.get_by_role("button", name="Apply", exact=True).click()
    expect(accounts).not_to_contain_text("demo_admin")
    expect(main.get_by_role("button", name="Record review")).to_have_count(0)
    main.get_by_role("link", name="Clear filters").first.click()
    field(main, "Period start").fill("2025-01-01")
    field(main, "Changed accounts").fill("demo_analyst")
    field(main, "Review note").fill("Quarterly check")
    main.get_by_role("checkbox", name="I reviewed every account").check()
    record = main.get_by_role("button", name="Record review")
    record.press("Enter")
    expect(main).to_contain_text("followed by a space")
    expect(field(main, "Review note")).to_have_value("Quarterly check")
    field(main, "Changed accounts").fill("demo_analyst REF-7")
    record.press("Enter")
    expect(accounts).to_contain_text("Changed · REF-7")
    saved = download("Download CSV")
    assert saved.keys() == current.keys()
    assert saved["demo_analyst"]["outcome"] == "changed"
    assert saved["demo_analyst"]["reference"] == "REF-7"
    assert saved["demo_client"]["outcome"] == "kept"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
