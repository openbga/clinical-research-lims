"""An open study can opt into kit queries exactly once."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse

from core.models import AuditEvent
from studies import services
from studies.locking import StudyLocked
from studies.models import LabKitUse

from .closeout_helpers import lock, sheet


def test_manager_enables_kits_once_with_an_attributed_reason(client, manager, study):
    client.force_login(manager)
    detail = reverse("study-detail", args=[study.pk])
    action = reverse("study-enable-lab-kits", args=[study.pk])
    assert not study.uses_lab_kits
    assert action in client.get(detail).content.decode()
    assert b"You cannot turn this setting off" in client.get(action).content
    assert client.post(action, {"reason": " "}).context["form"].has_error("reason")
    token = sheet(manager, study).token
    reason = "Sponsor supplies approved kits."
    assert client.post(action, {"reason": reason}).url == detail
    assert study.uses_lab_kits
    use = LabKitUse.objects.get(study=study)
    assert use.reason == reason and use.actor == manager and use.recorded_at
    event = AuditEvent.objects.get(action="study.lab_kits_enabled")
    assert event.object_type == "studies.study" and event.object_id == str(study.pk)
    assert event.reason == reason and event.actor == manager
    assert event.before == {"uses_lab_kits": False} and event.after == {"uses_lab_kits": True}
    content = client.get(detail).content.decode()
    assert action not in content and reason in content and "Laboratory kits enabled" in content
    assert client.get(action).url == detail
    stale = client.post(action, {"reason": "Second decision"})
    assert b"already uses laboratory kits" in stale.content and b"Second decision" in stale.content
    assert AuditEvent.objects.filter(action="study.lab_kits_enabled").count() == 1
    with pytest.raises(ValidationError, match="changed"):
        lock(manager, study, token)
    rows = LabKitUse.objects.filter(study=study)
    for mutate in (lambda: rows.update(reason="Replacement"), rows.delete):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            mutate()


def test_lab_kit_use_requires_manager_role_and_study_scope(client, closeout_team, staff):
    t = closeout_team
    action = reverse("study-enable-lab-kits", args=[t.study.pk])
    args = {"study_id": t.study.pk, "reason": "Kit supply agreed."}
    outsider = staff("outside", "study_manager")
    for user, status in ((t.analyst, 403), (t.portal, 403), (outsider, 404)):
        client.force_login(user)
        assert client.get(action).status_code == status
        assert client.post(action, {"reason": args["reason"]}).status_code == status
        with pytest.raises(PermissionDenied):
            services.enable_lab_kits(actor=user, **args)
    assert not t.study.uses_lab_kits
    assert services.enable_lab_kits(actor=t.supervisor, **args).uses_lab_kits


def test_kit_decision_validates_and_rolls_back_with_its_audit(manager, study, monkeypatch):
    for bad in ("  ", "x" * 501, "N\0", None):
        with pytest.raises(ValidationError, match="reason"):
            services.enable_lab_kits(actor=manager, study_id=study.pk, reason=bad)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit"):
        services.enable_lab_kits(actor=manager, study_id=study.pk, reason="Use laboratory stock.")
    assert not study.uses_lab_kits


def test_lock_prevents_enabling_kits_and_preserves_submitted_text(client, manager, study):
    client.force_login(manager)
    action = reverse("study-enable-lab-kits", args=[study.pk])
    lock(manager, study)
    assert action not in client.get(reverse("study-detail", args=[study.pk])).content.decode()
    reason = "Use laboratory stock."
    with pytest.raises(StudyLocked):
        services.enable_lab_kits(actor=manager, study_id=study.pk, reason=reason)
    response = client.post(action, {"reason": reason})
    assert b"Submitted text" in response.content and reason in response.content.decode()
    assert not study.uses_lab_kits
