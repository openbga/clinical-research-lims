"""A manager sees evidence and can make one current, attributable masking decision."""

from secrets import token_urlsafe

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from core.page_docs import documentation_for_route
from results.instruments import check_file
from results.tests.factories import instrument_file
from studies import masking, protocols, services
from studies.models import Requirement, StudyMember, Visit
from studies.tests.factories import make_visit
from transfers.models import State
from transfers.services import compare_acknowledgement, record_step

from .closeout_helpers import lock, prepare
from .test_masking import decide, permission
from .test_visit_status import change


def link(study, intent="", target=None):
    if not intent:
        return reverse("study-masking", args=[study.pk])
    return reverse(f"study-masking-{intent}", args=[study.pk, target.pk])


def proof(client, path):
    response = client.get(path)
    assert response.status_code == 200
    return response.context["form"]["token"].value()


def save(client, path, reason):
    return client.post(path, {"token": proof(client, path), "reason": reason})


def page_and_help(response, route):
    # Only the exact static guide may repeat labels hidden from the live page.
    before, rest = response.content.decode().split("<template data-vr-documentation-source>")
    guide, after = rest.split("</template>", 1)
    assert guide == render_to_string(
        "documentation/content.html", {"page_documentation": documentation_for_route(route)}
    )
    return before + after, guide


def main_content(response):
    return response.content.split(b"<main", 1)[1].split(b"</main>", 1)[0]


def assert_no_decision_form(response):
    assert response.status_code == 200
    assert "form" not in response.context
    assert "recipient" not in response.context and "test_code" not in response.context
    main = main_content(response)
    assert b"<form" not in main and b'type="submit"' not in main
    assert b'<form class="vr-form' not in response.content
    for field in ("reason", "token", "confirm_password", "confirm_code"):
        assert f'name="{field}"' not in response.content.decode()


@pytest.fixture
def console(closeout_team, client):
    t = closeout_team
    t.manager.user_permissions.add(permission())
    client.force_login(t.manager)
    t.path = link(t.study)
    t.test = t.visit.requirements().get(test_code="MX1")
    t.protect = link(t.study, "protect", t.test)
    t.grant = link(t.study, "grant", t.analyst)
    t.revoke = link(t.study, "revoke", t.analyst)
    return t


def test_authorized_links_decisions_and_manager_only_history(console, client):
    t = console
    t.analyst.first_name = "Example"
    t.analyst.last_name = "Reader"
    t.analyst.save(update_fields=["first_name", "last_name"])
    for name, record in [
        ("study-detail", t.study),
        ("protocol-detail", t.visit.plan.protocol),
        ("study-closeout", t.study),
    ]:
        assert f'href="{t.path}"' in client.get(reverse(name, args=[record.pk])).content.decode()
    page = client.get(t.path)
    assert "no-store" in page["Cache-Control"]
    assert b"No protected tests" in page.content and b"No access decisions" in page.content
    assert t.protect in page.content.decode() and t.grant in page.content.decode()
    assert t.revoke not in page.content.decode()
    assert b"Example Reader" in page.content and t.analyst.email not in page.content.decode()
    assert page.context["active_grants"] == 0
    assert set(
        AccessRecord.objects.filter(
            request_ref=page["X-Request-ID"], object_id=str(t.study.pk), object_type="studies.study"
        ).values_list("kind", flat=True)
    ) == {AccessKind.RECORD, AccessKind.HISTORY}
    dialog = client.get(t.grant, headers={"X-VR-Form": "1"})
    assert b"data-vr-form-page" in dialog.content and b"<!doctype html>" not in dialog.content
    assert b"Example Reader" in dialog.content and t.analyst.email not in dialog.content.decode()
    assert b"including earlier records" in dialog.content and b"protected later" in dialog.content
    assert b"Analyst" in dialog.content and b"instrument and sponsor files" in dialog.content
    assert b"data-vr-keep" not in dialog.content
    assert AccessRecord.objects.filter(
        request_ref=dialog["X-Request-ID"], kind=AccessKind.RECORD, object_id=str(t.study.pk)
    ).exists()
    assert save(client, t.grant, "Private approval").url == t.path
    assert masking.granted_studies(t.analyst).get() == t.study
    page = client.get(t.path)
    assert page.context["active_grants"] == 1 and t.revoke in page.content.decode()
    assert t.grant not in page.content.decode()
    proposal = client.get(t.protect)
    assert b"cannot be undone" in proposal.content and b"MX1" in proposal.content
    assert b"including archives" in proposal.content and t.study.code in proposal.content.decode()
    assert save(client, t.protect, "Private selection").url == t.path
    assert t.study.protected_tests.get().test_code == "MX1"
    assert save(client, t.revoke, "Private withdrawal").url == t.path
    page = client.get(t.path)
    assert b"No active grants" in page.content and b"Revoked" in page.content
    assert t.protect not in page.content.decode() and t.grant in page.content.decode()
    assert t.revoke not in page.content.decode() and t.analyst.email not in page.content.decode()
    assert [row["reason"] for row in page.context["history"]] == [
        "Private withdrawal",
        "Private selection",
        "Private approval",
    ]
    content = page.content.decode()
    assert "Result access granted · analyst" in content and "Recorded by lead" in content
    assert "Test protected · MX1" in content and "Result access revoked · analyst" in content
    assert (
        content.index("Private approval")
        < content.index("Private selection")
        < content.index("Private withdrawal")
    )
    assert "Private" not in str(dict(client.session))
    client.force_login(t.supervisor)
    for name, record in [
        ("study-detail", t.study),
        ("protocol-detail", t.visit.plan.protocol),
        ("study-closeout", t.study),
    ]:
        response = client.get(reverse(name, args=[record.pk]))
        content = response.content.decode()
        assert t.path not in content and "Private" not in content
        if name == "study-detail":
            # The published schedule shows all test codes. History cannot identify which
            # one is protected, even if the reader can see the schedule.
            schedule = render_to_string(
                "studies/schedule.html",
                {
                    "protocol": response.context["schedule"],
                    "plans": response.context["plans"],
                    "selected": response.context["selected"],
                    "can_edit": response.context["can_edit_schedule"],
                    "amendment": response.context["draft"],
                    "overview": True,
                },
            ).strip()
            assert "MX1" in schedule and "MX2" in schedule and schedule in content
            remaining = content.replace(schedule, "", 1)
            assert "Test protected" in remaining and "Result access revoked" in remaining
            assert "MX1" not in remaining and "Result access granted" in remaining


def test_revoking_before_protection_keeps_ordinary_file_access(closeout_received, client):
    t = closeout_received
    t.manager.user_permissions.add(permission())
    receipt, _ = check_file(
        **t.scope, content=instrument_file("UNKNOWN,MX1,AU,1.0,pass,", study=t.study.code)
    )
    prepare(t)
    record_step(**t.target, action=State.SENT, reference="EX-SENT")
    decide(t, "grant", user=t.supervisor)
    client.force_login(t.supervisor)
    files = {}
    for name, item in [("instrument-download", receipt), ("transfer-download", t.batch)]:
        path = reverse(name, args=[item.pk])
        response = client.get(path)
        assert response.status_code == 200
        files[path] = response.content

    client.force_login(t.manager)
    revoke = link(t.study, "revoke", t.supervisor)
    warning = client.get(revoke, headers={"X-VR-Form": "1"}).content.decode()
    assert f"End the grant for {t.supervisor.username} in {t.study.code}." in warning
    assert "If the study has protected tests, a new grant is required" in warning
    assert "open instrument and sponsor files. Earlier downloads cannot be recalled." in warning
    assert save(client, revoke, "Withdraw advance approval").url == link(t.study)
    assert not masking.granted_studies(t.supervisor).exists()
    assert not t.study.protected_tests.exists()
    client.force_login(t.supervisor)
    for path, content in files.items():
        assert client.get(path).content == content
    decide(t)
    for path in files:
        assert client.get(path).status_code == 404
    decide(t, "grant", user=t.supervisor)
    for path, content in files.items():
        assert client.get(path).content == content


@pytest.mark.requirement("MSK-001")
def test_manager_role_capability_scope_and_target_are_all_required(console, client, staff):
    t = console
    wrong = staff("other", "supervisor")
    shared = staff("shared", "admin")
    shared.credentials_locked = True
    shared.save(update_fields=["credentials_locked"])
    for user in (wrong, t.analyst, shared, t.portal):
        user.user_permissions.add(permission())
    admin = staff("admin", "admin")
    old = proof(client, t.grant)
    prior = AccessRecord.objects.count()
    for user, status in [
        (t.supervisor, 403),
        (t.analyst, 403),
        (admin, 403),
        (shared, 403),
        (t.portal, 403),
        (wrong, 404),
    ]:
        client.force_login(user)
        for path in (t.path, t.protect, t.grant, t.revoke):
            assert client.get(path, headers={"X-VR-Form": "1"}).status_code == status
        denied = client.post(t.grant, {"token": old, "reason": "Restricted text"})
        assert denied.status_code == status and b"Restricted text" not in denied.content
    assert AccessRecord.objects.count() == prior
    admin.user_permissions.add(permission())
    client.force_login(admin)
    page = client.get(t.path)
    assert page.status_code == 200
    assert {row.pk for row in page.context["eligible"]} == {t.supervisor.pk, t.analyst.pk}
    for target in (admin, shared, t.portal, wrong, t.manager):
        path = link(t.study, "grant", target)
        assert path not in page.content.decode() and client.get(path).status_code == 404
    other = make_visit(admin, code="ELSEWHERE")
    assert client.get(link(t.study, "protect", other.requirements().first())).status_code == 404
    assert client.get(t.revoke).status_code == 404
    assert not t.study.result_access_decisions.exists()


@pytest.mark.confirmation
@pytest.mark.requirement("MSK-004")
def test_every_action_requires_current_proof_without_echoing_it(closeout_team, client):
    t = closeout_team
    secret = token_urlsafe(26)
    t.manager.set_password(secret)
    t.manager.save(update_fields=["password"])
    t.manager.user_permissions.add(permission())
    for intent, target in [
        ("protect", t.visit.requirements().first()),
        ("grant", t.analyst),
        ("revoke", t.analyst),
    ]:
        client.logout()
        client.force_login(t.manager)
        path = link(t.study, intent, target)
        token = proof(client, path)
        payload = {"token": token, "reason": "Independent review"}
        refusal = client.post(path, payload)
        assert refusal.status_code == 200 and b"Your password" in refusal.content
        assert b"Independent review" in refusal.content and refusal.context["form"].errors
        assert proof(client, path) == token
        saved = client.post(path, {**payload, "confirm_password": secret})
        assert saved.status_code == 302 and saved.url == link(t.study)
        assert secret not in str(dict(client.session))
        assert client.get(path).status_code == 404
    assert t.study.protected_tests.count() == 1
    assert list(
        t.study.result_access_decisions.order_by("revision").values_list("granted", flat=True)
    ) == [True, False]


@pytest.mark.requirement("MSK-006")
def test_invalid_stale_and_withdrawn_permissions_never_supply_a_new_confirmation(console, client):
    t = console
    token = proof(client, t.grant)
    invalid = client.post(t.grant, {"token": token, "reason": "A" * 501})
    assert "reason" in invalid.context["form"].errors and b"A" * 501 in invalid.content
    assert invalid.context["form"]["token"].value() == token
    assert not t.study.result_access_decisions.exists()
    payload = {"token": token, "reason": "Review <private>", "confirm_password": token_urlsafe(20)}
    t.analyst.first_name = "Revised"
    t.analyst.save(update_fields=["first_name"])
    other = link(t.study, "grant", t.supervisor)
    for path in (other, t.grant, t.protect):
        stale = client.post(path, payload, headers={"X-VR-Form": "1"})
        assert stale.status_code == 200 and b"Decision not saved" in stale.content
        assert (
            b"Review &lt;private&gt;" in stale.content
            and b"Review current settings" in stale.content
        )
        assert b'name="token"' not in stale.content and b"Revised" not in stale.content
        assert payload["confirm_password"] not in stale.content.decode()
    assert not t.study.result_access_decisions.exists() and not t.study.protected_tests.exists()
    opened = proof(client, t.protect)
    assert save(client, t.grant, "Changed readers").status_code == 302
    stale = client.post(t.protect, {**payload, "token": opened})
    assert b"Decision not saved" in stale.content and not t.study.protected_tests.exists()
    opened = proof(client, t.revoke)
    t.manager.user_permissions.clear()
    denied = client.post(t.revoke, {**payload, "token": opened})
    assert denied.status_code == 403 and b"private&gt;" not in denied.content
    assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert t.study.result_access_decisions.get().granted


def test_validation_rechecks_eligibility_and_manager_access_before_redisplay(
    console, client, monkeypatch
):
    from studies.forms import MaskingForm

    t = console
    t.analyst.username = "withdrawn-reader"
    t.analyst.first_name = "Withheld"
    t.analyst.save(update_fields=["username", "first_name"])
    initial = proof(client, t.grant)
    original = MaskingForm.is_valid

    def deactivate_on_error(form):
        t.analyst.is_active = False
        t.analyst.save(update_fields=["is_active"])
        return original(form)

    monkeypatch.setattr(MaskingForm, "is_valid", deactivate_on_error)
    refused = client.post(t.grant, {"reason": "", "token": initial})
    assert b"Decision not saved" in refused.content and b'name="token"' not in refused.content
    page, guide = page_and_help(refused, "study-masking-grant")
    assert "<dt>Study-wide access</dt>" in guide and "Study-wide access" not in page
    assert "Decision not saved" in page and f'href="{t.path}">Review current settings' in page
    assert_no_decision_form(refused)
    for value in (
        initial,
        t.analyst.username,
        t.analyst.first_name,
        t.analyst.email,
        t.test.test_code,
    ):
        assert value not in refused.content.decode()
    assert f'href="{t.grant}"' not in refused.content.decode()
    assert f'action="{t.grant}"' not in refused.content.decode()
    assert client.get(t.grant).status_code == 404

    def remove_authority_on_error(form):
        t.manager.user_permissions.clear()
        return original(form)

    monkeypatch.setattr(MaskingForm, "is_valid", remove_authority_on_error)
    denied = client.post(t.protect, {"reason": "x" * 501, "token": proof(client, t.protect)})
    assert denied.status_code == 403 and b"x" * 501 not in denied.content
    assert t.test.test_code not in denied.content.decode() and b'name="token"' not in denied.content
    assert client.get(t.protect).status_code == 403
    assert not t.study.result_access_decisions.exists() and not t.study.protected_tests.exists()


def test_amendment_publication_reminds_managers_without_disclosing_settings(console, client, staff):
    t = console
    decide(t)
    draft = protocols.amend_protocol(
        **t.scope, source_id=t.study.current_protocol().pk, label="2", reason="Review schedule"
    )
    path = reverse("protocol-publish", args=[draft.pk])
    for actor in (t.manager, t.supervisor):
        client.force_login(actor)
        for response in (client.get(path, headers={"X-VR-Form": "1"}), client.post(path, {})):
            assert response.status_code == 200
            assert b"Existing visits keep their original versions." in response.content
            assert (
                b"Review any new codes for separate protection after publication."
                in response.content
            )
            assert t.path not in response.content.decode()
            assert b"MX1" not in response.content and b"Review completed" not in response.content
    for actor, status in [(staff("other", "supervisor"), 404), (t.analyst, 403), (t.portal, 403)]:
        client.force_login(actor)
        assert client.get(path).status_code == status
        assert client.post(path, {"expected_revision": 1, "reason": "Ready"}).status_code == status
    assert t.study.current_protocol() != draft


def test_amendments_keep_exact_published_spellings_and_old_codes_once(console, client):
    t = console
    draft = protocols.amend_protocol(
        **t.scope, source_id=t.study.current_protocol().pk, label="2", reason="Add local codes"
    )
    plan = draft.plans.get()
    for revision, (original, replacement) in enumerate([("MX1", "mx1"), ("MX2", "NEW/02")], 1):
        item = plan.requirements.get(test_code=original)
        protocols.save_requirement(
            **t.scope,
            protocol_id=draft.pk,
            plan_id=plan.pk,
            requirement_id=item.pk,
            expected_revision=revision,
            specimen_type=item.specimen_type,
            test_code=replacement,
            unit=item.unit,
            reason="Review local codes",
        )
    draft_item = plan.requirements.get(test_code="NEW/02")
    path = link(t.study, "protect", draft_item)
    assert client.get(path).status_code == 404 and b"NEW/02" not in client.get(t.path).content
    amendment = client.get(reverse("protocol-detail", args=[draft.pk]))
    assert b"separate protection after publication" in amendment.content
    protocols.publish_protocol(**t.scope, protocol_id=draft.pk, expected_revision=3, reason="Ready")
    page = client.get(t.path)
    rows = list(page.context["published"])
    assert [row["test_code"] for row in rows] == list(
        masking.available_tests(t.manager, t.study.pk)
    )
    assert len(rows) == 3 and "MX2" in {row["test_code"] for row in rows}
    for row in rows:
        item = Requirement.objects.get(pk=row["requirement_id"])
        assert item.test_code == row["test_code"]
        action = link(t.study, "protect", item)
        assert item.test_code not in action and action in page.content.decode()
        assert item.test_code in client.get(action).content.decode()
    assert save(client, t.protect, "Same local code").status_code == 302
    assert (
        client.get(link(t.study, "protect", plan.requirements.get(test_code="mx1"))).status_code
        == 404
    )
    assert [row["test_code"] for row in client.get(t.path).context["published"]] == [
        "MX2",
        "NEW/02",
    ]


@pytest.mark.requirement("MSK-007")
def test_expired_approval_and_inactive_recipient_while_locked(console, client):
    t = console
    assert save(client, t.grant, "Initial permission").status_code == 302
    for revision in (1, 2):
        services.change_member(
            actor=t.manager,
            study_id=t.study.pk,
            user_id=t.analyst.pk,
            expected_revision=revision,
            reason="Assignment review",
        )
        page = client.get(t.path)
        assert b"New grant required" in page.content and page.context["active_grants"] == 0
        assert b"New grant required" in main_content(page)
        assert (t.grant in page.content.decode()) is (revision == 2)
    assert save(client, t.grant, "Fresh approval").status_code == 302
    assert client.get(t.path).context["active_grants"] == 1
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    t.supervisor.username = "eligible-reader"
    t.supervisor.save(update_fields=["username"])
    grant = link(t.study, "grant", t.supervisor)
    approval = proof(client, grant)
    pending = proof(client, t.protect)
    revoke = proof(client, t.revoke)
    lock(t.manager, t.study)
    assert client.get(t.path).context["active_grants"] == 1
    t.analyst.is_active = False
    t.analyst.save(update_fields=["is_active"])
    locked = client.get(t.path)
    assert b"Study locked" in locked.content and b"Account inactive" in locked.content
    assert t.revoke in locked.content.decode() and t.grant not in locked.content.decode()
    page, guide = page_and_help(locked, "study-masking")
    assert "Study locked" in page and "Account inactive" in page
    for label in ("Published tests", "Eligible accounts", "Protect test", "Grant access"):
        assert f'<span class="vr-help-ui">{label}</span>' in guide
        assert label not in page
    assert f'href="{t.revoke}"' in page and "Revoke access" in page
    assert locked.context["published"] is None and locked.context["eligible"] is None
    assert_no_decision_form(locked)
    for value in (
        "published-heading",
        "eligible-heading",
        f"{t.path}protect/",
        f"{t.path}grant/",
        t.supervisor.username,
        t.analyst.email,
        "MX1",
        "MX2",
        pending,
        approval,
        revoke,
    ):
        assert value not in locked.content.decode()
    assert client.get(t.protect).status_code == 404
    assert client.get(t.grant).status_code == 404
    assert client.get(grant).status_code == 404
    for path, token in [(t.protect, pending), (grant, approval), (t.revoke, revoke)]:
        rejected = client.post(path, {"token": token, "reason": "Pending"})
        assert b"Decision not saved" in rejected.content and b'name="token"' not in rejected.content
        assert b"Decision not saved" in main_content(rejected)
        assert_no_decision_form(rejected)
        for value in (token, t.test.test_code, t.supervisor.username, t.analyst.username):
            assert value not in rejected.content.decode()
    assert not t.study.protected_tests.exists()
    assert not t.study.result_access_decisions.filter(user=t.supervisor).exists()
    inactive = client.get(t.revoke)
    assert b"Account inactive" in inactive.content and b"Account inactive" in main_content(inactive)
    assert save(client, t.revoke, "Confirmed inactive").status_code == 302
    revoked = client.get(t.path)
    assert b"Revoked" in revoked.content and b"Revoked" in main_content(revoked)
    assert not t.study.result_access_decisions.latest("revision").granted


def test_closeout_counts_comparisons_even_without_the_transfer_link(closeout_received, client):
    t = closeout_received
    t.manager.user_permissions.add(permission())
    prepare(t)
    record_step(**t.target, action=State.SENT, reference="EX-SENT")
    compare_acknowledgement(**t.target, content=t.reply.replace(b"accepted", b"rejected"))
    compare_acknowledgement(**t.target, content=t.reply + t.reply.splitlines(keepends=True)[1])
    decide(t)
    path = reverse("study-closeout", args=[t.study.pk])
    queue = reverse(
        "transfer-study", args=[t.study.pk], query={"review": "yes"}, fragment="transfers-heading"
    )
    for actor, granted in [(t.manager, False), (t.supervisor, False), (t.supervisor, True)]:
        if granted:
            decide(t, "grant", user=actor)
        client.force_login(actor)
        page = client.get(path)
        row = next(
            item for item in page.context["checks"] if item.title == "Acknowledgements to review"
        )
        assert row.count == 2
        assert row.follow_up == (
            "Data managers review each comparison with the sponsor. "
            "One transfer can have several comparisons."
        )
        assert row.follow_up.encode() in page.content
        assert row.url == (queue if granted else "")
        assert (f'href="{queue}"' in page.content.decode()) is granted
    assert list(client.get(queue).context["batches"]) == [t.batch]


def test_closeout_counts_every_hidden_file_and_grants_restore_links(closeout_received, client):
    t = closeout_received
    t.manager.user_permissions.add(permission())
    prepare(t)
    decide(t)
    client.force_login(t.supervisor)
    overview = reverse("study-detail", args=[t.study.pk])
    closeout = reverse("study-closeout", args=[t.study.pk])
    transfers = reverse("transfer-study", args=[t.study.pk])
    for intent, granted in [(None, False), ("grant", True), ("revoke", False)]:
        if intent:
            decide(t, intent, user=t.supervisor)
        page = client.get(closeout)
        checks = {item.title: item for item in page.context["checks"]}
        assert checks["Prepared files"].count == checks["Releases without acceptance"].count == 1
        assert not page.context["sheet"].ready and b'name="token"' not in page.content
        assert b"64.0900" not in page.content and b"MX1" not in page.content
        for response in [page, client.get(overview)]:
            assert (transfers in response.content.decode()) is granted


@pytest.mark.django_db(transaction=True)
def test_panels_page_independently_with_a_fixed_query_budget(
    console, staff, client, django_assert_max_num_queries
):
    from studies.masking_views import PAGE_SIZE

    t = console
    draft = protocols.amend_protocol(
        **t.scope, source_id=t.study.current_protocol().pk, label="2", reason="More local codes"
    )
    plan = draft.plans.get()
    count = PAGE_SIZE + 1
    codes = [f"CODE-{i:03}" for i in range(count * 2)]
    Requirement.objects.bulk_create(
        Requirement(
            plan=plan,
            test_code=code,
            storage_condition="ambient",
            specimen_type="Matrix",
            unit="AU",
        )
        for code in codes
    )
    protocols.publish_protocol(
        **t.scope, protocol_id=draft.pk, expected_revision=draft.revision, reason="New local codes"
    )
    users = [staff(f"reader-{n:03}", "analyst") for n in range(count * 2)]
    StudyMember.objects.bulk_create(StudyMember(study=t.study, user=account) for account in users)
    for account, code in zip(users[:count], codes[:count], strict=True):
        decide(t, "grant", user=account)
        decide(t, "protect", test_code=code)
    first = client.get(t.path)
    keys = ["protected", "published", "decisions", "eligible", "history"]
    for key in keys:
        assert len(first.context[key]) == PAGE_SIZE
        assert f"?{key}=2#{key}-heading" in first.content.decode()
    assert first.content.count(b"vr-pagination") == len(keys)
    with django_assert_max_num_queries(38):
        page = client.get(t.path, {"published": 2, "history": 2})
    assert page.status_code == 200
    assert page.context["active_grants"] == count
    for key in keys:
        assert page.context[key].number == (2 if key in {"published", "history"} else 1)
    assert not set(row["test_code"] for row in page.context["published"]).intersection(
        row["test_code"] for row in first.context["published"]
    )
    assert "published=2&amp;history=2&amp;eligible=2#eligible-heading" in page.content.decode()
    assert all(
        row["recorded_at"] < first.context["history"][-1]["recorded_at"]
        for row in page.context["history"]
    )
