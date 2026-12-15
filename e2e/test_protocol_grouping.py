"""Use grouped schedule actions from the keyboard, including a narrow touch layout."""

import re
import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, native_select, pick, sign_in
from playwright.sync_api import expect

from results.tests.factories import make_grouped_visit
from studies import protocols
from studies.tests.factories import make_visit


@pytest.mark.django_db(transaction=True)
def test_grouped_test_controls_and_the_frozen_visit(page, view):
    password = secrets.token_urlsafe(24)
    manager = make_user("schedule_manager", password, "study_manager")
    old = make_grouped_visit(manager)
    scope = dict(actor=manager, study_id=old.participant.study_id)
    draft = protocols.amend_protocol(
        **scope, source_id=old.plan.protocol_id, label="Version 2", reason="Change group"
    )
    plan = draft.plans.get()
    long_code = "X" * 40
    matrix = "M" * 80
    for number, first in enumerate(plan.requirements.filter(container=None), 1):
        protocols.save_requirement(
            **scope,
            protocol_id=draft.pk,
            expected_revision=number,
            plan_id=plan.pk,
            requirement_id=first.pk,
            test_code=long_code if number == 1 else first.test_code,
            specimen_type=matrix,
            unit="AU",
            reason="Use the revised schedule",
        )

    sign_in(page, manager.username, password)
    page.goto(reverse("protocol-detail", args=[draft.pk]))
    dialog = page.locator("#vr-form-dialog")
    widths = [360, 430] if view.phone else [1280, 1366]

    def fits():
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".vr-table-wrap:visible, .modal-body:visible").evaluate_all(
            "els => els.every(el => el.scrollWidth <= el.clientWidth + 1)"
        )

    def open_actions(code):
        button = page.get_by_role("button", name=f"Actions for {code} in Baseline", exact=True)
        button.evaluate("el => el.scrollIntoView({block: 'center'})")
        button.press("ArrowDown")
        menu = page.locator("tbody .dropdown-menu.show")
        expect(menu).to_be_visible()
        assert menu.evaluate("""menu => {
            const box = menu.getBoundingClientRect();
            const visible = (x, y) => menu.contains(document.elementFromPoint(x, y));
            return box.left >= 0 && box.right <= innerWidth && box.top >= 0 &&
                box.bottom <= innerHeight &&
                visible(box.left + 12, box.top + 12) &&
                visible(box.right - 12, box.bottom - 12);
        }""")
        return menu

    def save(label):
        dialog.get_by_role("button", name=label, exact=True).press("Enter")
        expect(dialog).to_be_hidden()

    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        fits()
        menu = open_actions(long_code)
        expect(menu.get_by_role("button", name="Move test")).to_be_disabled()
        expect(menu.get_by_role("button", name="Remove")).to_be_disabled()
        add = menu.get_by_role("link", name="Add test")
        expect(add).to_be_focused()
        add.press("Enter")
        expect(field(dialog, "Test code")).to_be_focused()
        expect(field(dialog, "Specimen type")).to_be_disabled()
        expect(field(dialog, "Specimen type")).to_have_value(matrix)
        fits()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(add).to_be_focused()
        page.keyboard.press("Escape")
        expect(menu).to_be_hidden()

    open_actions(long_code).get_by_role("link", name="Add test").press("Enter")
    field(dialog, "Test code").fill("mx2")
    pick(field(dialog, "Result format"), value="coded")
    field(dialog, "Allowed codes").fill("007\nA-2")
    field(dialog, "Reason").fill("Add another code")
    dialog.get_by_role("button", name="Add test").press("Enter")
    expect(field(dialog, "Test code")).to_have_attribute("aria-invalid", "true")
    expect(field(dialog, "Test code")).to_be_focused()
    expect(field(dialog, "Allowed codes")).to_have_value("007\nA-2")
    expect(field(dialog, "Reason")).to_have_value("Add another code")
    field(dialog, "Test code").fill("MX5")
    save("Add test")
    expect(page.get_by_text("Test added to container", exact=True)).to_be_visible()
    added = plan.requirements.get(test_code="MX5")
    assert added.allowed_codes == ["007", "A-2"] and added.container.test_code == long_code

    for destination, count in [("Separate container", 3), (f"MX4 · {matrix}", 2)]:
        menu = open_actions("MX5")
        if count == 2:
            # After separation the same test owns a container and can add another test.
            expect(menu.get_by_role("link", name="Add test")).to_be_focused()
            page.keyboard.press("ArrowDown")
        move = menu.get_by_role("link", name="Move test")
        expect(move).to_be_focused()
        move.press("Enter")
        picker = field(dialog, "Destination container")
        expect(picker).to_be_focused()
        expect(native_select(picker)).to_have_value("")
        pick(picker, label=destination)
        fits()
        dialog.get_by_role("button", name="Move test").press("Enter")
        expect(field(dialog, "Reason")).to_be_focused()
        expect(dialog.locator(".ts-control > .item")).to_have_text(destination)
        field(dialog, "Reason").fill("Correct the schedule")
        save("Move test")
        expect(
            page.locator(".card-footer").filter(has_text=f"{count} expected containers")
        ).to_be_visible()
    added.refresh_from_db()
    assert added.container.test_code == "MX4"
    page.get_by_role("link", name="Publish protocol").first.press("Enter")
    field(dialog, "Reason").fill("Checked the test groups")
    save("Publish protocol")
    expect(page).to_have_url(reverse("study-detail", args=[draft.study_id]))

    new = make_visit(study=draft.study, site=old.participant.site)
    page.goto(reverse("visit-detail", args=[new.pk]))
    rows = page.locator("table tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text(re.compile(r"MX2 · Coded.*MX3 · Qualitative", re.S))
    expect(rows.last).to_contain_text("MX5 · Coded")
    for width in widths:
        page.set_viewport_size({**view.viewport, "width": width})
        fits()
    assert page.console_errors == []
