"""Shared form dialogs keep page context, input, keyboard access and real POST semantics."""

import io
import re

import pytest
from conftest import NARROW
from django.urls import reverse
from helpers import field, sign_out
from PIL import Image
from playwright.sync_api import Locator, Page, expect

from core.form_surfaces import FORM_SURFACES

pytestmark = pytest.mark.django_db(transaction=True)


def open_client_form(page: Page, sign_in_as) -> tuple[Locator, Locator, str]:
    sign_in_as("client_services")
    page.goto(reverse("clients:client-list"))
    origin = page.url
    trigger = page.get_by_role("link", name="New organization", exact=True).first
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_focused()
    return dialog, trigger, origin


def no_document_overflow(page: Page):
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
    ), "The dialog must not introduce horizontal document scrolling."


def test_first_edit_waits_for_slow_form_initialization_without_losing_input(page: Page, sign_in_as):
    """A delayed fragment must finish initializing before its first field accepts typing."""
    from clients.models import Client

    sign_in_as("client_services")
    page.goto(reverse("clients:client-list"))
    page.evaluate("htmx.config.defaultSettleDelay = 1000")
    page.get_by_role("link", name="New organization", exact=True).first.click()
    dialog = page.locator("#vr-form-dialog")
    code = field(dialog, "Account code")
    expect(code).to_be_disabled()
    # Start with a field other than the autofocus target. Late focus must not steal typing.
    code.fill("SLOW-1")
    expect(code).to_have_value("SLOW-1")
    expect(code).to_be_focused()
    field(dialog, "Organization name").fill("E2E slow dialog initialization")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    assert Client.objects.get(name="E2E slow dialog initialization").account_number == "SLOW-1"


def test_link_preserves_context_and_desktop_dialog_maximizes_restores_and_returns_focus(
    page: Page, sign_in_as
):
    dialog, trigger, origin = open_client_form(page, sign_in_as)
    expect(page).to_have_url(origin)
    frame = dialog.locator(".modal-content")
    normal = frame.bounding_box()
    viewport = page.viewport_size
    assert normal and viewport
    assert normal["x"] >= 23 and normal["y"] >= 23, normal
    assert normal["width"] <= viewport["width"] - 47, normal
    assert normal["height"] <= viewport["height"] - 47, normal
    no_document_overflow(page)

    maximize = dialog.locator("[data-vr-form-maximize]")
    maximize.click()
    expect(dialog.locator(".modal-dialog")).to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    full = frame.bounding_box()
    assert full
    assert full["x"] == pytest.approx(0, abs=1)
    assert full["y"] == pytest.approx(0, abs=1)
    assert full["width"] == pytest.approx(viewport["width"], abs=1)
    assert full["height"] == pytest.approx(viewport["height"], abs=1)
    maximize.click()
    expect(dialog.locator(".modal-dialog")).not_to_have_class(
        re.compile(r"(?:^|\s)modal-fullscreen(?:\s|$)")
    )
    restored = frame.bounding_box()
    assert restored
    assert restored["width"] == pytest.approx(normal["width"], abs=1)
    assert restored["x"] == pytest.approx(normal["x"], abs=1)

    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(origin)
    expect(trigger).to_be_focused()
    assert page.console_errors == []


def test_narrow_form_is_fullscreen_and_keeps_fields_and_actions_inside_viewport(
    page: Page, sign_in_as
):
    page.set_viewport_size(NARROW)
    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    frame = dialog.locator(".modal-content").bounding_box()
    assert frame
    assert frame["x"] == pytest.approx(0, abs=1)
    assert frame["y"] == pytest.approx(0, abs=1)
    assert frame["width"] == pytest.approx(NARROW["width"], abs=1)
    assert frame["height"] == pytest.approx(NARROW["height"], abs=1)
    no_document_overflow(page)
    field(dialog, "Internal notes").fill("Synthetic narrow-screen notes")
    save = dialog.get_by_role("button", name="Create organization", exact=True)
    save.scroll_into_view_if_needed()
    bounds = save.bounding_box()
    assert bounds and bounds["x"] >= 0
    assert bounds["x"] + bounds["width"] <= NARROW["width"] + 1
    assert bounds["y"] + bounds["height"] <= NARROW["height"] + 1
    expect(page).to_have_url(origin)
    assert page.console_errors == []


def test_dirty_dialog_keeps_edits_until_discard_is_explicit(page: Page, sign_in_as):
    from clients.models import Client

    dialog, trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E unsaved modal organization"
    field(dialog, "Organization name").fill(name)
    dialog.locator("[data-vr-form-close]").click()
    confirm = page.get_by_role("dialog", name="Discard unsaved changes?")
    keep = confirm.get_by_role("button", name="Keep editing", exact=True)
    expect(keep).to_be_focused()  # the safe choice takes the focus
    keep.click()
    expect(confirm).to_be_hidden()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(dialog).to_be_visible()

    page.keyboard.press("Escape")
    discard = confirm.get_by_role("button", name="Discard changes", exact=True)
    expect(discard).to_be_visible()
    discard.click()
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    trigger.click()
    expect(dialog).to_be_visible()
    expect(field(dialog, "Organization name")).to_have_value("")
    assert page.console_errors == []


def test_invalid_post_preserves_input_then_save_follows_server_redirect(page: Page, sign_in_as):
    from clients.models import Client

    dialog, _trigger, origin = open_client_form(page, sign_in_as)
    name = "E2E validated modal organization"
    field(dialog, "Organization name").fill(name)
    field(dialog, "Account code").fill("MODAL-1")
    field(dialog, "General email").fill("invalid-email")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    email = field(dialog, "General email")
    expect(email).to_have_attribute("aria-invalid", "true")
    expect(email).to_be_focused()
    expect(field(dialog, "Organization name")).to_have_value(name)
    expect(field(dialog, "Account code")).to_have_value("MODAL-1")
    expect(email).to_have_value("invalid-email")
    expect(page).to_have_url(origin)
    assert not Client.objects.filter(name=name).exists()

    email.fill("modal-organization@example.invalid")
    dialog.get_by_role("button", name="Create organization", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text(f"{name} added.", exact=True)).to_be_visible()
    client = Client.objects.get(name=name)
    expect(page).to_have_url(
        re.compile(re.escape(reverse("clients:client-detail", args=[client.pk])) + r"$")
    )
    assert client.email == "modal-organization@example.invalid"
    assert page.console_errors == []


def test_direct_form_url_opens_dialog_and_cancel_returns_to_its_list(page: Page, sign_in_as):
    sign_in_as("client_services")
    path = reverse("clients:client-create")
    page.goto(path)
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("New client organization")
    expect(field(dialog, "Organization name")).to_be_visible()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    dialog.get_by_role("link", name="Cancel", exact=True).click()
    expect(page).to_have_url(re.compile(re.escape(reverse("clients:client-list")) + r"$"))
    expect(
        page.get_by_role("heading", name="Client organizations", exact=True, level=1)
    ).to_be_visible()
    expect(dialog).to_be_hidden()
    assert page.console_errors == []


def test_dialog_blocks_background_focus_and_traps_keyboard_in_both_directions(
    page: Page, sign_in_as
):
    dialog, trigger, _origin = open_client_form(page, sign_in_as)
    # Check inertness and actual focus without coupling to the shell wrapper IDs.
    assert trigger.evaluate("el => Boolean(el.closest('[inert]'))")
    trigger.evaluate("el => el.focus()")
    expect(trigger).not_to_be_focused()
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )

    controls = dialog.locator(
        'a[href], button:not([disabled]), input:not([type="hidden"]):not([disabled]), '
        'select:not([disabled]), textarea:not([disabled]), [tabindex="0"]'
    ).filter(visible=True)
    last = controls.last
    last.focus()
    page.keyboard.press("Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(last).not_to_be_focused()
    first = controls.first
    first.focus()
    page.keyboard.press("Shift+Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)"), page.evaluate(
        "({tag: document.activeElement.tagName, id: document.activeElement.id})"
    )
    expect(first).not_to_be_focused()
    assert page.console_errors == []


def test_logo_upload_in_dialog_refuses_a_bad_file_and_keeps_the_dialog_open(page: Page, sign_in_as):
    from core.models import Lab

    sign_in_as("admin")
    page.goto(reverse("lab-profile"))
    origin = page.url
    seeded = Lab.objects.get().logo_id
    page.get_by_role("link", name="Replace logo", exact=True).click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    upload = dialog.locator("input[type=file]")
    upload.set_input_files({"name": "logo.png", "mimeType": "image/png", "buffer": b"not an image"})
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_contain_text("This file could not be read.")
    expect(dialog).to_be_visible()
    assert Lab.objects.get().logo_id == seeded

    buffer = io.BytesIO()
    Image.new("RGB", (300, 100), (20, 90, 140)).save(buffer, format="PNG")
    upload.set_input_files(
        {"name": "wide.png", "mimeType": "image/png", "buffer": buffer.getvalue()}
    )
    dialog.get_by_role("button", name="Replace logo", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.get_by_text("Logo saved.")).to_be_visible()
    expect(page).to_have_url(origin)
    assert Lab.objects.get().logo_id != seeded
    assert page.console_errors == []


def test_edit_dialog_from_the_record_page_reopens_on_error_and_saves_with_a_reason(
    page: Page, sign_in_as
):
    from clients.models import Client

    sign_in_as("client_services")
    client = Client.objects.get(name="Example Dermatology Associates")
    path = reverse("clients:client-detail", args=[client.pk])
    page.goto(path)
    trigger = page.get_by_role("link", name="Edit organization", exact=True)
    trigger.click()
    dialog = page.locator("#vr-form-dialog")
    expect(dialog).to_be_visible()
    expect(dialog.locator("#vr-form-title")).to_have_text("Edit Example Dermatology Associates")
    field(dialog, "Main phone").fill("555-0199")
    # A change needs its reason; the refused save reopens the dialog with the same input.
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    reason = field(dialog, "Reason for change")
    expect(reason).to_have_attribute("aria-invalid", "true")
    expect(reason).to_be_focused()
    expect(field(dialog, "Main phone")).to_have_value("555-0199")
    client.refresh_from_db()
    assert client.phone != "555-0199"

    reason.fill("Synthetic phone change confirmed with the clinic.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(page.get_by_text("Changes recorded with their reason.", exact=True)).to_be_visible()
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(re.compile(re.escape(path) + r"$"))
    expect(page.get_by_role("main")).to_contain_text("555-0199")
    client.refresh_from_db()
    assert client.phone == "555-0199"
    assert page.console_errors == []


def test_instrument_check_opens_as_a_page_from_the_keyboard(page: Page, sign_in_as):
    sign_in_as("analyst")
    page.goto(reverse("instrument-list"))
    check = page.get_by_role("link", name="Check instrument file", exact=True)
    check.focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(re.escape(reverse("instrument-check")) + r"$"))
    expect(page.get_by_role("heading", name="Check instrument file", level=1)).to_be_visible()
    expect(page.locator("#vr-form-dialog")).to_be_hidden()
    assert page.console_errors == []


def test_edc_receipt_dialog_opens_from_transfer_and_returns_keyboard_focus(page: Page, sign_in_as):
    from studies.models import Study
    from transfers.models import State
    from transfers.selectors import batches_for

    orbit = Study.objects.get(code="ORBIT-02")
    sent = batches_for(orbit).get(state=State.SENT)
    sign_in_as("data_manager")
    page.goto(reverse("transfer-detail", args=[sent.pk]))
    origin = page.url
    trigger = page.get_by_role("link", name="Compare EDC receipt", exact=True)
    trigger.focus()
    page.keyboard.press("Enter")

    dialog = page.get_by_role("dialog", name="Compare EDC receipt")
    expect(dialog).to_be_visible()
    expect(page).to_have_url(origin)
    expect(dialog.locator(".modal-dialog")).to_have_class(re.compile(r"\bmodal-lg\b"))
    expect(field(dialog, "EDC receipt CSV")).to_be_focused()
    page.keyboard.press("Tab")
    assert dialog.evaluate("el => el.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page).to_have_url(origin)
    expect(trigger).to_be_focused()
    assert page.console_errors == []


def _research_dialog_paths():
    """Use the real demo records at the stages where each form is available."""
    from decimal import Decimal

    from django.contrib.auth.models import Permission
    from django.utils import timezone

    from accounts.models import User
    from accounts.roles import MASKING_CAPABILITY
    from kits import shipments
    from kits.definitions import create_definition
    from kits.models import KitDefinition, Lot, Material
    from results.models import Result
    from results.services import decide_request
    from specimens.models import Discrepancy, RetainedShipment, Specimen, StorageBox, StorageUnit
    from studies import masking
    from studies.models import SiteTestDecision, Study, Visit
    from studies.protocols import save_requirement
    from transfers.models import State
    from transfers.selectors import batches_for, preview
    from transfers.services import compare_acknowledgement, prepare

    aurora = Study.objects.get(code="AURORA-01")
    orbit = Study.objects.get(code="ORBIT-02")
    draft = orbit.protocols.get(published_at__isnull=True)
    plan = draft.plans.get(day=1)
    pending = Visit.objects.get(participant__study=orbit, shipment__isnull=True)
    in_transit = Specimen.objects.get(barcode="AUR-010-A")
    accepted = Specimen.objects.get(barcode="AUR-007-A")
    review = Specimen.objects.get(barcode="AUR-004-B")
    pending_entry = accepted.test_requests.get()
    closed = Specimen.objects.get(barcode="AUR-007-B").test_requests.get()
    question = Discrepancy.objects.get(
        specimen__barcode="AUR-006-A", answered_at__isnull=True, resolved_at__isnull=True
    )
    # ORBIT has a sent file awaiting a response. Reissue the returned AURORA file
    # so handoff and void both have a prepared transfer to act on.
    sent = batches_for(orbit).get(state=State.SENT)
    manager = User.objects.get(username="demo_data_manager")
    supervisor = User.objects.get(username="demo_supervisor")
    decide_request(
        actor=supervisor,
        request_id=closed.pk,
        expected_revision=0,
        expected_sequence=0,
        action="close",
        reason="No result available for this test",
    )
    first = plan.requirements.get(test_code="MX1")
    additional = save_requirement(
        actor=supervisor,
        study_id=orbit.pk,
        protocol_id=draft.pk,
        expected_revision=draft.revision,
        plan_id=plan.pk,
        container_id=first.pk,
        test_code="MX3",
        unit="AU",
        reason="Check the shared container",
    )
    supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))
    decision = dict(actor=supervisor, study_id=orbit.pk, intent="grant", user_id=manager.pk)
    masking.decide(
        **decision, token=masking.confirmation_token(**decision), reason="Review file access"
    )
    prepared = prepare(actor=manager, study_id=aurora.pk, token=preview(manager, aurora).token)
    comparison, _ = compare_acknowledgement(
        actor=manager,
        study_id=orbit.pk,
        transfer_id=sent.pk,
        content=f"transfer,release,status\n{sent},{sent.rows.first().cells['release']},rejected\n".encode(),
    )
    portal_user = User.objects.get(username="demo_client")
    follow_up = aurora.protocols.get(number=1).plans.get(day=2)
    tube = Material.objects.get(code="KM-01")
    kit = create_definition(
        supervisor,
        follow_up,
        code="FOLLOW",
        agreement="EX-1",
        reason="Review the follow-up kit",
        containers={item.pk: (tube, Decimal(1)) for item in follow_up.requirements.all()},
    )
    link = aurora.study_sites.get(code="S01")
    ready = shipments.available_kits(supervisor).filter(batch__definition__study=aurora)
    pending_box, damaged_box = [
        shipments.dispatch(
            supervisor,
            link,
            kits=[item],
            reference=item.code,
            dispatched_at=timezone.now(),
            expected_address=shipments.address(link.site),
        )
        for item in ready[:2]
    ]
    damaged = damaged_box.items.get()
    shipments.confirm(
        portal_user,
        damaged_box,
        received_on=timezone.localdate(),
        outcomes={damaged.pk: ("damaged", "Broken seal")},
    )
    from kits import resupply

    baseline = KitDefinition.objects.get(code="AUR-BASE", version=2)
    order = resupply.request_kits(
        portal_user, link, baseline, quantity=1, needed_by=timezone.localdate(), note=""
    )
    resupply.accept(supervisor, order)
    from portalresearch.withdrawals import report_withdrawal
    from specimens.disposition import approve_instruction, record_instruction

    notice = report_withdrawal(
        actor=portal_user,
        visit_id=question.specimen.visit_id,
        participant_code=question.specimen.visit.participant.code,
        withdrawn_on=timezone.localdate(),
    )
    instruction = record_instruction(
        actor=User.objects.get(username="demo_study_manager"),
        study_id=orbit.pk,
        source="sponsor",
        reference="INS-6",
        action="destroy",
    )
    approve_instruction(actor=supervisor, instruction_id=instruction.pk)
    shipment = RetainedShipment.objects.get(
        instruction__study=aurora, instruction__reference="SHIP-01"
    )
    staff_targets = {
        "retained-pack": [aurora.pk, shipment.instruction_id],
        "retained-cancel": [aurora.pk, shipment.pk],
        "retained-dispatch": [aurora.pk, shipment.pk],
        "retained-receipt": [aurora.pk, shipment.pk],
        "retained-resolve": [aurora.pk, shipment.pk],
        "retention-record": [orbit.pk],
        "instruction-record": [orbit.pk],
        "instruct-withdrawal": [aurora.pk, notice.pk],
        "decline-withdrawal": [aurora.pk, notice.pk],
        "disposition-execute": [orbit.pk, instruction.items.first().pk],
        "kit-minimum": [link.pk, baseline.pk],
        "kit-fulfil": [order.pk],
        "kit-decline": [order.pk],
        "kit-send": [],
        "kit-resolve": [damaged.pk],
        "kit-assemble": [KitDefinition.objects.get(code="AUR-BASE", version=2).pk],
        "kit-definition-create": [follow_up.pk],
        "kit-component-add": [kit.pk],
        "kit-definition-approve": [kit.pk],
        "kit-definition-retire": [kit.pk],
        "study-site-results-show": [
            orbit.pk,
            orbit.current_protocol().plans.get(day=1).requirements.get(test_code="MX1").pk,
        ],
        "study-site-results-hide": [aurora.pk, SiteTestDecision.objects.get(study=aurora).pk],
        "study-site-results-add": [orbit.pk, orbit.study_sites.get().pk, portal_user.pk],
        "study-site-results-remove": [
            aurora.pk,
            aurora.study_sites.get(code="S01").pk,
            portal_user.pk,
        ],
        "study-create": [],
        "study-enable-lab-kits": [orbit.pk],
        "study-alert-limit-record": [aurora.pk, accepted.requirement_id],
        "study-alert-limit-correct": [aurora.pk, aurora.alert_limits.get(replacement=None).pk],
        "alert-record": [Result.objects.get(is_alert=True).pk],
        "study-range-record": [aurora.pk, accepted.requirement_id],
        "study-range-correct": [aurora.pk, aurora.reference_ranges.get(replacement=None).pk],
        "study-site-add": [orbit.pk],
        "study-site-change": [orbit.study_sites.get().pk],
        "study-member-add": [orbit.pk],
        "study-member-change": [orbit.members.get(user__username="demo_analyst").pk],
        "study-masking-protect": [
            orbit.pk,
            orbit.current_protocol().plans.get(day=1).requirements.get(test_code="MX1").pk,
        ],
        "study-masking-grant": [orbit.pk, User.objects.get(username="demo_analyst").pk],
        "study-masking-revoke": [orbit.pk, manager.pk],
        "protocol-amend": [aurora.current_protocol().pk],
        "protocol-edit": [draft.pk],
        "protocol-publish": [draft.pk],
        "plan-add": [draft.pk],
        "plan-edit": [plan.pk],
        "plan-remove": [plan.pk],
        "requirement-add": [plan.pk],
        "requirement-test-add": [first.pk],
        "requirement-edit": [plan.requirements.get(test_code="MX1").pk],
        "requirement-move": [additional.pk],
        "requirement-remove": [plan.requirements.get(test_code="MX2").pk],
        "participant-create": [orbit.pk],
        "visit-create": [pending.participant_id],
        "visit-status": [pending.pk],
        "specimen-dispatch": [pending.pk],
        "specimen-correct-arrival": [accepted.pk],
        "specimen-receive": [in_transit.pk],
        "specimen-missing": [in_transit.pk],
        "specimen-unexpected": [in_transit.visit_id],
        "specimen-aliquot": [accepted.pk],
        "specimen-custody": [accepted.pk],
        "specimen-store": [accepted.pk],
        "specimen-take-out": [Specimen.objects.get(barcode="AUR-001-B").pk],
        "kit-material-create": [],
        "kit-material-correct": [Material.objects.get(code="KM-01").pk],
        "kit-lot-receive": [Material.objects.get(code="KM-01").pk],
        "kit-lot-correct": [Lot.objects.get(number="KT-101").pk],
        "kit-stock-adjust": [Lot.objects.get(number="KT-101").pk],
        "kit-status-change": [Lot.objects.get(number="KT-101").pk],
        "storage-unit-create": [],
        "storage-unit-retire": [StorageUnit.objects.get(code="RF-01").pk],
        "storage-box-create": [StorageUnit.objects.get(code="FZ-01").pk],
        "storage-box-retire": [StorageBox.objects.get(code="BOX-1").pk],
        "discrepancy-assign": [question.pk],
        "discrepancy-resolve": [question.pk],
        "result-entry": [accepted.pk],
        "result-review": [review.pk],
        "result-request-entry": [pending_entry.pk],
        "result-request-repeat": [review.test_requests.get().pk],
        "result-request-review": [review.test_requests.get().pk],
        "result-request-close": [pending_entry.pk],
        "result-request-reopen": [closed.pk],
        "transfer-specification": [orbit.pk],
        "transfer-handoff": [prepared.pk],
        "transfer-response": [sent.pk],
        "transfer-compare": [sent.pk],
        "transfer-edc-compare": [sent.pk],
        "transfer-review": [sent.pk, comparison.pk],
        "transfer-void": [prepared.pk],
        # Check normal handoff first. Prior delivery needs a superseded preparation.
        "transfer-prior-delivery": [prepared.pk],
    }
    portal_paths = {
        "portal-withdrawal": reverse("portal-withdrawal", args=[pending.pk]),
        "portal-kit-request": reverse("portal-kit-request", args=[link.pk, baseline.pk]),
        "portal-kit-discard": reverse("portal-kit-discard", args=[link.pk, baseline.pk]),
        "portal-kit-confirm": reverse("portal-kit-confirm", args=[pending_box.pk]),
        "portal-dispatch": reverse("portal-dispatch", args=[pending.pk]),
        "portal-answer": reverse("portal-answer", args=[question.pk]),
    }
    staff_paths = {name: reverse(name, args=args) for name, args in staff_targets.items()}
    return staff_paths, portal_paths, prepared, shipment


def _advance_shipment(shipment, name):
    """Open the receipt and follow-up dialogs only after the preceding action."""
    from django.utils import timezone

    from specimens import outbound

    target = dict(
        actor=shipment.packed_by, study_id=shipment.instruction.study_id, shipment_id=shipment.pk
    )
    if name == "retained-receipt":
        outbound.dispatch(**target, courier_reference="REF-17", occurred_at=timezone.now())
    elif name == "retained-resolve":
        outbound.receive(**target, reference="REPLY-17", missing=["AUR-002-A"], damaged=[])


def _amend_prepared_result(batch):
    """An amendment awaiting review prevents normal handoff of the frozen file."""
    from accounts.models import User
    from results.models import Quality
    from results.services import submit_result

    result = batch.rows.select_related("result").get(ordinal=1).result
    submit_result(
        actor=User.objects.get(username="demo_analyst"),
        specimen_id=result.specimen_id,
        expected_revision=result.revision,
        value="6.401",
        qc=Quality.PASS,
        reason="Correction under review",
    )


def test_every_form_surface_opens_as_a_dialog_and_cancel_leaves_it(page: Page, sign_in_as, demo):
    from accounts.models import User
    from clients.models import Client, ClientContact
    from core.announcements import save_announcement
    from core.models import Announcement, LabCertificate

    client = Client.objects.get(name="Example Dermatology Associates")
    contact = ClientContact.objects.filter(client=client).first()
    announcement, _changed = save_announcement(
        actor=User.objects.get(username="demo_admin"),
        instance=Announcement(title="E2E surface notice", body="Synthetic.", show_to_staff=True),
    )
    certificate = LabCertificate.objects.first()
    site = client.sites.first()
    portal_account = User.objects.get(username="demo_client")
    platform_paths = {
        "clients:client-create": reverse("clients:client-create"),
        "clients:client-edit": reverse("clients:client-edit", args=[client.pk]),
        "clients:contact-create": reverse("clients:contact-create", args=[client.pk]),
        "clients:contact-edit": reverse("clients:contact-edit", args=[client.pk, contact.pk]),
        "clients:site-create": reverse("clients:site-create", args=[client.pk]),
        "clients:site-edit": reverse("clients:site-edit", args=[client.pk, site.pk]),
        "clients:portal-access-edit": reverse(
            "clients:portal-access-edit", args=[client.pk, portal_account.pk]
        ),
        "announcement-create": reverse("announcement-create"),
        "announcement-edit": reverse("announcement-edit", args=[announcement.pk]),
        "lab-profile-edit": reverse("lab-profile-edit"),
        "lab-logo-edit": reverse("lab-logo-edit"),
        "lab-certificate-create": reverse("lab-certificate-create"),
        "lab-certificate-edit": reverse("lab-certificate-edit", args=[certificate.pk]),
        "lab-contact-edit": reverse("lab-contact-edit", args=["privacy"]),
        "session-limits-edit": reverse("session-limits-edit", args=["portal"]),
        "second-factor-edit": reverse("second-factor-edit"),
        "reveal-confirmation-edit": reverse("reveal-confirmation-edit"),
        "release-signing-edit": reverse("release-signing-edit"),
    }
    research_paths, portal_paths, prepared, shipment = _research_dialog_paths()
    paths = platform_paths | research_paths | portal_paths
    assert set(paths) == set(FORM_SURFACES), "A form route was added or removed: update this test."
    dialog = page.locator("#vr-form-dialog")
    for role, forms in (
        ("admin", platform_paths),
        ("supervisor", research_paths),
        ("client", portal_paths),
    ):
        sign_in_as(role)
        for name, path in forms.items():
            if name in ("retained-receipt", "retained-resolve"):
                _advance_shipment(shipment, name)
            if name == "transfer-prior-delivery":
                _amend_prepared_result(prepared)
            page.goto(path)
            expect(dialog, name).to_be_visible()
            expect(dialog.get_by_role("heading", level=1), name).to_have_count(1)
            dialog.get_by_role("link", name="Cancel", exact=True).click()
            expect(dialog, name).to_be_hidden()
            expect(page, name).not_to_have_url(re.compile(re.escape(path) + r"$"))
        sign_out(page)
    assert page.console_errors == []
