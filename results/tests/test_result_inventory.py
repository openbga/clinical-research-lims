"""A restore must preserve the whole history, even when row counts still match."""

import json
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from secrets import token_urlsafe
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from core import release_signing
from results.models import Decision, Quality
from results.services import request_repeat, review_result, submit_result
from results.tests.factories import release_result, worker

pytestmark = pytest.mark.django_db


def inventory(*args):
    output = StringIO()
    call_command("result_inventory", *args, stdout=output)
    return output.getvalue()


def test_counts_released_returned_and_held_revisions_without_printing_records(team, tmp_path):
    release_result(team.specimen, team.analyst, team.reviewer)
    scope = {"actor": team.analyst, "specimen_id": team.specimen.pk, "value": "1.500"}
    submit_result(**scope, qc=Quality.PASS, expected_revision=1, reason="Private correction")
    review_result(
        actor=team.reviewer,
        specimen_id=team.specimen.pk,
        decision=Decision.RETURN,
        expected_revision=2,
        reason="Private review\nΔ",
    )
    submit_result(**scope, qc=Quality.HOLD, expected_revision=2, reason="Private hold")
    request_repeat(
        actor=team.analyst,
        request_id=team.specimen.test_requests.get().pk,
        expected_revision=3,
        category="other",
        note="Private reason",
    )
    source = tmp_path / "source.json"
    source.write_text(inventory(), encoding="utf-8")
    data = json.loads(source.read_text(encoding="utf-8"))
    assert set(data) == {"results", "reviews", "repeats", "signatures"}
    for key, count in (("results", 3), ("reviews", 2), ("repeats", 1), ("signatures", 0)):
        digest = data[key]["sha256"]
        assert data[key] == {"count": count, "sha256": bytes.fromhex(digest).hex()}
        assert len(digest) == 64
    assert inventory("--check", str(source)) == "Result inventories match.\n"


def test_restore_check_detects_a_missing_signature_without_printing_signed_facts(team, tmp_path):
    password = token_urlsafe(20)
    team.reviewer.set_password(password)
    team.reviewer.save()
    release_signing.save_rule(
        actor=worker("admin"), enabled=True, expected_revision=0, reason="Require signing"
    )
    entry = submit_result(
        actor=team.analyst,
        specimen_id=team.specimen.pk,
        expected_revision=0,
        value="1.0200",
        qc="pass",
    )
    source = tmp_path / "signed.json"
    with transaction.atomic():
        review = review_result(
            actor=team.reviewer,
            specimen_id=team.specimen.pk,
            expected_revision=1,
            decision="release",
            confirm_password=password,
        )
        source.write_text(inventory(), encoding="utf-8")
        transaction.set_rollback(True)

    # Simulate a restore of the exact release without its signature.
    with patch("django.utils.timezone.now", return_value=review.reviewed_at):
        review.result = entry
        review.save(force_insert=True)
    saved = source.read_text(encoding="utf-8")
    assert "1.0200" not in saved and team.reviewer.username not in saved
    before, after = json.loads(saved), json.loads(inventory())
    assert before.pop("signatures")["count"] == 1
    assert after.pop("signatures")["count"] == 0
    assert before == after
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))


@pytest.mark.parametrize(
    ("group", "field", "value"),
    [
        ("results", "decimal_places", 1),
        ("results", "number", Decimal("3.400000000001")),
        ("reviews", "reviewer", None),
    ],
)
def test_changed_history_with_identical_ids_counts_and_times(team, tmp_path, group, field, value):
    source = tmp_path / "source.json"
    with transaction.atomic():
        entry = release_result(team.specimen, team.analyst, team.reviewer, value="3.40")
        review = entry.review
        source.write_text(inventory(), encoding="utf-8")
        transaction.set_rollback(True)

    # Recreate the restore without editing any append-only record.
    if group == "results":
        setattr(entry, field, value)
    else:
        review.reviewer = worker("reviewer", "other-reviewer")
    with patch("django.utils.timezone.now", return_value=entry.entered_at):
        entry.save(force_insert=True)
    with patch("django.utils.timezone.now", return_value=review.reviewed_at):
        review.save(force_insert=True)

    before = json.loads(source.read_text(encoding="utf-8"))
    after = json.loads(inventory())
    assert before[group].pop("sha256") != after[group].pop("sha256")
    assert before == after
    output = StringIO()
    with pytest.raises(CommandError) as error:
        call_command("result_inventory", "--check", str(source), stdout=output, stderr=output)
    assert str(error.value) == "Result inventories differ. Check the backup and restore."
    assert not output.getvalue()


def test_empty_history_still_requires_a_matching_source(tmp_path):
    source = tmp_path / "source.json"
    with pytest.raises(CommandError, match="Cannot read"):
        inventory("--check", str(source))
    source.touch()
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))
    empty = {"count": 0, "sha256": sha256(b"").hexdigest()}
    assert json.loads(inventory()) == {
        "results": empty,
        "reviews": empty,
        "repeats": empty,
        "signatures": empty,
    }
