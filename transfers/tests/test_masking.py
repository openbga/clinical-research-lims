"""A sponsor transfer is always the complete file, including its historical evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections, transaction
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.roles import MASKING_CAPABILITY
from core.models import AccessKind, AccessRecord, AuditEvent
from core.page_docs import documentation_for_route
from results.tests.factories import release_result
from specimens.models import Shipment
from specimens.tests.factories import make_specimen
from studies import masking
from studies.locking import StudyLocked
from studies.models import StudyActivity, StudyMember
from studies.services import add_member, change_member
from studies.tests.closeout_helpers import lock, sheet
from studies.tests.factories import make_visit
from transfers import forms, layout, permissions, selectors, services
from transfers.models import Acknowledgement, Specification, State, Transfer

from .conftest import configure, staff

pytestmark = pytest.mark.django_db


def url(action, *records):
    return reverse(f"transfer-{action}", args=[record.pk for record in records])


@pytest.fixture
def policy(team):
    team.approver = staff("supervisor")
    StudyMember.objects.create(study=team.study, user=team.approver)
    team.approver.user_permissions.add(Permission.objects.get(codename=MASKING_CAPABILITY))

    def decide(intent="protect", *, test="MX1", user=None):
        target = (
            {"test_code": test} if intent == "protect" else {"user_id": (user or team.manager).pk}
        )
        action = dict(actor=team.approver, study_id=team.study.pk, intent=intent, **target)
        return masking.decide(
            **action, token=masking.confirmation_token(**action), reason="Study access review"
        )

    return decide


def denied(response, *private):
    assert response.status_code == 404
    assert all(value.encode() not in response.content for value in private)
    assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()


@pytest.mark.requirement("TRF-015")
def test_first_protection_hides_the_study_even_when_only_another_test_was_released(
    ready, policy, client
):
    t = ready
    client.force_login(t.manager)
    plan = client.get(url("study", t.study)).context["plan"]
    assert [row.result for row in plan.rows] == [t.released]
    policy(test="MX2")
    empty = client.get(url("list"))
    assert empty.status_code == 200 and not list(empty.context["page_obj"])
    assert t.study.code.encode() not in empty.content
    assert url("study", t.study).encode() not in empty.content
    # Help explains both empty states. Only the exact static guide may mention the other one.
    before, rest = empty.content.decode().split("<template data-vr-documentation-source>")
    guide, after = rest.split("</template>", 1)
    assert guide == render_to_string(
        "documentation/content.html",
        {"page_documentation": documentation_for_route("transfer-list")},
    )
    assert "No studies assigned" in guide and "No studies available for transfer" in guide
    page = before + after
    assert "No studies assigned" not in page
    assert "Ask a study manager to assign you to a study." not in page
    assert '<p class="vr-empty-title">No studies assigned</p>' not in empty.content.decode()
    assert '<p class="vr-empty-title">No studies available for transfer</p>' in page
    assert "check your access to protected results" in page
    other = make_visit(t.manager, code="OPEN-02").participant.study
    assert list(permissions.transfer_studies(t.manager)) == [other]
    assert list(selectors.study_queue(t.manager)) == [other]
    assert selectors.current_spec(t.manager, t.study) is None
    assert selectors.published_codes(t.manager, t.study) == []
    assert list(client.get(url("list")).context["page_obj"]) == [other]
    assert not list(client.get(url("list"), {"queue": "ready"}).context["page_obj"])
    counts = {q["label"]: q["count"] for q in client.get(reverse("dashboard")).context["queues"]}
    assert counts["Results to prepare"] == 0 and counts["Transfer setup"] == 1
    assert client.get(url("specification", other)).status_code == 200
    private = (t.study.code, t.spec.reason, t.released.value, plan.token, plan.digest)
    for action in ("study", "specification"):
        denied(client.get(url(action, t.study)), *private)
    denied(client.post(url("specification", t.study), {"reason": t.spec.reason}), *private)
    denied(client.post(url("prepare", t.study), {"token": plan.token}), *private)
    for user in (t.manager, t.approver, staff("admin")):
        with pytest.raises(PermissionDenied):
            selectors.preview(user, t.study)
    with pytest.raises(PermissionDenied):
        configure(t, version=1, codes={"MX1": "B1", "MX2": "B2"})
    with pytest.raises(PermissionDenied):
        services.prepare(**t.scope, token=plan.token)
    policy("grant", user=t.analyst)
    with pytest.raises(PermissionDenied):
        selectors.preview(t.analyst, t.study)
    assert not Transfer.objects.exists() and Specification.objects.get() == t.spec
    policy("grant")
    assert configure(t, version=1, codes={"MX1": "B1", "MX2": "B2"}).version == 2
    policy("revoke")
    with pytest.raises(PermissionDenied):
        configure(t, version=2)
    assert Specification.objects.count() == 2


def test_preview_tracks_protections_and_the_current_grant_without_changing_mixed_rows(
    ready, policy, client
):
    t = ready
    second = release_result(t.second, t.analyst, t.reviewer, value="0.0007")
    plain = selectors.preview(t.manager, t.study)
    policy("grant")
    assert selectors.preview(t.manager, t.study).token == plain.token
    policy()
    mixed = selectors.preview(t.manager, t.study)
    assert [row.result for row in mixed.rows] == [t.released, second]
    with pytest.raises(ValidationError, match="latest rows"):
        services.prepare(**t.scope, token=plain.token)
    policy(test="MX2")
    both = selectors.preview(t.manager, t.study)
    with pytest.raises(ValidationError, match="latest rows"):
        services.prepare(**t.scope, token=mixed.token)
    policy("revoke")
    with pytest.raises(PermissionDenied):
        services.prepare(**t.scope, token=both.token)
    policy("grant")
    client.force_login(t.manager)
    stale = client.post(url("prepare", t.study), {"token": both.token}, follow=True)
    assert b"latest rows" in stale.content and not Transfer.objects.exists()
    current = stale.context["plan"]
    assert len({plain.token, mixed.token, both.token, current.token}) == 4
    assert current.digest == both.digest == mixed.digest == plain.digest
    batch = services.prepare(**t.scope, token=current.token)
    assert batch.rows.count() == 2 and batch.checksum == plain.digest
    assert client.get(url("download", batch)).content == layout.csv_bytes(t.spec, plain.rows)


@pytest.mark.requirement("TRF-023")
@pytest.mark.parametrize("protected_code", ["MX1", "MX2"], ids=["in-file", "outside-file"])
@pytest.mark.parametrize("action", [State.SENT, State.VOID])
def test_prepared_file_cannot_be_handed_off_or_voided_without_access(
    prepared, policy, action, protected_code, client
):
    t = prepared
    assert t.batch.rows.get().result.test_code == "MX1"
    target = dict(**t.scope, transfer_id=t.batch.pk, action=action)
    data = {"reference": "HANDOFF-51"} if action == State.SENT else {"reason": "Still unsent"}
    path = url("handoff" if action == State.SENT else "void", t.batch)
    client.force_login(t.manager)
    assert client.get(path).status_code == 200
    policy(test=protected_code)
    denied(client.get(path), t.batch.checksum)
    denied(client.post(path, data), *data.values())
    with pytest.raises(PermissionDenied):
        services.record_step(**target, **data)
    assert not t.batch.events.exists()
    policy("grant")
    assert client.post(path, data).url == url("detail", t.batch)
    assert t.batch.events.get().action == action


def test_blocked_preparation_needs_both_supervisor_and_whole_file_access(prepared, policy, client):
    t = prepared
    original = layout.csv_bytes(t.spec, t.batch.rows.all())
    release_result(t.first, t.analyst, t.reviewer, value="9.20", reason="Revised observation")
    supervisor = staff("supervisor", "delivery")
    StudyMember.objects.create(study=t.study, user=supervisor)
    policy()
    policy("grant")
    target = dict(
        study_id=t.study.pk,
        transfer_id=t.batch.pk,
        occurred_at=t.batch.prepared_at + timedelta(microseconds=1),
        reference="DELIVERED-84",
        reason="Delayed entry",
        confirmed=True,
    )
    for user in (t.manager, supervisor):
        with pytest.raises(PermissionDenied):
            services.record_prior_delivery(actor=user, **target)
    client.force_login(supervisor)
    denied(client.get(url("prior-delivery", t.batch)), t.batch.checksum)
    policy("grant", user=supervisor)
    assert client.get(url("download", t.batch)).url == url("detail", t.batch)
    services.record_prior_delivery(actor=supervisor, **target)
    assert client.get(url("download", t.batch)).content == original
    replacement = selectors.preview(supervisor, t.study)
    assert replacement.rows[0].previous == t.batch.rows.get()
    assert replacement.rows[0].cells["change"] == "CORRECTION"


@pytest.fixture
def delivered(ready):
    t = ready
    Shipment.objects.create(
        visit=t.visit,
        reference="EX-SHIP",
        dispatched_at=t.first.received_at - timedelta(hours=1),
        declared_by=t.manager,
    )
    release_result(t.second, t.analyst, t.reviewer)
    t.batch = services.prepare(**t.scope, token=selectors.preview(t.manager, t.study).token)
    t.target = dict(**t.scope, transfer_id=t.batch.pk)
    services.record_step(**t.target, action=State.SENT, reference="DELIVERY-89")
    t.csv = layout.verified_csv(t.batch, t.batch.rows.all())
    t.edc = layout.edc_bytes(t.batch, t.batch.rows.all())
    t.reply = f"transfer,release,status\r\n{t.batch},{t.released.pk},rejected\r\n".encode()
    t.receipt = (
        "profile,transfer,receipt,package_sha256,release,status\r\n"
        f"EDC1,{t.batch},742,{layout.checksum(t.edc)},{t.released.pk},rejected\r\n"
    ).encode()
    return t


@pytest.mark.django_db(transaction=True)
def test_transfer_queues_count_each_visible_study_once(
    delivered, policy, client, django_assert_max_num_queries
):
    t = delivered
    limited = staff("supervisor", "limited")
    other = make_visit(t.manager, limited, code="OPEN-02").participant.study
    for specimen in (t.first, t.second):
        release_result(specimen, t.analyst, t.reviewer, value="8.10", reason="Correction")
    policy()
    policy("grant")

    def sign_in(user):
        client.force_login(user)
        # Record the account's first What's new preference before its first dashboard read.
        assert client.get(reverse("whats-new")).status_code == 200

    def check(expected, *, supervisor):
        with django_assert_max_num_queries(25):
            dashboard = client.get(reverse("dashboard"))
        assert dashboard.status_code == 200
        assert len(dashboard.context["queues"]) == (16 if supervisor else 6)
        counts = {q["url"]: q["count"] for q in dashboard.context["queues"]}
        if supervisor:
            assert counts[reverse("alert-list")] == 0
        else:
            assert reverse("alert-list") not in counts
        for queue, studies in (
            ("setup", [other]),
            ("ready", expected),
            ("changed", expected),
            ("sent", expected),
        ):
            path = reverse("transfer-list", query={"queue": queue})
            assert counts[path] == len(studies)
            assert list(client.get(path).context["page_obj"]) == studies

    sign_in(limited)
    check([], supervisor=True)
    add_member(actor=t.approver, study_id=t.study.pk, user_id=limited.pk)
    check([], supervisor=True)
    policy("grant", user=limited)
    check([t.study], supervisor=True)
    sign_in(t.manager)
    check([t.study], supervisor=False)
    policy("revoke")
    check([], supervisor=False)


def test_historical_row_checks_the_result_study_independently(ready):
    t = ready
    supervisor = staff("supervisor")
    visit = make_visit(supervisor, t.manager, t.analyst, t.reviewer, code="OTHER-02")
    result = release_result(make_specimen(visit), t.analyst, t.reviewer)

    # Model a historical mismatch between the two independent foreign keys at insert time.
    plan = selectors.preview(t.manager, t.study)
    batch = Transfer.objects.create(
        specification=t.spec, prepared_by=t.manager, checksum=plan.digest
    )
    batch.rows.create(ordinal=1, cells=plan.rows[0].cells, result=result)
    services.record_step(**t.scope, transfer_id=batch.pk, action=State.SENT, reference="EX-1")
    changed = selectors.study_queue(t.manager).filter(**selectors.QUEUES["changed"])
    assert not changed.exists()
    assert not selectors.frozen_rows(t.manager, batch).get().release_changed

    other = visit.participant.study
    change_member(
        actor=supervisor,
        study_id=other.pk,
        user_id=t.manager.pk,
        expected_revision=other.members.get(user=t.manager).revision,
        reason="Transfer responsibility reassigned",
    )
    assert changed.get() == t.study
    assert selectors.delivery_history(t.manager, t.study).get().changed_since_delivery
    assert selectors.frozen_rows(t.manager, batch).get().release_changed


@pytest.mark.parametrize("edc", [False, True])
@pytest.mark.requirement("ACK-009", "TRF-008")
def test_archives_comparisons_and_exact_retries_follow_current_access(
    delivered, policy, edc, client, monkeypatch
):
    t = delivered
    content = t.receipt if edc else t.reply
    check = dict(**t.target, content=content, edc=edc)
    comparison, created = services.compare_acknowledgement(**check)
    assert created and comparison.rejected == comparison.missing == 1
    review = dict(**t.target, acknowledgement_id=comparison.pk, reason="Sponsor clarified")
    policy()
    policy("grant")
    client.force_login(t.manager)
    history = url("acknowledgement", t.batch, comparison)
    assert comparison.checksum.encode() in client.get(history).content
    policy("revoke")
    before = sheet(t.approver, t.study)
    assert before.counts["sent"] == before.counts["comparisons"] == 1
    assert not selectors.transfer_files(t.manager).exists()
    assert not selectors.frozen_rows(t.manager, t.batch).exists()
    assert not selectors.delivery_history(t.manager, t.study).exists()
    assert not selectors.unresolved_acknowledgements(t.manager, t.study).exists()
    assert not selectors.study_queue(t.manager).exists()
    private = (
        t.batch.checksum,
        layout.checksum(t.edc),
        comparison.checksum,
        t.released.value,
        "DELIVERY-89",
        "Sponsor clarified",
    )
    for path in (
        url("detail", t.batch),
        url("download", t.batch),
        url("edc-download", t.batch),
        url("response", t.batch),
        url("review", t.batch, comparison),
        history,
    ):
        denied(client.get(path), *private)
    denied(client.post(url("review", t.batch, comparison), {"reason": review["reason"]}), *private)
    with pytest.raises(PermissionDenied):
        services.review_acknowledgement(**review)
    for decision in (State.REJECTED, State.ACCEPTED):
        with pytest.raises(PermissionDenied):
            services.record_step(**t.target, action=decision, reference="REPLY", reason="Review")
    path = url("edc-compare" if edc else "compare", t.batch)
    with monkeypatch.context() as patch:
        patch.setattr(services, "checksum", lambda _: pytest.fail("Compared before access"))
        for body in (content, b"invalid"):
            response = client.post(path, {"file": SimpleUploadedFile("reply.csv", body)})
            denied(response, *private)
            assert not response.wsgi_request.FILES
            with pytest.raises(PermissionDenied):
                services.compare_acknowledgement(**{**check, "content": body})
    assert sheet(t.approver, t.study).token == before.token
    policy("grant")
    restored = sheet(t.approver, t.study)
    assert services.compare_acknowledgement(**check) == (comparison, False)
    assert client.post(path, {"file": SimpleUploadedFile("reply.csv", content)}).url == history
    assert sheet(t.approver, t.study).token == restored.token
    assert AuditEvent.objects.filter(action="transfer.compared").count() == 1
    services.review_acknowledgement(**review)
    services.record_step(**t.target, action=State.ACCEPTED, reference="REPLY")
    lock(t.approver, t.study)
    assert client.get(url("download", t.batch)).content == t.csv
    assert client.get(url("edc-download", t.batch)).content == t.edc
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 2
    assert b"Sponsor clarified" in client.get(history).content
    with pytest.raises(StudyLocked):
        services.compare_acknowledgement(**check)
    policy("revoke")
    denied(client.get(history), *private)
    denied(client.get(url("edc-download", t.batch)), *private)
    denied(client.post(url("response", t.batch), {"reference": "DELIVERY-89"}), *private)
    with pytest.raises(PermissionDenied):
        services.compare_acknowledgement(**check)
    assert Acknowledgement.objects.get() == comparison


def test_restoring_team_access_does_not_restore_the_export_grant(prepared, policy, client):
    t = prepared
    policy()
    policy("grant")
    client.force_login(t.manager)
    path = url("download", t.batch)
    original = client.get(path).content
    assert layout.checksum(original) == t.batch.checksum
    for revision in (1, 2):
        change_member(
            actor=t.approver,
            study_id=t.study.pk,
            user_id=t.manager.pk,
            expected_revision=revision,
            reason="Team review",
        )
        denied(client.get(path), t.batch.checksum, t.released.value)
        with pytest.raises(PermissionDenied):
            services.record_step(
                **t.scope, transfer_id=t.batch.pk, action=State.SENT, reference="SENT"
            )
    policy("grant")
    assert client.get(path).content == original


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("failure", ["form", "service", "locked"])
def test_revoke_before_error_response_suppresses_submitted_text_and_file_details(
    delivered, policy, client, monkeypatch, failure
):
    t = delivered
    policy()
    policy("grant")
    client.force_login(t.manager)
    original = services.record_step
    validate = forms.ResponseForm.is_valid

    def change_access(intent):
        try:
            if intent == "lock":
                original(**t.target, action=State.ACCEPTED, reference="Earlier response")
                lock(t.approver, t.study)
            else:
                policy("revoke")
        finally:
            connections.close_all()

    def check_form(form):
        valid = validate(form)
        if not valid:
            pool.submit(change_access, "revoke").result(timeout=15)
        return valid

    def check_response(**fields):
        if failure == "locked":
            pool.submit(change_access, "lock").result(timeout=15)
        try:
            return original(**fields)
        except ValidationError:
            pool.submit(change_access, "revoke").result(timeout=15)
            raise

    monkeypatch.setattr(forms.ResponseForm, "is_valid", check_form)
    monkeypatch.setattr(services, "record_step", check_response)
    data = {"reference": "PRIVATE-REPLY", "decision": "" if failure == "form" else "rejected"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        response = client.post(url("response", t.batch), data, headers={"X-VR-Form": "1"})
    denied(response, data["reference"], t.batch.checksum, str(t.batch))
    assert data["reference"] not in str(dict(client.session))
    assert not t.batch.events.filter(reference=data["reference"]).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("retry", [False, True])
def test_revocation_committing_ahead_of_writer_blocks_preparation_and_exact_retry(
    ready, policy, monkeypatch, retry
):
    t = ready
    policy()
    policy("grant")
    plan = selectors.preview(t.manager, t.study)
    if retry:
        batch = services.prepare(**t.scope, token=plan.token)
        target = dict(**t.scope, transfer_id=batch.pk)
        services.record_step(**target, action=State.SENT, reference="DELIVERY")
        reply = f"transfer,release,status\n{batch},{t.released.pk},accepted\n".encode()
        services.compare_acknowledgement(**target, content=reply)

    waiting = Event()
    lock_scope = permissions.lock_study_scope

    def about_to_lock(*args):
        waiting.set()
        return lock_scope(*args)

    def writer():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '10s'")
                # The revocation is still uncommitted when this request starts.
                assert permissions.transfer_studies(t.manager).get() == t.study
                if retry:
                    return services.compare_acknowledgement(**target, content=reply)
                return services.prepare(**t.scope, token=plan.token)
        finally:
            connections.close_all()

    monkeypatch.setattr(permissions, "lock_study_scope", about_to_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            policy("revoke")
            revision = StudyActivity.objects.get(study=t.study).revision
            result = pool.submit(writer)
            assert waiting.wait(timeout=10)
        with pytest.raises(PermissionDenied):
            result.result(timeout=15)
    assert StudyActivity.objects.get(study=t.study).revision == revision
    assert Transfer.objects.count() == Acknowledgement.objects.count() == int(retry)
