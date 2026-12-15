"""A study team changes formats, checks a mixed file and reviews two first entries."""

import secrets

import pytest
from django.urls import reverse
from helpers import field, make_user, pick, sign_in, sign_out
from playwright.sync_api import expect

from results.csv_entry import HEADER
from results.services import submit_result
from specimens.services import dispatch, receive
from specimens.tests.factories import arrival, manifest
from studies.protocols import amend_protocol
from studies.tests.factories import make_visit
from transfers.layout import DEFAULT_HEADERS
from transfers.services import save_specification


@pytest.mark.django_db(transaction=True)
def test_protocol_formats_and_independent_review(page, view):
    password = secrets.token_urlsafe(18)
    lead = make_user("lead", password, "supervisor")
    peer = make_user("peer", password, "supervisor")
    old = make_visit(lead, peer)
    study = old.participant.study
    draft = amend_protocol(
        actor=lead,
        study_id=study.pk,
        source_id=old.plan.protocol_id,
        label="Version 2",
        reason="Change the result formats",
    )
    dialog = page.locator("#vr-form-dialog")

    def fits():
        widths = (360, 430) if view.phone else (1280,)
        for width in widths:
            page.set_viewport_size({**view.viewport, "width": width})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert page.locator(".vr-table-wrap:visible").evaluate_all(
                "tables => tables.every(table => table.scrollWidth <= table.clientWidth + 1)"
            )
        page.set_viewport_size(view.viewport)

    def help_for(owner, key):
        owner.locator("[data-vr-documentation-toggle]").click()
        drawer = page.locator("#vr-documentation")
        expect(drawer.locator("[data-vr-documentation-id]")).to_have_attribute(
            "data-vr-documentation-id", key
        )
        drawer.get_by_role("button", name="Close documentation").click()
        expect(drawer).to_be_hidden()

    def open_form(label):
        page.get_by_role("link", name=label).first.press("Enter")
        expect(dialog).to_be_visible()

    def save(label):
        dialog.get_by_role("button", name=label, exact=True).press("Enter")
        expect(dialog).to_be_hidden()

    sign_in(page, lead.username, password)
    page.goto(reverse("protocol-detail", args=[draft.pk]))
    help_for(page.locator(".vr-topbar"), "studies-protocol-detail")
    open_form("MX1 in")
    help_for(dialog, "studies-requirement-form")
    pick(field(dialog, "Result format"), "coded")
    field(dialog, "Allowed codes").fill("007\nA-2\na-2")
    field(dialog, "Reason").fill("Use the agreed codes")
    dialog.get_by_role("button", name="Save changes").click()
    expect(field(dialog, "Unit")).to_be_focused()
    expect(field(dialog, "Allowed codes")).to_have_value("007\nA-2\na-2")
    field(dialog, "Unit").fill("")
    long_code = "W" * 36 + "0042"
    field(dialog, "Allowed codes").fill(f"007\nA-2\n010\n{long_code}")
    save("Save changes")
    expect(page.locator("table")).to_contain_text("007, A-2, 010")
    open_form("MX2 in")
    pick(field(dialog, "Result format"), "qualitative")
    field(dialog, "Unit").fill("")
    field(dialog, "Reason").fill("Record short observations")
    save("Save changes")
    expect(page.locator("table")).to_contain_text("Qualitative")
    fits()
    open_form("Publish protocol")
    help_for(dialog, "studies-protocol-publish")
    field(dialog, "Reason").fill("Checked the updated schedule")
    save("Publish protocol")
    expect(page).to_have_url(reverse("study-detail", args=[study.pk]))

    new = make_visit(study=study, site=old.participant.site)
    for visit, prefix in [(old, "OLD"), (new, "NEW")]:
        dispatch(actor=lead, **manifest(visit, prefix))
        for specimen in visit.specimens.all():
            receive(actor=lead, **arrival(specimen))
    page.goto(reverse("visit-detail", args=[new.pk]))
    expect(page.locator("table")).to_contain_text("Coded")
    help_for(page.locator(".vr-topbar"), "studies-visit-detail")
    fits()
    text = "Band  " + "X" * 94
    page.goto(reverse("result-import"))
    help_for(page.locator(".vr-topbar"), "results-import")
    pick(field(page, "Study"), label=study.code)
    data = f"OLD-0,MX1,AU,2.00,pass,\nNEW-0,MX1,,007,pass,\nNEW-1,MX2,,{text},pass,\n"
    page.locator('input[type="file"]').set_input_files(
        {"name": "example.csv", "mimeType": "text/csv", "buffer": HEADER + data.encode()}
    )
    page.get_by_role("button", name="Preview results").click()
    table = page.get_by_role("table", name="Proposed results")
    for value in ("2.00 AU", "007", text, "Coded", "Qualitative"):
        expect(table.get_by_text(value, exact=True)).to_be_visible()
    fits()
    # Cancel, then enter the same observations manually.
    page.get_by_role("link", name="Cancel", exact=True).click()
    expect(page.get_by_role("button", name="Preview results")).to_be_visible()
    cases = [("NEW-0", "007"), ("NEW-1", text)]
    for barcode, value in cases:
        page.goto(reverse("result-list"))
        if value == "007":
            help_for(page.locator(".vr-topbar"), "results-worklist")
        page.get_by_role("link", name=barcode, exact=True).click()
        if value == "007":
            help_for(page.locator(".vr-topbar"), "results-detail")
        open_form("Record result")
        pick(field(dialog, "Quality control"), "pass")
        if value == "007":
            help_for(dialog, "results-entry")
            pick(field(dialog, "Result value"), long_code)
            selected = dialog.locator(".ts-control > .item").filter(has_text=long_code)
            expect(selected).to_be_visible()
            for width in (360, 430) if view.phone else (1280,):
                page.set_viewport_size({**view.viewport, "width": width})
                assert selected.evaluate("""item => {
                    const box = item.closest('.ts-control').getBoundingClientRect();
                    const range = document.createRange();
                    range.selectNodeContents(item);
                    return [...range.getClientRects()].every(rect =>
                        rect.left >= box.left && rect.right <= box.right &&
                        rect.top >= box.top && rect.bottom <= box.bottom
                    );
                }""")
            page.set_viewport_size(view.viewport)
            pick(field(dialog, "Result value"), value)
        else:
            field(dialog, "Result value").fill("Band\nX")
            dialog.get_by_role("button", name="Save result").click()
            expect(field(dialog, "Result value")).to_be_focused()
            expect(field(dialog, "Result value")).to_have_value("Band\nX")
            field(dialog, "Result value").fill(value)
        save("Save result")
        expect(page.get_by_text(value, exact=True)).to_be_visible()
        fits()

    sign_out(page, who=r"^(E2E |Account$)")
    sign_in(page, peer.username, password)
    for barcode, value in cases:
        page.goto(reverse("result-list"))
        page.get_by_role("link", name=barcode, exact=True).click()
        open_form("Review result")
        expect(dialog.get_by_text(value, exact=True)).to_be_visible()
        if value == "007":
            help_for(dialog, "results-review")
        pick(field(dialog, "Decision"), "release")
        save("Record decision")
        expect(page.get_by_text("Result released.")).to_be_visible()
    save_specification(
        actor=peer,
        study_id=study.pk,
        expected_version=0,
        headers=DEFAULT_HEADERS,
        test_codes={"MX1": "EX01", "MX2": "EX02"},
        reason="Example agreement",
    )
    page.goto(reverse("transfer-study", args=[study.pk]))
    actual = page.get_by_role("table", name="Released results").locator(".vr-verbatim")
    expect(actual).to_have_count(2)
    assert actual.all_text_contents() == ["007", text]
    assert actual.last.evaluate("el => getComputedStyle(el).whiteSpace") == "break-spaces"
    assert actual.last.evaluate(
        "el => el.getBoundingClientRect().top > el.parentElement.getBoundingClientRect().top"
    )
    actual.last.scroll_into_view_if_needed()
    fits()
    # Even if the only change is a single space, the visible history must show it.
    specimen = new.specimens.get(barcode="NEW-1")
    amended = text.replace("  ", " ")
    submit_result(
        actor=lead,
        specimen_id=specimen.pk,
        expected_revision=1,
        value=amended,
        qc="pass",
        reason="Correct spacing",
    )
    page.goto(reverse("result-detail", args=[specimen.pk]))
    titles = page.locator(".vr-timeline-title .vr-verbatim")
    assert titles.all_inner_texts() == [
        f"Revision 1 · {text} · QC passed",
        f"Revision 2 · {amended} · QC passed",
    ]
    fits()
    assert page.console_errors == []
