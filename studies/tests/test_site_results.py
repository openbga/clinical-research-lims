"""Site publication is a separate decision from a portal grant or a release."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts import grant_ends
from core import release_signing
from core.models import AuditEvent
from results.services import review_result, submit_result
from results.site_results import has_site_results, hydrate_results, site_results
from results.tests.factories import release_result
from specimens.tests.factories import make_specimen
from studies import masking
from studies import site_results as sharing
from studies.locking import StudyLocked
from studies.models import SiteRecipientDecision, SiteTestDecision, StudyActivity, Visit
from studies.tests.closeout_helpers import lock, sheet
from studies.tests.factories import make_visit
from studies.tests.test_masking import permission
from studies.tests.test_visit_status import change


def publish(t, shown=True, *, code="MX1", version=0, **kwargs):
    return sharing.set_visibility(
        **t.scope,
        test_code=code,
        shown=shown,
        reason="Study agreement",
        expected_revision=version,
        **kwargs,
    )


def name(t, granted=True, *, version=0, **kwargs):
    return sharing.set_recipient(
        **t.scope,
        study_site_id=t.study.study_sites.get(site=t.site).pk,
        user_id=t.portal.pk,
        granted=granted,
        reason=" Investigator list ",
        expected_revision=version,
        **kwargs,
    )


@pytest.mark.requirement("SIT-001")
def test_named_recipient_and_test_are_both_required_and_limited_to_the_pair(closeout_received):
    t = closeout_received
    assert not has_site_results(t.portal)
    assert not site_results(t.portal).exists()
    assert sharing.recipient_choices(t.manager, t.study.pk) == [
        (t.study.study_sites.get(), t.portal)
    ]
    recipient = name(t, last_day=grant_ends.today())
    assert recipient.last_day == grant_ends.today()
    assert recipient.reason == "Investigator list"
    assert has_site_results(t.portal)
    assert not site_results(t.portal).exists()
    assert not sharing.recipient_choices(t.manager, t.study.pk)
    decision = publish(t)
    assert {r.test_code for r in sharing.test_choices(t.manager, t.study.pk)} == {"MX2"}

    # Even a whole-organization portal grant cannot substitute for a second decision.
    second_site = t.site.client.sites.create(name="West", code="OTHER")
    grant = t.portal.portal_access
    grant.whole_organization = True
    grant.save()
    other = make_visit(t.supervisor, t.analyst, site=second_site, study=t.study)
    release_result(make_specimen(other, barcode="OTHER-A"), t.analyst, t.supervisor)
    other = make_visit(t.supervisor, t.analyst, site=t.site, code="TRIAL-02")
    release_result(make_specimen(other, barcode="OTHER-B"), t.analyst, t.supervisor)
    sharing.set_visibility(
        actor=t.supervisor,
        study_id=other.participant.study_id,
        test_code="MX1",
        shown=True,
        reason="Share",
        expected_revision=0,
    )
    row = site_results(t.portal).get()
    assert row.release_id == t.release.pk
    hydrate_results([row])
    assert row.release.reported.display_value == "64.0900 AU"
    assert row.signature is None

    hidden = publish(t, False, version=decision.pk)
    assert not site_results(t.portal).exists()
    publish(t, version=hidden.pk)
    removed = name(t, False, version=recipient.pk)
    assert not has_site_results(t.portal) and not site_results(t.portal).exists()
    assert not sharing.recipient_history(t.manager, t.study.pk).filter(effective=True).exists()
    assert AuditEvent.objects.get(action="study.site_recipient_removed").after == {
        "decision": removed.pk
    }


def test_staff_and_portal_agree_on_latest_release_while_correction_is_pending(
    closeout_received, staff, client
):
    t = closeout_received
    url = reverse("result-detail", args=[t.line.pk])
    client.force_login(t.supervisor)
    assert b"No result visible to sites" in client.get(url).content
    publish(t)
    name(t)
    submit_result(
        actor=t.analyst,
        specimen_id=t.line.pk,
        expected_revision=1,
        value="5.70",
        qc="pass",
        reason="Rechecked",
    )
    assert site_results(t.portal).get().release_id == t.release.pk
    assert b"Recipients can see revision 1" in client.get(url).content
    review_result(
        actor=t.supervisor, specimen_id=t.line.pk, expected_revision=2, decision="release"
    )
    assert site_results(t.portal).get().release_revision == 2
    assert b"Recipients can see revision 2" in client.get(url).content
    release_signing.save_rule(
        actor=staff("owner", "admin"),
        enabled=True,
        expected_revision=0,
        reason="Signed releases only",
    )
    assert not site_results(t.portal).exists()
    assert b"No result visible to sites" in client.get(url).content


@pytest.mark.requirement("SIT-003")
def test_masking_hides_in_same_transaction_without_copying_the_private_reason(closeout_received):
    t = closeout_received
    publish(t)
    name(t)
    t.manager.user_permissions.add(permission())
    action = dict(actor=t.manager, study_id=t.study.pk, intent="protect", test_code="MX1")
    protection = masking.decide(
        **action, token=masking.confirmation_token(**action), reason="Restricted explanation"
    )
    assert not site_results(t.portal).exists()
    hidden = sharing.visibility_history(t.supervisor, t.study.pk).get(current=True)
    assert hidden.protection == protection and not hidden.shown
    assert hidden.reason == "Test protected"
    assert AuditEvent.objects.get(action="study.site_test_hidden").after == {"decision": hidden.pk}
    with pytest.raises(ValidationError, match="protected"):
        publish(t, version=hidden.pk)


@pytest.mark.requirement("MSK-011", "SIT-003")
def test_protection_audit_failure_preserves_site_visibility_until_retry(
    closeout_received, monkeypatch
):
    t = closeout_received
    shown = publish(t)
    name(t)
    t.manager.user_permissions.add(permission())
    action = dict(actor=t.manager, study_id=t.study.pk, intent="protect", test_code="MX1")
    token = masking.confirmation_token(**action)
    assert site_results(t.portal).get().release_id == t.release.pk

    def fail(**kwargs):
        assert kwargs["action"] == "study.test_protected"
        assert AuditEvent.objects.filter(action="study.site_test_hidden").exists()
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(masking, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            masking.decide(**action, token=token, reason="Restrict access")

    assert not t.study.protected_tests.exists()
    assert SiteTestDecision.objects.get(study=t.study) == shown
    assert not AuditEvent.objects.filter(action="study.site_test_hidden").exists()
    assert site_results(t.portal).get().release_id == t.release.pk

    protection = masking.decide(**action, token=token, reason="Restrict access")
    assert not site_results(t.portal).exists()
    hidden = SiteTestDecision.objects.get(study=t.study, shown=False)
    assert hidden.protection == protection
    assert AuditEvent.objects.get(action="study.site_test_hidden").after == {"decision": hidden.pk}
    assert AuditEvent.objects.get(action="study.test_protected").after == {
        "protection": protection.pk
    }


@pytest.mark.requirement("SIT-023", "SIT-025")
def test_scope_stale_settings_and_permanent_decisions(closeout_team, staff):
    t = closeout_team
    for actor in (t.analyst, t.portal, staff("unassigned", "supervisor")):
        with pytest.raises(PermissionDenied):
            sharing.visibility_history(actor, t.study.pk)
        with pytest.raises(PermissionDenied):
            sharing.set_visibility(
                actor=actor,
                study_id=t.study.pk,
                test_code="MX1",
                shown=True,
                reason="Attempt",
                expected_revision=0,
            )
        with pytest.raises(PermissionDenied):
            sharing.set_recipient(
                actor=actor,
                study_id=t.study.pk,
                study_site_id=t.study.study_sites.get().pk,
                user_id=t.portal.pk,
                granted=True,
                reason="Attempt",
                expected_revision=0,
            )
    with pytest.raises(ValidationError):
        publish(t, code="DRAFT")
    with pytest.raises(ValidationError):
        name(t, last_day=grant_ends.today() - timedelta(days=1))
    decision = publish(t)
    with pytest.raises(ValidationError, match="changed"):
        name(t, expected_visibility=0)
    name(t)
    with pytest.raises(ValidationError, match="changed"):
        publish(t, False, version=decision.pk, expected_recipients=0)
    with pytest.raises(ValidationError, match="changed"):
        name(t, False)
    for model in (SiteTestDecision, SiteRecipientDecision):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.update(reason="Rewrite")
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.all().delete()


@pytest.mark.requirement("SIT-029")
def test_expired_renewal_does_not_revive_the_original_grant(closeout_received):
    t = closeout_received
    publish(t)
    grant = name(t)
    assert site_results(t.portal).get().release_id == t.release.pk
    SiteRecipientDecision.objects.create(
        study_site=grant.study_site,
        user=t.portal,
        actor=t.manager,
        reason="Expired",
        ends_at=timezone.now() - timedelta(days=1),
        granted=True,
        revision=2,
    )
    assert not has_site_results(t.portal)
    assert not site_results(t.portal).exists()
    assert sharing.recipient_choices(t.manager, t.study.pk)


@pytest.mark.requirement("SIT-026")
def test_locked_study_allows_only_restrictions(closeout_team):
    t = closeout_team
    change(t.manager, t.visit, Visit.Status.CANCELLED)
    before = sheet(t.manager, t.study)
    shown = publish(t)
    grant = name(t)
    with pytest.raises(ValidationError, match="changed"):
        lock(t.manager, t.study, before.token)
    lock(t.manager, t.study)
    hidden = publish(t, False, version=shown.pk)
    t.portal.portal_access.sites.clear()
    removed = name(t, False, version=grant.pk)
    with pytest.raises(StudyLocked):
        publish(t, version=hidden.pk)
    with pytest.raises(StudyLocked):
        name(t, version=removed.pk)


@pytest.mark.requirement("SIT-028")
@pytest.mark.parametrize(
    ("first", "second", "action"),
    [
        (name, publish, "study.site_test_shown"),
        (publish, name, "study.site_recipient_added"),
    ],
    ids=["show-test", "add-recipient"],
)
def test_failed_audit_rolls_back_sharing_until_retry(
    closeout_received, monkeypatch, first, second, action
):
    t = closeout_received
    original = first(t)
    revision = StudyActivity.objects.get(study=t.study).revision
    events = AuditEvent.objects.filter(action=action)
    record = sharing.record_event

    def failed(**kwargs):
        assert kwargs["action"] == action
        record(**kwargs)
        raise RuntimeError("Audit failed")

    with monkeypatch.context() as patch:
        patch.setattr(sharing, "record_event", failed)
        with pytest.raises(RuntimeError, match="Audit failed"):
            second(t)

    assert not events.exists()
    assert [*SiteTestDecision.objects.all(), *SiteRecipientDecision.objects.all()] == [original]
    assert StudyActivity.objects.get(study=t.study).revision == revision
    assert not site_results(t.portal).exists()

    decision = second(t)
    assert SiteTestDecision.objects.count() == SiteRecipientDecision.objects.count() == 1
    assert StudyActivity.objects.get(study=t.study).revision == revision + 1
    assert site_results(t.portal).get().release_id == t.release.pk
    event = events.get()
    assert event.actor == decision.actor == t.supervisor
    assert event.study == t.study and event.after == {"decision": decision.pk}
    assert not event.before and not event.reason


@pytest.mark.requirement("SIT-027")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("other_change", ["show-test", "add-recipient"])
def test_two_managers_cannot_change_the_same_settings(closeout_received, other_change):
    t = closeout_received
    start = Barrier(2)
    revision = StudyActivity.objects.get(study=t.study).revision

    def show_test():
        return sharing.set_visibility(
            actor=t.manager,
            study_id=t.study.pk,
            test_code="MX1",
            shown=True,
            reason="Publish",
            expected_revision=0,
            expected_recipients=0,
        )

    def supervisor_change():
        if other_change == "show-test":
            return publish(t, code="MX2", expected_recipients=0)
        return name(t, expected_visibility=0)

    def attempt(save):
        try:
            start.wait(timeout=10)
            return save()
        except ValidationError as error:
            assert "changed" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [show_test, supervisor_change]))

    assert results.count(None) == 1
    winner = results[0] or results[1]
    assert [*SiteTestDecision.objects.all(), *SiteRecipientDecision.objects.all()] == [winner]
    assert StudyActivity.objects.get(study=t.study).revision == revision + 1
    shown, added = "study.site_test_shown", "study.site_recipient_added"
    event = AuditEvent.objects.get(action__in=[shown, added])
    assert event.actor == winner.actor and event.after == {"decision": winner.pk}
    assert event.action == (shown if isinstance(winner, SiteTestDecision) else added)
    assert not site_results(t.portal).exists()


@pytest.mark.requirement("SIT-024")
def test_grant_requires_current_directory_and_confirmed_label(closeout_team):
    t = closeout_team
    with pytest.raises(ValidationError, match="changed"):
        name(t, expected_label="Obsolete site label")
    t.portal.portal_access.sites.clear()
    with pytest.raises(ValidationError, match="current access"):
        name(t)
    t.portal.portal_access.sites.add(t.site)
    t.site.is_active = False
    t.site.save()
    with pytest.raises(ValidationError, match="active site"):
        name(t)
    assert not SiteRecipientDecision.objects.exists()


@pytest.mark.django_db
def test_signature_drift_hides_only_the_affected_release(client, monkeypatch):
    from django.core.management import call_command

    from accounts.models import User
    from results import signatures
    from results.models import TestRequest

    monkeypatch.setenv("DEMO_PASSWORD", token_urlsafe(24))
    call_command("seed_demo", verbosity=0)
    row = TestRequest.objects.get(specimen__barcode="AUR-001-A")
    original = signatures._facts

    def drift(request, review):
        facts = original(request, review)
        if request.pk == row.pk:
            facts["value"] = "0.00"
        return facts

    monkeypatch.setattr(signatures, "_facts", drift)
    client.force_login(User.objects.get(username="demo_client"))
    page = client.get(reverse("portal-results"))
    assert page.status_code == 200 and b"1.40 AU" not in page.content
    assert b"4.16 AU" in page.content
    visit = client.get(reverse("portal-visit", args=[row.specimen.visit_id]))
    assert visit.status_code == 200 and b"1.40 AU" not in visit.content
    assert client.get(reverse("portal-result", args=[row.pk])).status_code == 404
    client.force_login(User.objects.get(username="demo_reviewer"))
    staff_page = client.get(reverse("result-request-detail", args=[row.pk]))
    assert b"No result visible to sites" in staff_page.content
    assert b"Signature mismatch" in staff_page.content


@pytest.mark.parametrize(
    ("lang", "show", "published", "released_from", "details"),
    [
        (
            "es",
            "Mostrar a los centros",
            "Los destinatarios pueden ver la revisión 1",
            "Liberado desde",
            "Detalles del resultado",
        ),
        (
            "de",
            "Für Prüfzentren anzeigen",
            "Empfänger können Revision 1 sehen",
            "Freigegeben ab",
            "Ergebnisdetails",
        ),
        (
            "fr",
            "Afficher pour les centres",
            "Les destinataires peuvent voir la révision 1",
            "Libéré à partir du",
            "Détails du résultat",
        ),
    ],
)
def test_translated_study_and_portal_pages(
    closeout_received, client, settings, lang, show, published, released_from, details
):
    t = closeout_received
    publish(t)
    name(t)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = lang
    client.force_login(t.supervisor)
    assert show in client.get(reverse("study-site-results", args=[t.study.pk])).content.decode()
    assert published in client.get(reverse("result-detail", args=[t.line.pk])).content.decode()
    client.force_login(t.portal)
    assert released_from in client.get(reverse("portal-results")).content.decode()
    row = t.line.test_requests.get()
    record = client.get(reverse("portal-result", args=[row.pk])).content.decode()
    assert details in record and "64.0900 AU" in record
