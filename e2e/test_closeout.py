"""A laboratory supervisor follows a blocker, locks, reopens and confirms a fresh lock."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import expect

from studies.services import add_member
from studies.tests.factories import make_visit


def check_widths(page, view):
    for width in (360, 430) if view.phone else (1280, 1440):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not page.locator(".vr-table-wrap").evaluate_all(
            "tables => tables.some(el => el.scrollWidth > el.clientWidth + 1)"
        )
    page.set_viewport_size(view.viewport)


@pytest.mark.django_db(transaction=True)
def test_closeout_correction_and_relock(page, view):
    password = secrets.token_urlsafe(18)
    supervisor = make_user("study_supervisor", password, "supervisor")
    visit = make_visit(supervisor)
    study = visit.participant.study
    path = reverse("study-closeout", args=[study.pk])
    sign_in(page, supervisor.username, password)
    page.goto(reverse("study-detail", args=[study.pk]))
    page.get_by_role("link", name="Study closeout").press("Enter")
    expect(page.get_by_text("Work remaining", exact=True)).to_be_visible()
    check_widths(page, view)
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    drawer = page.locator("#vr-documentation")
    expect(drawer.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", "studies-closeout"
    )
    expect(drawer).to_contain_text("Assigned study managers")
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    page.get_by_role("link", name="Visits to reconcile").click()
    expect(page.locator("tbody tr")).to_have_count(1)
    page.get_by_role("link", name="Baseline").first.click()
    page.get_by_role("link", name="Change visit status").first.click()
    dialog = page.locator("#vr-form-dialog")
    pick(field(dialog, "Visit status"), value="cancelled")
    field(dialog, "Reason").fill("Confirmed cancellation")
    dialog.get_by_role("button", name="Change visit status").click()
    expect(page.get_by_role("link", name="Restore visit").first).to_be_visible()
    pending = page.context.new_page()
    pending.goto(reverse("visit-detail", args=[visit.pk]))
    pending.get_by_role("link", name="Restore visit").first.click()
    edit = pending.locator("#vr-form-dialog")
    original = "Unsaved  correction\nrequest"
    field(edit, "Reason").fill(original)
    page.goto(path)
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    check_widths(page, view)
    lock = page.get_by_role("main").get_by_role("button", name="Lock study", exact=True)
    lock.press("Enter")
    expect(dialog).to_be_visible()
    expect(field(dialog, "Reason")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(lock).to_be_focused()
    lock.press("Enter")
    confirm = dialog.get_by_role("button", name="Lock study", exact=True)
    confirm.click()
    expect(field(dialog, "Reason")).to_be_focused()
    colleague = make_user("second_reader", password, "reviewer")
    add_member(actor=supervisor, study_id=study.pk, user_id=colleague.pk)
    field(dialog, "Reason").fill("Original review")
    confirm.click()
    expect(page.get_by_text("Decision not saved")).to_be_visible()
    expect(page.get_by_text("Original review", exact=True)).to_be_visible()
    expect(lock).to_have_count(0)
    page.get_by_role("link", name="Review current checklist").click()
    lock.click()
    field(dialog, "Reason").fill("Reviewed all visits")
    confirm.press("Enter")
    expect(page.get_by_text("Reviewed all visits", exact=True)).to_be_visible()
    check_widths(page, view)
    edit.get_by_role("button", name="Restore visit").click()
    expect(edit.get_by_text("Changes not saved", exact=True)).to_be_visible()
    text = edit.locator(".vr-verbatim")
    expect(text).to_have_css("white-space", "break-spaces")
    assert text.inner_text() == original
    expect(edit.get_by_role("button", name="Restore visit")).to_have_count(0)
    edit.get_by_role("link", name="Cancel").click()
    pending.get_by_role("button", name="Discard changes", exact=True).click()
    expect(edit).to_be_hidden()
    pending.close()
    page.goto(reverse("visit-detail", args=[visit.pk]))
    expect(page.get_by_role("link", name="Restore visit")).to_have_count(0)
    expect(page.get_by_text("Study locked", exact=True)).to_be_visible()
    page.goto(path)
    page.get_by_role("button", name="Reopen study", exact=True).press("Enter")
    field(dialog, "Reason").fill("Review the cancellation")
    reopen = dialog.get_by_role("button", name="Reopen study", exact=True)
    reopen.click()
    expect(field(dialog, "Approval reference")).to_be_focused()
    expect(field(dialog, "Reason")).to_have_value("Review the cancellation")
    field(dialog, "Approval reference").fill("EX-APPROVED-51")
    reopen.click()
    expect(page.get_by_text("Approval reference · EX-APPROVED-51")).to_be_visible()
    page.goto(reverse("visit-detail", args=[visit.pk]))
    page.get_by_role("link", name="Restore visit").first.click()
    field(dialog, "Reason").fill("Site corrected the cancellation")
    dialog.get_by_role("button", name="Restore visit").click()
    expect(page.get_by_role("link", name="Change visit status").first).to_be_visible()
    page.goto(path)
    expect(lock).to_have_count(0)
    page.get_by_role("link", name="Visits to reconcile").click()
    page.get_by_role("link", name="Baseline").first.click()
    page.get_by_role("link", name="Change visit status").first.click()
    pick(field(dialog, "Visit status"), value="missed")
    field(dialog, "Reason").fill("Site confirmed the visit was missed")
    dialog.get_by_role("button", name="Change visit status").click()
    expect(page.get_by_role("link", name="Restore visit").first).to_be_visible()
    page.goto(path)
    lock.click()
    field(dialog, "Reason").fill("Confirmed after review")
    confirm.click()
    expect(page.get_by_text("Confirmed after review", exact=True)).to_be_visible()
    assert list(study.closeouts.values_list("locked", flat=True)) == [True, False, True]
    assert page.console_errors == []


def test_sign_demo_lock_and_reopening(page, sign_in_as, demo, view):
    from studies.models import Study

    sign_in_as("supervisor")
    study = Study.objects.get(code="ZENITH-03")
    page.goto(reverse("study-closeout", args=[study.pk]))
    expect(page.get_by_text("Ready to lock", exact=True)).to_be_visible()
    dialog = page.locator("#vr-form-dialog")
    for count, label in enumerate(("Lock study", "Reopen study"), 1):
        page.get_by_role("button", name=label, exact=True).press("Enter")
        if count == 2:
            field(dialog, "Approval reference").fill("EX-APPROVED-12")
        field(dialog, "Reason").fill("Synthetic decision")
        password = field(dialog, "Your password")
        expect(password).to_be_empty()
        password.fill(demo.password)
        dialog.get_by_role("button", name=label, exact=True).press("Enter")
        expect(
            page.locator(".vr-history-item").filter(has_text="Signed facts match")
        ).to_have_count(count)
        check_widths(page, view)
    assert page.console_errors == []
