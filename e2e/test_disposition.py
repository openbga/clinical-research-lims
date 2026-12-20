"""Carry a coded notice through independent approval to two vacant box positions."""

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, pick, sign_in, sign_out
from playwright.sync_api import expect

from results.selectors import released_results
from specimens.models import Specimen

pytestmark = pytest.mark.django_db(transaction=True)


def test_disposition(page, view, demo):
    item = Specimen.objects.get(barcode="ORB-011-B")
    study = item.visit.participant.study
    box = item.placement.box
    dialog = page.locator("#vr-form-dialog")
    main = page.get_by_role("main")

    sign_in(page, "demo_client", demo.password)
    page.goto(reverse("portal-visit", args=[item.visit_id]))
    page.get_by_role("link", name="Report consent withdrawal").press("Enter")
    field(dialog, "Participant code").fill("O-001")
    field(dialog, "Withdrawal date").fill(timezone.localdate().isoformat())
    field(dialog, "Withdrawal date").press("Tab")
    dialog.get_by_role("button", name="Report consent withdrawal").click()
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Awaiting laboratory review")
    sign_out(page, who=r"^(Demo |Account$)")

    sign_in(page, "demo_study_manager", demo.password)
    page.goto(reverse("study-detail", args=[study.pk]))
    page.get_by_role("link", name="Retention and disposition").click()
    expect(main).to_contain_text("RET-02")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("row").filter(has_text="O-001").get_by_role(
        "link", name="Record instruction"
    ).press("Enter")
    field(dialog, "Instruction reference").fill("WD-26")
    pick(field(dialog, "Action"), label="Destroy")
    dialog.get_by_role("button", name="Record instruction").click()
    expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Awaiting approval")
    instruction_url = page.url
    sign_out(page, who=r"^(Demo |Account$)")

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(instruction_url)
    supervisor = study.members.get(user__username="demo_supervisor").user
    before = set(released_results(supervisor, study).values_list("pk", flat=True))
    assert before
    expect(main).to_contain_text("0 / 2")
    page.get_by_role("button", name="Approve instruction").press("Enter")
    for suffix in ("A", "B"):
        page.get_by_role("link", name=f"Record disposition ORB-011-{suffix}").click()
        dialog.get_by_role("checkbox").check()
        dialog.get_by_role("button", name="Record disposition").click()
        expect(dialog).to_contain_text("Enter a witness or a destruction method.")
        field(dialog, "Witness code").fill("W-09")
        dialog.get_by_role("button", name="Record disposition").click()
        expect(dialog).to_be_hidden()
    expect(main).to_contain_text("Completed")
    expect(main).to_contain_text("2 / 2")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not box.placements.exists()
    assert set(released_results(supervisor, study).values_list("pk", flat=True)) == before
    page.get_by_role("link", name=item.barcode).click()
    expect(main).to_contain_text("Destroyed")
    expect(page.get_by_role("link", name="Store or move")).to_have_count(0)
    assert page.console_errors == []
