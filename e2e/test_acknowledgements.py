"""Walk the review queue from a sponsor CSV back to the unchanged delivered file."""

from hashlib import sha256

from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import expect
from test_transfers import check_help

from transfers.models import Acknowledgement, State, Transfer


def check_widths(page, view):
    for width in (360, 430) if view.phone else (1280, 1440):
        page.set_viewport_size({**view.viewport, "width": width})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        overflow = page.locator(".vr-table-wrap").evaluate_all(
            """tables => tables.filter(el => el.scrollWidth > el.clientWidth + 1)
                .map(el => el.querySelector('table').getAttribute('aria-labelledby'))"""
        )
        assert not overflow, (width, overflow)
    page.set_viewport_size(view.viewport)


def test_compare_follow_up_and_review(page, sign_in_as, view):
    sign_in_as("supervisor" if view.phone else "data_manager")
    batch = Transfer.objects.with_state().get(state=State.SENT)
    frozen = batch.rows.first()
    release = frozen.cells["release"]
    path = reverse("transfer-detail", args=[batch.pk])
    page.goto(path)
    check_help(page, "detail")
    check_widths(page, view)
    page.get_by_role("link", name="Compare acknowledgement").press("Enter")
    dialog = page.locator("#vr-form-dialog")
    check_help(page, "compare", dialog=True)
    upload = dialog.locator('input[type="file"]')
    submit = dialog.get_by_role("button", name="Compare acknowledgement", exact=True)
    private = "990110019999"
    header = "transfer,release,status\n"
    upload.set_input_files(
        {
            "name": "example.csv",
            "mimeType": "text/csv",
            "buffer": f"{header}TR-999999,{release},accepted\n".encode(),
        }
    )
    submit.click()
    expect(dialog).to_contain_text("must name the selected transfer")
    expect(dialog).not_to_contain_text("TR-999999")
    assert not Acknowledgement.objects.exists()
    content = (
        header
        + f"{batch},{release},accepted\n{batch},{private},rejected\n"
        + f"{batch},{release},rejected\n" * 15
    ).encode()
    upload.set_input_files({"name": "reply.csv", "mimeType": "text/csv", "buffer": content})
    submit.click()
    expect(page.get_by_text("Conflicting duplicate", exact=True)).to_be_visible()
    expect(page.get_by_text("Unknown release", exact=True)).to_be_visible()
    expect(page.get_by_text(sha256(content).hexdigest(), exact=True)).to_be_visible()
    expect(page.get_by_role("main")).not_to_contain_text(private)
    expect(page.get_by_role("main")).not_to_contain_text("reply.csv")
    check_help(page, "acknowledgement")
    check_widths(page, view)
    comparison = Acknowledgement.objects.get()
    page.get_by_role("link", name=f"Release {release}", exact=True).click()
    expect(page.locator(f"#transfer-row-{frozen.pk}")).to_be_visible()
    expect(page.get_by_role("link", name="Record response", exact=True).first).to_be_visible()
    page.goto(reverse("transfer-list"))
    check_help(page, "list")
    if view.phone:
        page.get_by_role("link", name="Acknowledgements to review", exact=True).click()
    else:
        pick(field(page, "Queue"), label="Acknowledgements to review")
        page.get_by_role("button", name="Apply", exact=True).click()
    expect(page.get_by_role("link", name="AURORA-01")).to_have_count(0)
    check_widths(page, view)
    page.get_by_role("link", name="Review findings").click()
    check_help(page, "study")
    check_widths(page, view)
    if view.phone:
        status = page.locator('[aria-labelledby="transfers-heading"] tbody .vr-status').first
        assert status.bounding_box()["height"] <= 44
    page.get_by_role("link", name="Review findings", exact=True).click()
    page.get_by_role("link", name=str(comparison), exact=True).click()
    page.get_by_role("link", name="Review acknowledgement", exact=True).first.press("Enter")
    check_help(page, "review", dialog=True)
    submit = dialog.get_by_role("button", name="Review acknowledgement", exact=True)
    submit.click()
    reason = field(dialog, "Review reason")
    expect(reason).to_be_focused()
    reason.fill("Clarified with sponsor")
    submit.press("Enter")
    expect(page.get_by_text("Clarified with sponsor", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Review acknowledgement")).to_have_count(0)
    assert batch.events.get().action == State.SENT
    page.goto(reverse("transfer-list", query={"queue": "acknowledgements"}))
    expect(page.get_by_text("No studies match these filters", exact=True)).to_be_visible()
    assert page.console_errors == []
