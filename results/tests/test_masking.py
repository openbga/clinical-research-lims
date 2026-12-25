"""Protected requests retain their operational status and keep observations private."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from accounts.roles import MASKING_CAPABILITY
from core.models import AccessKind, AccessRecord, AuditEvent
from results import csv_entry, instruments, services, views
from results.forms import EntryForm
from results.models import InstrumentAttempt, RequestDisposition, Result, ResultReview
from results.selectors import (
    current_release_ids,
    file_studies,
    instrument_attempts,
    released_results,
    result_worklist,
)
from results.tests.factories import instrument_file, make_grouped_team, release_result, worker
from specimens.selectors import eligible_specimens
from specimens.tests.factories import make_specimen
from studies import masking
from studies.models import Study, StudyActivity, StudyCloseout, StudyMember
from studies.tests.factories import amend_result_formats, make_visit

FIRST = "EX-123,MX1,AU,724.01050,pass,Source note"
SECOND = "EX-456,MX2,AU,58.040,pass,Second note"
ENTRY = {"value": "91.17200", "reason": "Changed source", "qc": "pass", "expected_revision": 1}


@pytest.fixture
def decide(team):
    return masking_decisions(team)


def masking_decisions(team):
    team.supervisor.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))

    def change(intent="protect", user=None, *, code="MX1"):
        target = (
            {"test_code": code} if intent == "protect" else {"user_id": (user or team.analyst).pk}
        )
        action = dict(actor=team.supervisor, study_id=team.study.pk, intent=intent, **target)
        return masking.decide(
            **action, token=masking.confirmation_token(**action), reason="Study access review"
        )

    return change


@pytest.fixture
def sibling(team):
    return make_specimen(team.visit, barcode="EX-456", requirement=team.visit.requirements().last())


def route(name, obj):
    return reverse(name, args=[obj.pk])


def reads(response):
    return AccessRecord.objects.filter(request_ref=response["X-Request-ID"])


def lock(team):
    StudyCloseout.objects.create(
        study=team.study,
        revision=1,
        locked=True,
        checklist={},
        actor=team.supervisor,
        reason="Done",
    )


def upload(client, team, name, content):
    return client.post(
        reverse(name),
        {"study": team.study.pk, "file": SimpleUploadedFile("synthetic.csv", content)},
    )


def csv_file(*rows):
    return csv_entry.HEADER + "".join(f"{row}\r\n" for row in rows).encode()


def test_masked_status_keeps_the_link_and_filters_without_reading_revisions(
    team, sibling, decide, client, django_assert_max_num_queries
):
    release_result(team.specimen, team.analyst, team.reviewer, value="724.01050")
    services.submit_result(actor=team.analyst, specimen_id=team.specimen.pk, **ENTRY)
    decide()
    client.force_login(team.analyst)
    detail = route("result-detail", team.specimen)
    assert detail.encode() in client.get(route("specimen-detail", team.specimen)).content
    with django_assert_max_num_queries(42):
        listing = client.get(reverse("result-list"), {"study": team.study.pk})
    page = listing.context["page_obj"]
    assert page.paginator.count == 2
    assert {(row.specimen, row.requirement): row.is_masked for row in page} == {
        (team.specimen, team.specimen.requirement): True,
        (sibling, sibling.requirement): False,
    }
    assert b"Masked" in listing.content and b"Awaiting review" in listing.content
    assert reverse("result-import").encode() in listing.content
    assert reverse("instrument-list").encode() not in listing.content
    assert not reads(listing).exists()
    for state, item in (("review", team.specimen), ("new", sibling)):
        filtered = client.get(reverse("result-list"), {"state": state})
        assert [(row.specimen, row.requirement) for row in filtered.context["page_obj"]] == [
            (item, item.requirement)
        ]
    with CaptureQueriesContext(connection) as queries:
        response = client.get(detail)
    assert all('"results_result"."number"' not in query["sql"] for query in queries)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    masked = response.context["test_request"]
    assert masked.specimen == team.specimen and masked.requirement == team.specimen.requirement
    assert masked.is_masked
    assert not any(response.context.get(key) for key in ("latest", "revisions", "prior_release"))
    main = response.content.split(b"<main", 1)[1].split(b"</main>", 1)[0]
    assert b"Masked" in main and b"Awaiting review" in main and b"MX1" in main
    for hidden in (
        b"724.01050",
        b"91.17200",
        b"Changed source",
        b"Amendment pending",
        b"Entered by",
        b"Reviewed by",
        b"Independent review",
        b"Revision ",
        b"vr-timeline",
        b"history-heading",
        b"expected_revision",
        route("result-entry", team.specimen).encode(),
        route("result-review", team.specimen).encode(),
        route("result-request-entry", masked).encode(),
        route("result-request-review", masked).encode(),
        route("result-request-close", masked).encode(),
        route("result-request-reopen", masked).encode(),
    ):
        assert hidden not in main
    record = reads(response).get()
    assert (record.kind, record.object_type, record.object_id) == (
        AccessKind.RECORD,
        "specimens.specimen",
        str(team.specimen.pk),
    )
    assert b"Record result" in client.get(route("result-detail", sibling)).content
    decide("grant")
    opened = client.get(detail)
    assert b"724.01050" in opened.content and b"Changed source" in opened.content
    assert set(reads(opened).values_list("kind", "object_type")) == {
        (AccessKind.HISTORY, "specimens.specimen"),
        (AccessKind.RECORD, "results.result"),
    }
    decide("revoke")
    assert b"724.01050" not in client.get(detail).content


@pytest.mark.parametrize("state", ["new", "hold", "review", "returned", "released"])
def test_protection_blocks_each_manual_transition_before_validation(team, decide, state, client):
    specimen = team.specimen
    if state != "new":
        services.submit_result(
            actor=team.analyst,
            specimen_id=specimen.pk,
            value="724.01050",
            expected_revision=0,
            qc="hold" if state == "hold" else "pass",
            reason="Source note",
        )
    if state in ("returned", "released"):
        services.review_result(
            actor=team.reviewer,
            specimen_id=specimen.pk,
            expected_revision=1,
            decision="return" if state == "returned" else "release",
            reason="Review note",
        )
    decide()
    actor = team.reviewer if state == "review" else team.analyst
    client.force_login(actor)
    assert result_worklist(actor).get().result_state == state
    detail = client.get(route("result-detail", specimen))
    assert b"Masked" in detail.content
    assert all(
        marker not in detail.content for marker in (b"Source note", b"Review note", b"724.01050")
    )
    before = StudyActivity.objects.get(study=team.study).revision
    actions = (
        ("result-entry", services.submit_result, team.analyst, ENTRY),
        (
            "result-review",
            services.review_result,
            team.reviewer,
            {
                "decision": "return",
                "reason": "Changed source",
                "expected_revision": 1,
            },
        ),
    )
    for name, save, user, data in actions:
        with pytest.raises(PermissionDenied):
            save(actor=user, specimen_id=specimen.pk, **data)
        client.force_login(user)
        url = route(name, specimen)
        for response in (client.get(url), client.post(url, data, HTTP_X_VR_FORM="1")):
            assert response.status_code == 403 and not reads(response).exists()
            assert b"Changed source" not in response.content and b"91.17200" not in response.content
    assert StudyActivity.objects.get(study=team.study).revision == before


def test_protection_across_versions_preserves_normal_work_and_independent_review(
    team, sibling, decide, client
):
    original = release_result(team.specimen, team.analyst, team.reviewer)
    decide()
    plain = release_result(sibling, team.analyst, team.reviewer, value="8.410")
    amend_result_formats(team.supervisor, team.study)
    coded = make_specimen(make_visit(study=team.study))
    assert coded.requirement.result_format == "coded"
    for actor in (worker("admin"), team.supervisor, team.analyst):
        protected = result_worklist(actor).filter(is_masked=True)
        assert {(row.specimen, row.requirement) for row in protected} == {
            (team.specimen, team.specimen.requirement),
            (coded, coded.requirement),
        }
    assert not released_results(team.manager).exists()
    assert not released_results(team.manager, team.study).exists()
    assert set(current_release_ids(eligible_specimens()).values_list("pk", flat=True)) == {
        original.pk,
        plain.pk,
    }
    decide("grant", team.manager)
    assert set(released_results(team.manager, team.study)) == {original, plain}
    client.force_login(team.manager)
    assert client.get(route("result-detail", coded)).status_code == 403
    decide("grant")
    entry = services.submit_result(
        actor=team.analyst, specimen_id=coded.pk, value="007", expected_revision=0, qc="pass"
    )
    team.analyst.groups.add(Group.objects.get(name="reviewer"))
    for actor in (team.analyst, team.reviewer):
        with pytest.raises(PermissionDenied):
            services.review_result(
                actor=actor, specimen_id=coded.pk, expected_revision=1, decision="release"
            )
    decide("grant", team.reviewer)
    review = services.review_result(
        actor=team.reviewer, specimen_id=coded.pk, expected_revision=1, decision="release"
    )
    assert review.result == entry and entry.value == "007"
    decide("revoke", team.manager)
    assert not released_results(team.manager).exists()


@pytest.mark.requirement("RES-021")
def test_csv_checks_the_resolved_test_before_any_observation_and_audits_only_previews(
    team, sibling, decide, client, monkeypatch
):
    decide()
    client.force_login(team.analyst)
    scope = dict(actor=team.analyst, study_id=team.study.pk)
    # The permitted first line must not be validated or previewed if a later target is masked.
    with monkeypatch.context() as patch:
        patch.setattr(services, "_observation", lambda *args: pytest.fail("Checked a value"))
        for row in (FIRST, FIRST.replace("MX1", "MX2").replace("724.01050", "bad")):
            content = csv_file(SECOND, row)
            with pytest.raises(PermissionDenied):
                services.preview_import(**scope, content=content)
            denied = upload(client, team, "result-import", content)
            assert denied.status_code == 403 and not denied.wsgi_request.FILES
            assert not reads(denied).exists() and b'name="preview"' not in denied.content
            assert b"58.040" not in denied.content and b"Source note" not in denied.content
    with pytest.raises(ValidationError, match="no specimen"):
        services.preview_import(**scope, content=csv_file(FIRST.replace("EX-123", "UNKNOWN")))
    preview = upload(client, team, "result-import", csv_file(SECOND))
    assert b"58.040 AU" in preview.content and b"Second note" in preview.content
    assert not preview.wsgi_request.FILES and not Result.objects.exists()
    read = reads(preview).get()
    assert (read.kind, read.object_type, read.object_id) == (
        AccessKind.RECORD,
        "specimens.specimen",
        str(sibling.pk),
    )
    token = preview.context["form"]["preview"].value()
    assert client.post(reverse("result-import"), {"preview": token}).url == reverse("result-list")
    assert Result.objects.get().specimen == sibling
    decide("grant")
    another = make_specimen(make_visit(study=team.study), barcode="EX-789")
    preview = upload(client, team, "result-import", csv_file(FIRST, FIRST.replace("123", "789")))
    assert set(reads(preview).values_list("object_id", flat=True)) == {
        str(team.specimen.pk),
        str(another.pk),
    }
    token = preview.context["form"]["preview"].value()
    decide("revoke")
    denied = client.post(reverse("result-import"), {"preview": token})
    assert denied.status_code == 403 and token.encode() not in denied.content
    assert Result.objects.count() == 1 and not reads(denied).exists()


@pytest.mark.parametrize("instrument", [False, True])
def test_changed_protections_and_regrant_require_a_new_preview_before_writing(
    team, sibling, decide, instrument
):
    scope = dict(actor=team.analyst, study_id=team.study.pk)

    def preview():
        if instrument:
            return instruments.check_file(**scope, content=instrument_file(SECOND)).token
        return services.preview_import(**scope, content=csv_file(SECOND))[1]

    confirm = instruments.confirm_file if instrument else services.confirm_import
    original = preview()
    decide()
    decide("grant")
    with pytest.raises(ValidationError, match="masking changed"):
        confirm(actor=team.analyst, token=original)
    checked = preview()
    decide("revoke")
    decide("grant")
    with pytest.raises(ValidationError, match="masking changed"):
        confirm(actor=team.analyst, token=checked)
    checked = preview()
    decide(code="MX2")
    with pytest.raises(ValidationError, match="masking changed"):
        confirm(actor=team.analyst, token=checked)
    assert not Result.objects.exists() and not InstrumentAttempt.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    confirm(actor=team.analyst, token=preview())
    assert Result.objects.get().specimen == sibling


@pytest.mark.requirement("EXC-021")
def test_instrument_policy_includes_rejected_attempts_retries_and_locked_archives(
    team, sibling, decide, client
):
    scope = dict(actor=team.analyst, study_id=team.study.pk)
    bad = instrument_file(SECOND.replace("EX-456", "UNKNOWN"))
    good = instrument_file(SECOND, attempt=2)
    rejected, _ = instruments.check_file(**scope, content=bad)
    preview = instruments.check_file(**scope, content=good)
    accepted, _ = instruments.confirm_file(actor=team.analyst, token=preview.token)
    client.force_login(team.analyst)
    receipts = {
        item: client.get(route("instrument-download", item)).content
        for item in (rejected, accepted)
    }
    # Neither file resolves to the newly protected test. The entire archive is still private.
    decide()
    before = StudyActivity.objects.get(study=team.study).revision
    listing = reverse("instrument-list")
    for actor in (team.analyst, team.supervisor, worker("admin")):
        client.force_login(actor)
        assert not file_studies(actor).exists() and not instrument_attempts(actor).exists()
        history = client.get(listing)
        assert not list(history.context["page_obj"])
        assert b"No studies available for instrument files" in history.content
        assert b"check your study assignment and access to protected results" in history.content
        assert client.get(reverse("instrument-check")).url == listing
        for item in receipts:
            for name in ("instrument-receipt", "instrument-download"):
                denied = client.get(route(name, item))
                assert denied.status_code == 404 and not reads(denied).exists()
                assert item.checksum.encode() not in denied.content
        for content in (bad, good, good + b"changed", b"malformed", instrument_file(FIRST, run=33)):
            with pytest.raises(PermissionDenied):
                instruments.check_file(actor=actor, study_id=team.study.pk, content=content)
    client.force_login(team.analyst)
    denied = upload(client, team, "instrument-check", bad)
    assert denied.context["form"].has_error("study") and not denied.wsgi_request.FILES
    assert b"This attempt already has a different file." not in denied.content
    assert (
        b'name="preview"' not in denied.content and rejected.checksum.encode() not in denied.content
    )
    denied = client.post(reverse("instrument-check"), {"preview": preview.token})
    assert denied.status_code == 403 and not reads(denied).exists()
    assert StudyActivity.objects.get(study=team.study).revision == before
    decide("grant")
    assert instruments.check_file(**scope, content=bad) == (rejected, False)
    assert instruments.confirm_file(actor=team.analyst, token=preview.token) == (accepted, False)
    assert Result.objects.count() == 1 and InstrumentAttempt.objects.count() == 2
    lock(team)
    for item, content in receipts.items():
        archive = client.get(route("instrument-download", item))
        assert archive.content == content and reads(archive).get().kind == AccessKind.FILE
    assert (
        route("instrument-receipt", accepted).encode()
        in client.get(route("instrument-receipt", rejected)).content
    )
    decide("revoke")
    for item in receipts:
        assert client.get(route("instrument-download", item)).status_code == 404


def test_study_pickers_separate_history_instrument_entry_and_ordinary_csv(team, decide, client):
    decide()
    upload_name = "instrument-entry-studies"
    history_name = "instrument-history-studies"
    ordinary_name = "result-entry-studies"

    def lookup(name, **data):
        return client.get(reverse("lookup", args=[name]), data)

    portal = User.objects.create_user(
        "site", "site@example.invalid", client=team.visit.participant.site.client
    )
    for actor in (portal, team.manager, team.reviewer):
        client.force_login(actor)
        for name in (upload_name, history_name, ordinary_name):
            assert lookup(name).status_code == 403
    others = Study.objects.bulk_create(
        [Study(code=f"OTHER-{n:02}", title="Other", sponsor="Example") for n in range(22)]
    )
    StudyMember.objects.bulk_create([StudyMember(user=team.analyst, study=s) for s in others[:-1]])
    client.force_login(team.analyst)
    for name in (upload_name, history_name):
        assert lookup(name, q="TRIAL").json()["results"] == []
        assert lookup(name, q="OTHER").json()["more"]
        assert [row["text"] for row in lookup(name, page=2).json()["results"]] == [others[20].code]
    for name, page in (
        (ordinary_name, "result-import"),
        (upload_name, "instrument-check"),
        (history_name, "instrument-list"),
    ):
        assert reverse("lookup", args=[name]).encode() in client.get(reverse(page)).content
    assert lookup(ordinary_name, q="TRIAL").json()["results"][0]["text"] == team.study.code
    decide("grant")
    assert lookup(upload_name, q="TRIAL").json()["results"][0]["text"] == team.study.code
    lock(team)
    assert not lookup(ordinary_name, q="TRIAL").json()["results"]
    assert not lookup(upload_name, q="TRIAL").json()["results"]
    assert lookup(history_name, q="TRIAL").json()["results"][0]["text"] == team.study.code
    decide("revoke")
    assert not lookup(history_name, q="TRIAL").json()["results"]


def independent_transaction(change):
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '10s'")
            return change()
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("workflow", ["entry", "csv", "instrument", "close"])
def test_revocation_holding_the_study_lock_precedes_waiting_result_writes(
    team, decide, monkeypatch, workflow
):
    decide()
    actor = team.reviewer if workflow == "close" else team.analyst
    decide("grant", actor)
    scope = dict(actor=team.analyst, study_id=team.study.pk)
    if workflow == "instrument":
        checked = instruments.check_file(**scope, content=instrument_file(FIRST))
        owner, name = instruments, "lock_study_scope"

        def save():
            instruments.confirm_file(actor=team.analyst, token=checked.token)
    elif workflow == "csv":
        _, token = services.preview_import(**scope, content=csv_file(FIRST))
        owner, name = services, "lock_study"

        def save():
            services.confirm_import(actor=team.analyst, token=token)
    elif workflow == "close":
        owner, name = services, "lock_study"
        target = dict(actor=actor, request_id=team.specimen.test_requests.get().pk)
        token = services.confirmation_token(**target, intent="close")

        def save():
            services.decide_request(
                **target,
                action="close",
                expected_revision=0,
                expected_sequence=0,
                token=token,
                reason="Check source",
            )
    else:
        owner, name = services, "lock_study"

        def save():
            services.submit_result(
                actor=team.analyst,
                specimen_id=team.specimen.pk,
                value="724.01050",
                qc="pass",
                expected_revision=0,
            )

    waiting = Event()
    original = getattr(owner, name)

    def take_lock(*args, **kwargs):
        waiting.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, take_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            decide("revoke", actor)
            writer = pool.submit(independent_transaction, save)
            assert waiting.wait(timeout=15)
        with pytest.raises(PermissionDenied):
            writer.result(timeout=15)
    assert not InstrumentAttempt.objects.exists() and not Result.objects.exists()
    assert not RequestDisposition.objects.exists()
    assert not AuditEvent.objects.filter(action="result.submitted").exists()
    assert StudyActivity.objects.get(study=team.study).revision == 3


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("boundary", ["field", "stale", "lock", "preview", "conflict", "confirm"])
def test_revocation_before_an_error_or_preview_response_never_echoes_private_data(
    team, decide, monkeypatch, client, boundary
):
    instrument = boundary in ("preview", "conflict", "confirm")
    if not instrument:
        release_result(team.specimen, team.analyst, team.reviewer, value="724.01050")
    decide()
    decide("grant")
    client.force_login(team.analyst)

    def revoke():
        if boundary == "lock":
            lock(team)
        decide("revoke")

    if instrument:
        path = reverse("instrument-check")
        scope = dict(actor=team.analyst, study_id=team.study.pk)
        content = instrument_file(FIRST)
        if boundary == "confirm":
            checked = instruments.check_file(**scope, content=content)
            data = {"preview": checked.token}
            owner, name = instruments, "confirm_file"
        else:
            data = {"study": team.study.pk, "file": SimpleUploadedFile("synthetic.csv", content)}
            owner, name = instruments, "check_file"
        if boundary != "preview":
            instruments.check_file(
                **scope, content=instrument_file(FIRST.replace("724.01050", "bad"))
            )
    else:
        path = route("result-entry", team.specimen)
        # Submit a complete current form so revocation races the intended save or
        # validation, rather than the rejection of a missing confirmation.
        form = client.get(path).context["form"]
        data = {
            **ENTRY,
            "token": form["token"].value(),
            "expected_sequence": form["expected_sequence"].value(),
        }
        owner, name = views, "submit_result"
        if boundary == "field":
            owner, name = EntryForm, "clean"
            data["qc"] = ""
        if boundary == "stale":
            data["expected_revision"] = 0

    original = getattr(owner, name)
    intercepted = Event()

    def revoke_during_post(*args, **kwargs):
        intercepted.set()
        with ThreadPoolExecutor(max_workers=1) as pool:
            if boundary == "lock":
                pool.submit(independent_transaction, revoke).result(timeout=15)
                return original(*args, **kwargs)
            try:
                return original(*args, **kwargs)
            finally:
                pool.submit(independent_transaction, revoke).result(timeout=15)

    monkeypatch.setattr(owner, name, revoke_during_post)
    response = client.post(path, data, HTTP_X_VR_FORM="1" if not instrument else "")
    assert intercepted.is_set()
    assert response.status_code == 403 and not reads(response).exists()
    assert not response.wsgi_request.FILES
    for marker in (
        b"724.01050",
        b"91.17200",
        b"Changed source",
        b"Source note",
        b'name="preview"',
        b"already has a different file",
        b"synthetic.csv",
    ):
        assert marker not in response.content and marker.decode() not in str(dict(client.session))
    assert Result.objects.count() == (0 if instrument else 1)
    assert not ResultReview.objects.filter(decision="return").exists()


def test_masking_one_test_neither_hides_nor_authorizes_its_siblings(db, monkeypatch):
    group = make_grouped_team()
    change = masking_decisions(group)
    scope = dict(actor=group.analyst, study_id=group.study.pk)
    coded = "EX-123,MX2,,007,pass,Code note"
    text = "EX-123,MX3,,Band,pass,Text note"
    services.decide_request(
        actor=group.reviewer,
        request_id=group.coded.pk,
        expected_revision=0,
        expected_sequence=0,
        action="close",
        reason="Missing note",
    )
    change(code="MX2")
    rows = result_worklist(group.analyst)
    assert {(r.specimen, r.requirement, r.is_masked, r.result_state) for r in rows} == {
        (group.specimen, group.numeric.requirement, False, "new"),
        (group.specimen, group.coded.requirement, True, "closed"),
        (group.specimen, group.text.requirement, False, "new"),
    }
    with pytest.raises(ValidationError, match="one test request"):
        services.submit_result(
            actor=group.analyst,
            specimen_id=group.specimen.pk,
            expected_revision=0,
            qc="pass",
            value="1.0",
        )
    with monkeypatch.context() as patch:
        patch.setattr(services, "_observation", lambda *args: pytest.fail("Checked a value"))
        for row in (coded, coded.replace("MX2", "mx2"), coded.replace("MX2", "UNKNOWN")):
            with pytest.raises(PermissionDenied):
                services.preview_import(**scope, content=csv_file(FIRST, row))
        with pytest.raises(PermissionDenied):
            instruments.check_file(**scope, content=instrument_file(FIRST))
        with pytest.raises(PermissionDenied):
            services.decide_request(
                actor=group.reviewer,
                request_id=group.coded.pk,
                expected_revision=0,
                expected_sequence=1,
                action="reopen",
                reason=" ",
            )
    _, token = services.preview_import(**scope, content=csv_file(FIRST, text))
    assert services.confirm_import(actor=group.analyst, token=token) == 2
    assert group.numeric.results().get().value == "724.01050"
    assert group.text.results().get().value == "Band"
    assert not group.coded.results().exists() and not InstrumentAttempt.objects.exists()
    with pytest.raises(ValidationError, match="no specimen"):
        services.preview_import(**scope, content=csv_file(FIRST))
    with pytest.raises(PermissionDenied):
        services.preview_import(**scope, content=csv_file(coded))


@pytest.mark.parametrize("intent", ["entry", "review", "close", "reopen"])
def test_request_proofs_bind_the_original_protection_and_named_grant(db, intent):
    group = make_grouped_team()
    change = masking_decisions(group)
    actor = group.analyst if intent == "entry" else group.reviewer
    target = dict(actor=actor, request_id=group.coded.pk)
    if intent == "review":
        services.submit_result(
            actor=group.analyst,
            request_id=group.coded.pk,
            expected_revision=0,
            qc="pass",
            value="007",
        )
    if intent == "reopen":
        services.decide_request(
            **target, expected_revision=0, expected_sequence=0, action="close", reason="Unavailable"
        )

    def proof():
        return services.confirmation_token(**target, intent=intent)

    def save(token):
        if intent == "entry":
            return services.submit_result(
                **target, expected_revision=0, qc="pass", value="007", token=token
            )
        if intent == "review":
            return services.review_result(
                **target, expected_revision=1, decision="release", token=token
            )
        return services.decide_request(
            **target,
            expected_revision=0,
            expected_sequence=int(intent == "reopen"),
            action=intent,
            reason="Record checked",
            token=token,
        )

    unprotected = proof()
    change(code="MX2")
    with pytest.raises(PermissionDenied):
        proof()
    with pytest.raises(PermissionDenied):
        save(unprotected)
    change("grant", actor)
    with pytest.raises(ValidationError, match="changed"):
        save(unprotected)
    first = proof()
    change("revoke", actor)
    with pytest.raises(PermissionDenied):
        save(first)
    change("grant", actor)
    before = StudyActivity.objects.get(study=group.study).revision
    with pytest.raises(ValidationError, match="changed"):
        save(first)
    assert StudyActivity.objects.get(study=group.study).revision == before
    assert Result.objects.count() == int(intent == "review")
    assert RequestDisposition.objects.count() == int(intent == "reopen")
    assert not ResultReview.objects.exists()
    assert save(proof()).pk
    assert StudyActivity.objects.get(study=group.study).revision == before + 1
