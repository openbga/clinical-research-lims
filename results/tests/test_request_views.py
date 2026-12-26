"""One physical barcode can represent independent decisions, histories and observations."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from core.models import AccessKind, AccessRecord, AuditEvent
from results import services, views
from results.forms import DispositionForm
from results.models import InstrumentAttempt, RequestDisposition, Result, ResultReview
from results.tests.factories import instrument_file, make_grouped_team, release_result, worker
from results.tests.test_masking import csv_file, lock, masking_decisions, reads, upload
from specimens.tests.factories import make_specimen
from studies.models import StudyMember
from studies.services import change_member


@pytest.fixture
def group(db):
    return make_grouped_team()


def url(row, action="detail"):
    return reverse(f"result-request-{action}", args=[row.pk])


def proof(client, row, action, *, legacy=False):
    path = reverse(f"result-{action}", args=[row.specimen_id]) if legacy else url(row, action)
    page = client.get(path, HTTP_X_VR_FORM="1")
    assert page.status_code == 200 and page.context["test_request"] == row
    assert "no-store" in page["Cache-Control"] and b"data-vr-keep" not in page.content
    assert f"{row.specimen.barcode} · {row.requirement.test_code}".encode() in page.content
    data = {f.name: f.value() for f in page.context["form"].hidden_fields()}
    assert data.keys() == {"token", "expected_sequence", "expected_revision"}
    assert data["token"] and all(f'name="{name}"'.encode() in page.content for name in data)
    return data


def save(client, row, action, **data):
    response = client.post(url(row, action), {**proof(client, row, action), **data})
    assert response.url == url(row)


def assert_unsaved(response, row, text, *, legacy=False):
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert b"Changes not saved" in response.content and b"Open test request" in response.content
    detail = reverse("result-detail", args=[row.specimen_id]) if legacy else url(row)
    assert detail.encode() in response.content and text.encode() in response.content
    for field in ("token", "expected_sequence", "expected_revision"):
        assert f'name="{field}"'.encode() not in response.content
    assert b"data-vr-keep" not in response.content and b"vr-form-actions" in response.content
    assert (
        b'type="submit"'
        not in response.content.split(b"vr-form-actions", 1)[1].split(b"</div>", 1)[0]
    )


def test_worklist_counts_labels_and_filters_each_test_independently(group, client):
    release_result(group.numeric, group.analyst, group.reviewer, value="965.0200")
    services.decide_request(
        actor=group.reviewer,
        request_id=group.coded.pk,
        expected_revision=0,
        expected_sequence=0,
        action="close",
        reason="No source for code",
    )
    single = make_specimen(
        group.visit, barcode="EX-456", requirement=group.visit.requirements().get(test_code="MX4")
    ).test_requests.get()
    masking_decisions(group)(code="MX2")
    client.force_login(group.analyst)
    listing = reverse("result-list")
    page = client.get(listing, {"sort": "test", "study": group.study.pk})
    rows = page.context["page_obj"]
    assert rows.paginator.count == 4 and list(rows) == [
        group.numeric,
        group.coded,
        group.text,
        single,
    ]
    assert all(row.specimen == group.specimen for row in rows[:3])
    assert b"test requests" in page.content and b"Masked" in page.content
    assert b"965.0200" not in page.content and b"No source for code" not in page.content
    assert b">EX-456</a>" in page.content and not reads(page).exists()
    for row, status in ((group.numeric, "released"), (group.coded, "closed"), (group.text, "new")):
        code = row.requirement.test_code
        filtered = client.get(listing, {"q": code.lower(), "state": status})
        assert list(filtered.context["page_obj"]) == [row]
        assert f'href="{url(row)}?list='.encode() in filtered.content
        assert f">EX-123 · {code}</a>".encode() in filtered.content
    assert not client.get(listing, {"q": "MX2", "state": "released"}).context["page_obj"]
    by_state = client.get(listing, {"q": "x-123", "sort": "state"})
    assert list(by_state.context["page_obj"]) == [group.coded, group.text, group.numeric]


def test_legacy_specimen_urls_never_choose_between_siblings(group, client):
    protect = masking_decisions(group)
    protect(code="MX1")
    protect(code="MX2")
    client.force_login(group.supervisor)
    for action in ("detail", "entry", "review"):
        path = reverse(f"result-{action}", args=[group.specimen.pk])
        response = client.get(path)
        assert response.status_code == 404 and b"EX-123" not in response.content
        if action != "detail":
            refused = client.post(path, {"expected_revision": 0, "value": "Sample", "qc": "pass"})
            assert refused.status_code == 404
    assert not AccessRecord.objects.exists() and not Result.objects.exists()
    assert b"Record result" in client.get(url(group.text)).content


def test_legacy_posts_must_keep_both_new_fields_once_present_or_after_a_decision(team, client):
    row = team.specimen.test_requests.get()
    client.force_login(team.supervisor)
    entry = reverse("result-entry", args=[team.specimen.pk])
    data = {"value": "4.030", "qc": "pass", "expected_revision": 0}
    initial = proof(client, row, "entry", legacy=True)
    for name in ("token", "expected_sequence"):
        assert client.post(entry, {**data, name: initial[name]}).status_code == 200
        assert not Result.objects.exists()
    save(client, row, "close", reason="Check source")
    save(client, row, "reopen", reason="Source located")
    for post in (data, {**initial, **data}):
        assert client.post(entry, post).status_code == 200
        assert not Result.objects.exists()
    current = proof(client, row, "entry", legacy=True)
    assert current["expected_sequence"] == 2
    assert client.post(entry, {**current, **data}).url == reverse(
        "result-detail", args=[team.specimen.pk]
    )
    client.force_login(team.reviewer)
    review = reverse("result-review", args=[team.specimen.pk])
    assert client.post(review, {"expected_revision": 1, "decision": "release"}).status_code == 200
    assert not ResultReview.objects.exists()
    current = proof(client, row, "review", legacy=True)
    assert client.post(review, {**current, "decision": "release"}).status_code == 302
    assert row.results().get().released_at


@pytest.mark.parametrize("action", ["entry", "review", "close", "reopen"])
def test_all_proofs_are_mandatory_and_never_issued_during_post(group, client, action, monkeypatch):
    row = group.coded
    if action == "review":
        services.submit_result(
            actor=group.analyst, request_id=row.pk, expected_revision=0, qc="pass", value="007"
        )
    client.force_login(group.supervisor)
    if action == "reopen":
        save(client, row, "close", reason="Check source")
    initial = proof(client, row, action)
    monkeypatch.setattr(views, "confirmation_token", lambda **kwargs: pytest.fail("New proof"))
    data = {"value": "007", "qc": "pass", "decision": "release", "reason": "Source checked"}
    for missing in initial:
        fields = {k: v for k, v in initial.items() if k != missing}
        refused = client.post(url(row, action), {**fields, **data}, HTTP_X_VR_FORM="1")
        assert_unsaved(refused, row, "Source checked")
    assert not ResultReview.objects.exists()
    assert Result.objects.count() == int(action == "review")
    assert RequestDisposition.objects.count() == int(action == "reopen")
    saved = client.post(url(row, action), {**initial, **data}, HTTP_X_VR_FORM="1")
    assert saved.status_code == 204 and saved["HX-Redirect"] == url(row)


def test_entry_and_review_stay_scoped_to_one_request(group, client):
    client.force_login(group.supervisor)
    save(client, group.numeric, "entry", qc="hold", value="46.0300", reason="Number on hold")
    assert client.get(url(group.numeric, "close")).status_code == 403
    client.force_login(group.analyst)
    entry = url(group.coded, "entry")
    initial = proof(client, group.coded, "entry")
    invalid = client.post(entry, {**initial, "qc": "pass", "value": "7"})
    assert invalid.context["form"].has_error("value") and b"Number on hold" not in invalid.content
    assert (
        b"46.0300" not in invalid.content
        and invalid.context["form"]["token"].value() == initial["token"]
    )
    assert client.post(entry, {**initial, "qc": "pass", "value": "007", "unit": "AU"}).url == url(
        group.coded
    )
    save(client, group.text, "entry", qc="pass", value="Band  <synthetic>")
    client.force_login(group.supervisor)
    review = client.get(url(group.coded, "review"))
    assert b">007<" in review.content and b"Coded" in review.content
    for marker in (b"46.0300", b"Number on hold", b"Band  &lt;synthetic&gt;"):
        assert marker not in review.content
    save(client, group.coded, "review", decision="release")
    coded = group.coded.results().get()
    assert coded.released_at and coded.display_value == "007"
    save(client, group.text, "review", decision="return", reason="Check description")
    detail = client.get(url(group.text))
    assert b"Band  &lt;synthetic&gt;" in detail.content and b"Check description" in detail.content
    assert not any(
        m in detail.content for m in (b"Number on hold", b"46.0300", b"Released for transfer")
    )
    assert url(group.text, "close").encode() in detail.content
    assert url(group.coded, "close").encode() not in client.get(url(group.coded)).content
    save(client, group.text, "close", reason="Description unavailable")
    closed = client.get(url(group.text))
    assert (
        b"Last unreleased value" in closed.content and b"Description unavailable" in closed.content
    )
    save(client, group.text, "reopen", reason="Source located")
    assert b"Correct result" in client.get(url(group.text)).content


def test_closure_history_keeps_decision_order_before_and_after_held_entries(group, client):
    row = group.numeric
    client.force_login(group.reviewer)
    initial = proof(client, row, "close")
    invalid = client.post(url(row, "close"), {**initial, "reason": " \u00a0 "})
    assert invalid.context["form"].has_error("reason", "required")
    assert not RequestDisposition.objects.exists()
    save(client, row, "close", reason="Source absent")
    closure = row.dispositions.get()
    assert closure.actor == group.reviewer and closure.result is None
    closed = client.get(url(row))
    assert b"Closure reason" in closed.content and b"Source absent" in closed.content
    assert set(reads(closed).values_list("kind", "object_type", "object_id")) == {
        (kind, "results.testrequest", str(row.pk))
        for kind in (AccessKind.RECORD, AccessKind.HISTORY)
    }
    reopened = client.get(url(row, "reopen"))
    assert b"Source absent" in reopened.content
    assert (
        reads(reopened)
        .filter(object_type="results.requestdisposition", object_id=str(closure.pk))
        .exists()
    )
    save(client, row, "reopen", reason="Source found")
    client.force_login(group.analyst)
    save(client, row, "entry", qc="hold", value="40.0300", reason="Check number")
    assert client.get(url(row, "close")).status_code == 403
    client.force_login(group.supervisor)
    save(client, row, "close", reason="Source <withdrawn>")
    page = client.get(url(row))
    assert b"Last unreleased value" in page.content and b"40.0300 AU" in page.content
    assert b"Source &lt;withdrawn&gt;" in page.content and b"Source <withdrawn>" not in page.content
    assert "EX-123 · MX1".encode() in page.content.split(b'id="history-heading"', 1)[1]
    assert (
        b"Released for transfer" not in page.content
        and url(row, "entry").encode() not in page.content
    )
    history = page.content.split(b'vr-timeline"', 1)[1]
    events = (b"Source absent", b"Source found", b"Check number", b"Source &lt;withdrawn&gt;")
    positions = [history.index(event) for event in events]
    assert positions == sorted(positions) and b"reviewer" in history and b"supervisor" in history
    assert row.dispositions.last().result == row.results().get()
    assert (
        reads(page)
        .filter(object_type="results.result", object_id=str(row.results().get().pk))
        .exists()
    )
    assert "Source absent" not in str(list(AuditEvent.objects.values()))
    save(client, row, "reopen", reason="Resume held entry")
    assert b"Update held result" in client.get(url(row)).content
    save(client, row, "repeat", category="instrument", note="Repeat after repair")
    history = client.get(url(row)).content.split(b'vr-timeline"', 1)[1]
    assert history.index(b"Resume held entry") < history.index(b"Repeat after repair")


def test_no_closing_pending_or_amended_releases(group, client):
    row = group.numeric
    client.force_login(group.supervisor)
    initial = proof(client, row, "close")
    services.submit_result(
        actor=group.analyst, request_id=row.pk, expected_revision=0, value="4.20", qc="pass"
    )
    path = url(row, "close")
    assert client.get(path).url == url(row)
    assert_unsaved(client.post(path, {**initial, "reason": "Check source"}), row, "Check source")
    save(client, row, "review", decision="release")
    services.submit_result(
        actor=group.analyst,
        request_id=row.pk,
        expected_revision=1,
        value="4.21",
        qc="hold",
        reason="Check amendment",
    )
    assert path.encode() not in client.get(url(row)).content
    assert client.get(path).url == url(row)
    assert_unsaved(client.post(path, {**initial, "reason": "No source"}), row, "No source")
    assert not row.dispositions.exists()


@pytest.mark.requirement("RES-035")
def test_masked_closed_request_excludes_observations_reasons_history_and_actions(group, client):
    row = group.text
    services.submit_result(
        actor=group.analyst,
        request_id=row.pk,
        expected_revision=0,
        qc="hold",
        value="Private  band",
        reason="Private hold",
    )
    client.force_login(group.reviewer)
    save(client, row, "close", reason="Private closure")
    initial = proof(client, row, "reopen")
    decide = masking_decisions(group)
    decide(code="MX3")
    with CaptureQueriesContext(connection) as queries:
        detail = client.get(url(row))
    assert all('"results_result"."qualitative"' not in query["sql"] for query in queries)
    assert all('"results_requestdisposition"."reason"' not in query["sql"] for query in queries)
    assert b"Masked" in detail.content and b"Closed without result" in detail.content
    assert not any(key in detail.context for key in ("latest", "history", "closure", "revisions"))
    for marker in (b"Private  band", b"Private hold", b"Private closure", b"vr-timeline"):
        assert marker not in detail.content
    read = reads(detail).get()
    assert (read.kind, read.object_type, read.object_id) == (
        AccessKind.RECORD,
        "results.testrequest",
        str(row.pk),
    )
    for action in ("entry", "review", "close", "reopen"):
        assert url(row, action).encode() not in detail.content
        path = url(row, action)
        for denied in (
            client.get(path),
            client.post(path, {**initial, "reason": "Private unsaved"}),
        ):
            assert denied.status_code == 403 and not reads(denied).exists()
            assert (
                b"Private unsaved" not in denied.content
                and b"Private closure" not in denied.content
            )
    # A fresh grant restores access but cannot validate an earlier confirmation.
    decide("grant", group.reviewer)
    stale = client.post(url(row, "reopen"), {**initial, "reason": "Confirm source"})
    assert_unsaved(stale, row, "Confirm source")
    assert row.dispositions.count() == 1
    save(client, row, "reopen", reason="Confirmed source")
    assert b"Private  band" in client.get(url(row)).content


@pytest.mark.parametrize("change", ["role", "study", "mask", "status"])
def test_change_during_validation_rechecks_access_and_current_action(
    group, client, monkeypatch, change
):
    row = group.text
    client.force_login(group.reviewer)
    initial = proof(client, row, "close")
    original = DispositionForm.clean
    decide = masking_decisions(group)

    def change_while_validating(form):
        if change == "role":
            group.reviewer.groups.clear()
        elif change == "study":
            StudyMember.objects.filter(user=group.reviewer).update(is_active=False)
        elif change == "mask":
            decide(code="MX3")
        else:
            services.decide_request(
                actor=group.supervisor,
                request_id=row.pk,
                expected_revision=0,
                expected_sequence=0,
                action="close",
                reason="Concern resolved",
            )
        return original(form)

    monkeypatch.setattr(DispositionForm, "clean", change_while_validating)
    reason = "Unsaved text " + "Q" * 500
    response = client.post(url(row, "close"), {**initial, "reason": reason}, HTTP_X_VR_FORM="1")
    assert reason not in str(dict(client.session))
    if change == "status":
        assert_unsaved(response, row, reason)
        assert row.dispositions.get().actor == group.supervisor
    else:
        assert response.status_code == (404 if change == "study" else 403)
        assert reason.encode() not in response.content and b"EX-123" not in response.content
        assert not reads(response).exists() and not row.dispositions.exists()


def test_actions_require_staff_role_and_assignment_even_when_locked(group, client, monkeypatch):
    row = group.numeric
    client.force_login(group.analyst)
    initial = proof(client, row, "entry")
    lock(group)
    monkeypatch.setattr(views, "confirmation_token", lambda **kwargs: pytest.fail("Locked proof"))
    assert client.get(url(row, "entry")).url == url(row)
    post = {**initial, "qc": "pass", "value": "22.1400", "reason": "Unsaved number"}
    locked = client.post(url(row, "entry"), post)
    assert b"Changes not saved" in locked.content and b"22.1400" in locked.content
    assert b'name="token"' not in locked.content and not Result.objects.exists()
    portal = User.objects.create_user(
        "site", "site@example.invalid", client=group.visit.participant.site.client
    )
    for actor, expected in (
        (portal, 403),
        (group.manager, 403),
        (worker("supervisor", "other"), 404),
    ):
        client.force_login(actor)
        for action in ("detail", "entry", "review", "close", "reopen"):
            response = (
                client.get(url(row)) if action == "detail" else client.post(url(row, action), post)
            )
            assert response.status_code == expected and not reads(response).exists()
            assert b"EX-123" not in response.content and b"22.1400" not in response.content


@pytest.mark.parametrize("dialog", [False, True])
@pytest.mark.parametrize("action", ["entry", "review"])
def test_stale_singleton_form_preserves_authorized_input(team, client, monkeypatch, action, dialog):
    row = team.specimen.test_requests.get()
    if action == "review":
        services.submit_result(
            actor=team.analyst, request_id=row.pk, expected_revision=0, value="1.50", qc="pass"
        )
    actor = team.analyst if action == "entry" else team.reviewer
    client.force_login(actor)
    detail = reverse("result-detail", args=[row.specimen_id])
    path = reverse(f"result-{action}", args=[row.specimen_id])
    assert detail.encode() in client.get(reverse("specimen-detail", args=[row.specimen_id])).content
    assert path.encode() in client.get(detail).content
    initial = proof(client, row, action, legacy=True)
    if action == "entry":
        data = {"value": "76.0400", "qc": "hold"}
        services.decide_request(
            actor=team.reviewer,
            request_id=row.pk,
            expected_revision=0,
            expected_sequence=0,
            action="close",
            reason="Closed elsewhere",
        )
    else:
        data = {"decision": "return"}
        services.review_result(
            actor=team.supervisor, request_id=row.pk, expected_revision=1, decision="release"
        )
    monkeypatch.setattr(views, "confirmation_token", lambda **kwargs: pytest.fail("New proof"))
    assert client.get(path).url == detail
    headers = {"X-VR-Form": "1"} if dialog else {}
    post = {**initial, **data, "reason": "Unsent <reason>"}
    response = client.post(path, post, headers=headers)
    assert_unsaved(response, row, "Unsent &lt;reason&gt;", legacy=True)
    assert "HX-Redirect" not in response and (b"<!doctype html>" not in response.content) == dialog
    assert initial["token"].encode() not in response.content
    assert b"Unsent <reason>" not in response.content
    assert post["reason"] not in str(dict(client.session))
    if action == "entry":
        assert b"76.0400" in response.content and b"On hold" in response.content
        assert not row.results().exists()
    else:
        assert b"Return for correction" in response.content
        assert row.results().get().review.reviewer == team.supervisor
    StudyMember.objects.filter(user=actor).update(is_active=False)
    denied = client.post(path, post, headers=headers)
    assert denied.status_code == 404 and not reads(denied).exists()
    assert b"Unsent" not in denied.content and b"76.0400" not in denied.content


def test_stale_entry_preserves_text_when_status_disappears_or_returns(group, client):
    row = group.text
    client.force_login(group.supervisor)
    initial = proof(client, row, "entry")
    data = {**initial, "value": "Band  <example>", "qc": "pass"}
    save(client, row, "close", reason="Check the source")
    closed = client.post(url(row, "entry"), data, HTTP_X_VR_FORM="1")
    assert_unsaved(closed, row, "Band  &lt;example&gt;")
    save(client, row, "reopen", reason="Source available")
    reopened = client.post(url(row, "entry"), data)
    assert_unsaved(reopened, row, "Band  &lt;example&gt;")
    # Even matching both counters cannot make the old proof current.
    stale = client.post(url(row, "entry"), {**data, "expected_sequence": 2})
    assert_unsaved(stale, row, "Band  &lt;example&gt;")
    assert not Result.objects.exists() and data["value"] not in str(dict(client.session))
    save(client, row, "entry", value=data["value"], qc="pass")
    assert row.results().get().value == data["value"]


def test_still_eligible_close_refuses_other_target_actor_and_intent(group, client):
    client.force_login(group.supervisor)
    close = proof(client, group.numeric, "close")
    entry = proof(client, group.numeric, "entry")
    reason = "Verify source"
    for row, fields in ((group.coded, close), (group.numeric, entry)):
        response = client.post(url(row, "close"), {**fields, "reason": reason})
        assert_unsaved(response, row, reason)
    client.force_login(group.reviewer)
    assert_unsaved(
        client.post(url(group.numeric, "close"), {**close, "reason": reason}), group.numeric, reason
    )
    assert not RequestDisposition.objects.exists()


def test_reassigned_reviewer_must_open_a_new_confirmation(group, client):
    row = group.coded
    client.force_login(group.reviewer)
    initial = proof(client, row, "close")
    change = dict(actor=group.supervisor, study_id=group.study.pk, user_id=group.reviewer.pk)
    change_member(**change, expected_revision=1, reason="Suspend assignment")
    data = {**initial, "reason": "Confirm absence"}
    refused = client.post(url(row, "close"), data)
    assert refused.status_code == 404 and b"Confirm absence" not in refused.content
    assert not reads(refused).exists()
    change_member(**change, expected_revision=2, reason="Restore assignment")
    assert_unsaved(client.post(url(row, "close"), data), row, data["reason"])
    assert not row.dispositions.exists()
    save(client, row, "close", reason=data["reason"])
    assert row.dispositions.get().actor == group.reviewer


@pytest.mark.parametrize("instrument", [False, True])
def test_grouped_previews_show_exact_formats_and_record_every_displayed_request(
    group, client, instrument
):
    client.force_login(group.analyst)
    name = "instrument-check" if instrument else "result-import"
    build = instrument_file if instrument else csv_file
    rows = (
        "EX-123,MX1,AU,21.0900,pass,",
        "EX-123,MX2,,007,pass,",
        "EX-123,MX3,,Band  Q,hold,Check source",
    )
    for count in (1, 2, 3):
        page = upload(client, group, name, build(*rows[:count]))
        items = [group.numeric, group.coded, group.text][:count]
        assert [result.test_request for result in page.context["rows"]] == items
        assert set(reads(page).values_list("kind", "object_type", "object_id")) == {
            (AccessKind.RECORD, "results.testrequest", str(item.pk)) for item in items
        }
        assert not Result.objects.exists() and b"once per published test" in page.content
        table = page.content.decode().split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        for line, item, value in zip(
            table.split("<tr>")[1:], items, ("21.0900 AU", "007", "Band  Q")[:count], strict=True
        ):
            assert f"EX-123 · {item.requirement.test_code}" in line
            assert item.requirement.get_result_format_display() in line
            assert f">{value}</strong>" in line
    confirmed = client.post(reverse(name), {"preview": page.context["form"]["preview"].value()})
    assert [item.results().get().value for item in items] == ["21.0900", "007", "Band  Q"]
    if instrument:
        receipt = client.get(confirmed.url)
        assert b"21.0900" not in receipt.content and b"Check source" not in receipt.content
        assert [line.test_request_id for line in receipt.context["lines"]] == [
            item.pk for item in items
        ]
        for item in items:
            assert (
                f'href="{url(item)}">EX-123 · {item.requirement.test_code}</a>'.encode()
                in receipt.content
            )
        assert set(
            reads(receipt).filter(object_type="results.result").values_list("object_id", flat=True)
        ) == {str(item.results().get().pk) for item in items}
    else:
        assert confirmed.url == reverse("result-list")


def test_repeated_pair_preserves_receipt_reason_and_explains_older_checks(group, client):
    client.force_login(group.analyst)
    row = "EX-123,MX2,,007,pass,"
    source = instrument_file(row, row)
    rejected = upload(client, group, "instrument-check", source)
    receipt = client.get(rejected.url)
    assert b"Repeated barcode" in receipt.content and b"Earlier checks" in receipt.content
    assert b"once per published test" in receipt.content and b"EX-123" not in receipt.content
    attempt = InstrumentAttempt.objects.get()
    content = client.get(reverse("instrument-download", args=[attempt.pk])).content
    assert b",3,rejected,duplicate\r\n" in content
    assert upload(client, group, "instrument-check", source).url == rejected.url
    assert client.get(reverse("instrument-download", args=[attempt.pk])).content == content
    assert not Result.objects.exists()


@pytest.mark.parametrize(
    ("language", "entry", "value", "reason"),
    [
        ("es", "Registrar resultado", "Valor del resultado", "Motivo"),
        ("de", "Ergebnis erfassen", "Ergebniswert", "Grund"),
        ("fr", "Saisir un résultat", "Valeur du résultat", "Motif"),
    ],
)
def test_request_controls_localize_without_changing_codes(
    group, client, settings, language, entry, value, reason
):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    client.force_login(group.supervisor)
    page = client.get(url(group.coded, "entry"))
    body = page.content.decode()
    assert entry in body and value in body and reason in body
    assert "EX-123 · MX2" in body and 'value="007"' in body and 'value="A-2"' in body
    close = client.get(url(group.coded, "close"))
    assert reason in close.content.decode()
    save(client, group.coded, "entry", qc="pass", value="007")
    assert group.coded.results().get().display_value == "007"
