"""A data manager reissues a returned file and records the sponsor's external response."""

import csv
import io
from datetime import timedelta
from hashlib import sha256

from django.urls import reverse
from django.utils import timezone
from helpers import field, pick
from playwright.sync_api import expect

from accounts.models import User
from results.services import submit_result
from transfers.models import Transfer


def check_help(page, topic, *, dialog=False):
    root = page.locator("#vr-form-dialog" if dialog else ".vr-topbar")
    root.locator("[data-vr-documentation-toggle]").click()
    drawer = page.locator("#vr-documentation")
    expect(drawer.locator("[data-vr-documentation-id]")).to_have_attribute(
        "data-vr-documentation-id", f"transfers-{topic}"
    )
    drawer.get_by_role("button", name="Close documentation").click()
    expect(drawer).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_reissue_and_accept_sponsor_file(page, sign_in_as, demo, view):
    sign_in_as("data_manager")
    page.goto(reverse("transfer-list", query={"queue": "ready"}))
    check_help(page, "list")
    page.get_by_role("link", name="AURORA-01", exact=True).click()
    expect(page.get_by_role("heading", name="Released results")).to_be_visible()
    check_help(page, "study")
    page.get_by_role("button", name="Prepare transfer", exact=True).first.click()
    expect(page.get_by_role("heading", name="Frozen results")).to_be_visible()
    check_help(page, "detail")
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download CSV", exact=True).first.click()
    file = pending.value
    content = file.path().read_bytes()
    rows = list(csv.DictReader(io.StringIO(content.decode())))
    assert len(rows) == 6 and all(row["STUDY"] == "AURORA-01" for row in rows)
    assert all(row["ASSAY"] and row["CHANGE"] == "REISSUE" for row in rows)
    repeated = [row for row in rows if row["REPEAT_COUNT"] != "0"]
    assert [(row["SPECIMEN"], row["RESULT"], row["REPEAT_COUNT"]) for row in repeated] == [
        ("AUR-002-A", "4.16", "1")
    ]
    assert all(row["RESULT"] != "4.20" for row in rows)
    assert {"low", "within", "high"} <= {row["RANGE_INDICATOR"] for row in rows}
    assert any(row["RANGE_LOWER"] and row["RANGE_UPPER"] for row in rows)
    assert {row["SPECIMEN"] for row in rows if row["SPECIMEN_CONDITION"] == "haemolysed"} == {
        "AUR-001-A"
    }
    assert all(row["PRIOR_BATCH"] and row["PRIOR_RELEASE"] == row["RELEASE"] for row in rows)
    assert any(row["COLLECTED_AT"].endswith("Z") for row in rows)
    expect(page.get_by_text(sha256(content).hexdigest(), exact=True)).to_be_visible()
    dialog = page.locator("#vr-form-dialog")
    page.get_by_role("link", name="Record handoff", exact=True).first.click()
    check_help(page, "handoff", dialog=True)
    expect(dialog.get_by_text(file.suggested_filename, exact=True)).to_be_visible()
    field(dialog, "Delivery reference").fill("EX-SENT-01")
    expect(dialog).to_contain_text(sha256(content).hexdigest())
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record handoff").click()
    page.get_by_role("link", name="Record response", exact=True).first.click()
    check_help(page, "response", dialog=True)
    pick(field(dialog, "Sponsor decision"), label="Accepted")
    field(dialog, "Response reference").fill("EX-ACCEPTED-01")
    dialog.get_by_role("button", name="Record response").click()
    expect(page.get_by_text("This file is the accepted archive.", exact=False)).to_be_visible()
    expect(page.get_by_text("Signed facts match", exact=False)).to_be_visible()
    expect(page.get_by_text("EX-ACCEPTED-01")).to_be_visible()
    with page.expect_download() as historical:
        page.get_by_role("link", name="Download archive CSV", exact=True).first.click()
    assert historical.value.path().read_bytes() == content
    assert page.console_errors == []


def test_revise_layout_and_void_unsent_file(page, sign_in_as):
    sign_in_as("data_manager")
    page.goto(reverse("transfer-list"))
    page.get_by_role("link", name="AURORA-01", exact=True).click()
    page.get_by_role("link", name="Revise specification", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    check_help(page, "specification", dialog=True)
    field(dialog, "Collected at (UTC)").fill("ACTUAL_UTC")
    field(dialog, "Range lower limit").fill("")
    field(dialog, "Range upper limit").fill("")
    field(dialog, "Range indicator").fill("FLAG")
    field(dialog, "Specimen condition").fill("")
    field(dialog, "Repeat count").fill("")
    field(dialog, "Reason for this version").fill("Update collection heading and use flag only")
    dialog.get_by_role("button", name="Save specification").click()
    expect(page.get_by_text("Specification saved.", exact=False)).to_be_visible()
    page.get_by_role("button", name="Prepare transfer", exact=True).first.click()
    with page.expect_download() as pending:
        page.get_by_role("link", name="Download CSV", exact=True).first.click()
    header = next(csv.reader(io.StringIO(pending.value.path().read_text())))
    assert "SPECIMEN_CONDITION" not in header and "REPEAT_COUNT" not in header
    assert header[-1] == "FLAG" and "RANGE_LOWER" not in header and "RANGE_UPPER" not in header
    page.get_by_role("link", name="Void transfer", exact=True).first.click()
    check_help(page, "void", dialog=True)
    field(dialog, "Reason").fill("Withdraw unsent example file")
    dialog.get_by_role("button", name="Void transfer").click()
    expect(page.get_by_text("Withdraw unsent example file")).to_be_visible()
    expect(page.get_by_role("link", name="Download CSV")).to_have_count(0)
    assert page.console_errors == []


def test_supervisor_reconciles_prior_delivery_and_finds_changed_file(
    page, sign_in_as, demo, monkeypatch
):
    sign_in_as("supervisor")
    page.goto(reverse("transfer-list"))
    page.get_by_role("link", name="AURORA-01", exact=True).click()
    page.get_by_role("button", name="Prepare transfer", exact=True).first.click()
    expect(page.get_by_role("heading", name="Frozen results")).to_be_visible()
    with page.expect_download() as delivery:
        page.get_by_role("link", name="Download CSV", exact=True).first.click()
    batch = Transfer.objects.first()
    assert delivery.value.suggested_filename == f"{batch}.csv"
    # An external delivery may occur after an amendment has blocked the file.
    # A supervisor enters the evidence without authorizing another download.
    amended = batch.prepared_at + timedelta(minutes=1)
    monkeypatch.setattr(timezone, "now", lambda: amended)
    row = batch.rows.select_related("result").first()
    submit_result(
        actor=User.objects.get(username="demo_analyst"),
        specimen_id=row.result.specimen_id,
        value="6.401",
        qc="pass",
        expected_revision=row.result.revision,
        reason="Review amendment",
    )
    delivered = amended + timedelta(minutes=1)
    monkeypatch.setattr(timezone, "now", lambda: delivered + timedelta(minutes=1))
    page.reload()
    expect(page.get_by_text("Do not send", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Download CSV", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Record handoff", exact=True)).to_have_count(0)
    page.get_by_role("link", name="Record prior delivery", exact=True).first.click()
    check_help(page, "prior-delivery", dialog=True)
    dialog = page.locator("#vr-form-dialog")
    expect(dialog.get_by_text("Do not send", exact=True)).to_be_visible()
    field(dialog, "Delivery time").fill(timezone.localtime(delivered).strftime("%Y-%m-%dT%H:%M:%S"))
    field(dialog, "Delivery reference").fill("EXTERNAL-DELIVERY-01")
    field(dialog, "Reason").fill("Confirmation delayed")
    dialog.get_by_role(
        "checkbox", name="I confirm this exact file was already delivered to the sponsor"
    ).check()
    field(dialog, "Your password").fill(demo.password)
    dialog.get_by_role("button", name="Record prior delivery").click()
    expect(page.get_by_text("Prior delivery recorded", exact=True)).to_be_visible()
    expect(page.get_by_text("Delivered at", exact=False)).to_be_visible()
    expect(page.get_by_role("link", name="Record response", exact=True).first).to_be_visible()
    page.goto(reverse("transfer-list", query={"queue": "changed"}))
    expect(page.get_by_role("columnheader", name="Affected deliveries")).to_be_visible()
    page.get_by_role("link", name="AURORA-01", exact=True).click()
    page.get_by_role("link", name="Show affected transfers").click()
    page.get_by_role("link", name=str(batch), exact=True).last.click()
    expect(page.get_by_text("Release changed", exact=True)).to_be_visible()
    expect(page.get_by_text("6.401 AU")).to_have_count(0)
    assert page.console_errors == []
