"""Revision and audit history for sponsor transfer specifications."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections

from core.models import AuditEvent
from studies.models import StudyActivity, StudyMember
from transfers import services
from transfers.layout import DEFAULT_HEADERS
from transfers.models import Specification, Transfer
from transfers.selectors import preview

from .conftest import configure, staff

pytestmark = pytest.mark.django_db


def revise(team, actor, codes, reason):
    return services.save_specification(
        actor=actor,
        study_id=team.study.pk,
        expected_version=1,
        headers=DEFAULT_HEADERS,
        test_codes=codes,
        reason=reason,
    )


def specification_audits():
    return AuditEvent.objects.filter(action="transfer.specification")


def assert_revision(team, actor, codes, reason):
    original, revised = Specification.objects.order_by("version")
    assert original == team.spec and original.test_codes == {"MX1": "A1", "MX2": "A2"}
    assert revised.study == team.study and revised.version == 2
    assert (revised.created_by, revised.test_codes, revised.reason) == (actor, codes, reason)
    audits = specification_audits()
    assert audits.count() == 2
    assert audits.get(object_id=str(original.pk)).actor == original.created_by
    audit = audits.get(object_id=str(revised.pk))
    assert audit.actor == actor and audit.study_id == team.study.pk
    assert audit.object_type == "transfers.specification"
    assert audit.after == {"study": team.study.pk, "version": 2}
    assert not audit.before and not audit.reason


@pytest.mark.requirement("TRF-014")
def test_revision_rechecks_role_and_study_access(ready):
    StudyMember.objects.filter(study=ready.study, user=ready.manager).update(is_active=False)
    for actor in (ready.analyst, ready.manager):
        with pytest.raises(PermissionDenied):
            revise(ready, actor, {"MX1": "B1", "MX2": "B2"}, "Revised mapping")
    assert Specification.objects.get() == ready.spec
    assert specification_audits().get().object_id == str(ready.spec.pk)


@pytest.mark.requirement("TRF-017")
def test_changing_only_an_unused_code_still_invalidates_the_preview(ready):
    old = preview(ready.manager, ready.study)
    revised = configure(ready, version=1, codes={"MX1": "A1", "MX2": "B2"})
    current = preview(ready.manager, ready.study)
    assert current.digest == old.digest
    with pytest.raises(ValidationError, match="latest rows"):
        services.prepare(**ready.scope, token=old.token)
    assert not Transfer.objects.exists()
    batch = services.prepare(**ready.scope, token=current.token)
    assert batch.specification == revised and batch.checksum == old.digest


@pytest.mark.django_db(transaction=True)
@pytest.mark.requirement("TRF-020")
def test_competing_specification_edits_save_one_version_and_its_audit(ready):
    other = staff("supervisor")
    StudyMember.objects.create(study=ready.study, user=other)
    edits = [
        (ready.manager, {"MX1": "B1", "MX2": "B2"}, "Second mapping"),
        (other, {"MX1": "C1", "MX2": "C2"}, "Alternative mapping"),
    ]
    start = Barrier(2, timeout=10)

    def compete(edit):
        try:
            start.wait()
            revise(ready, *edit)
            return edit
        except ValidationError as error:
            assert "specification changed" in str(error)
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, edits))
    (winner,) = [edit for edit in outcomes if edit is not None]
    assert_revision(ready, *winner)


@pytest.mark.requirement("TRF-021")
def test_specification_retry_after_audit_failure(ready, monkeypatch):
    activity = StudyActivity.objects.get(study=ready.study)
    revision = activity.revision
    before = preview(ready.manager, ready.study)
    codes = {"MX1": "B1", "MX2": "B2"}
    reason = "Updated sponsor codes"
    record = services.record_event

    def fail_after_write(**kwargs):
        record(**kwargs)
        raise RuntimeError("audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_after_write)
        with pytest.raises(RuntimeError, match="audit failure"):
            revise(ready, ready.manager, codes, reason)
    activity.refresh_from_db()
    assert activity.revision == revision
    assert Specification.objects.get() == ready.spec
    assert specification_audits().get().object_id == str(ready.spec.pk)
    assert preview(ready.manager, ready.study).token == before.token

    revise(ready, ready.manager, codes, reason)
    activity.refresh_from_db()
    assert activity.revision == revision + 1
    assert_revision(ready, ready.manager, codes, reason)
    assert preview(ready.manager, ready.study).rows[0].cells["test"] == "B1"
