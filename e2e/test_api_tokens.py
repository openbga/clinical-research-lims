"""An administrator issues a read-only credential. Its owner checks and revokes it."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_out
from playwright.sync_api import expect

from accounts.models import User
from core.lookups import staff_label
from core.models import AccessRecord
from studies.models import Study


@pytest.mark.confirmation
def test_personal_token(page, view, sign_in_as, demo):
    sign_in_as("admin")
    page.get_by_role("button", name=re.compile(r"^(Demo |Account$)")).click()
    page.get_by_role("link", name="API tokens", exact=True).click()
    page.get_by_role("link", name="Issue token", exact=True).click()
    user = User.objects.get(username="demo_data_manager")
    pick(field(page, "Staff account"), label=staff_label(user))
    field(page, "Label").fill("Inventory monitor")
    field(page, "End date").fill((timezone.localdate() + timedelta(days=2)).isoformat())
    field(page, "Your password").fill(demo.password)
    page.get_by_role("button", name="Issue token", exact=True).click()
    secret = page.locator("#api-token-secret")
    expect(secret).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    headers = {"Authorization": f"Bearer {secret.inner_text()}"}
    page.locator("main .btn-primary").click()
    expect(secret).to_have_count(0)
    sign_out(page, who=r"^(Demo |Account$)")

    url = reverse("api-study-visits", args=[Study.objects.get(code="AURORA-01").pk])
    response = page.request.get(url, headers=headers)
    assert response.ok
    containers = [c for v in response.json()["visits"] for c in v["containers"]]
    stored = next(c for c in containers if c["barcode"] == "AUR-001-B")
    assert stored["storage"] == {"unit": "FZ-01", "box": "BOX-2", "row": 1, "column": 1}
    assert all(c["barcode"] != "AUR-001-A-01" for c in containers)
    read = AccessRecord.objects.get(request_ref=response.headers["x-request-id"])
    assert read.account == user and read.api_token_label == "Inventory monitor"

    sign_in_as("data_manager")
    page.goto(reverse("account-api-tokens"))
    row = page.get_by_role("row").filter(has_text="Inventory monitor")
    expect(row).not_to_contain_text("Never")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    row.get_by_role("button", name=re.compile("^Revoke")).click()
    page.get_by_role("dialog").get_by_role("button", name="Revoke", exact=True).click()
    expect(row).to_contain_text("Revoked")
    assert page.request.get(url, headers=headers).status == 401
