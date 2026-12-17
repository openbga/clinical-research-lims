"""Restore checks include withdrawn files and historical logos, without printing file details."""

import json
from hashlib import sha256
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

from attachments.models import Attachment, AttachmentBlob
from attachments.services import attach, withdraw_attachment
from core.models import LabLogo

from .conftest import SAMPLES, png_file

pytestmark = pytest.mark.django_db


def inventory(*args):
    output = StringIO()
    call_command("file_inventory", *args, stdout=output)
    return output.getvalue()


def store(kind, actor, data, *, pk=None, size=None, checksum=None, missing_blob=False):
    fields = {
        "pk": pk,
        "uploaded_by": actor,
        "size": size or len(data),
        "sha256": checksum or sha256(data).hexdigest(),
        "content_type": "image/png",
    }
    if kind == "logos":
        return LabLogo.objects.create(
            **fields, image=data, width=40, height=30, filename="private.png"
        )
    file = Attachment.objects.create(
        **fields,
        owner_type="clients.client",
        owner_id="42",
        original_name="private.png",
        extension="png",
    )
    if not missing_blob:
        AttachmentBlob.objects.create(attachment=file, data=data)
    return file


def test_compare_all_files_including_withdrawals_and_old_logos(supervisor, clinic, tmp_path):
    first, second = attach(actor=supervisor, owner=clinic, files=[png_file(), png_file("b.png")])
    withdraw_attachment(actor=supervisor, attachment_id=first.pk, reason="Duplicate")
    logo = store("logos", supervisor, SAMPLES["photo.png"])
    source = tmp_path / "source.json"
    source.write_text(inventory(), encoding="utf-8")
    files = f"{first.pk}:{first.sha256}\n{second.pk}:{second.sha256}\n"
    logos = f"{logo.pk}:{logo.sha256}\n"
    assert json.loads(source.read_text(encoding="utf-8")) == {
        "attachments": {"count": 2, "sha256": sha256(files.encode()).hexdigest()},
        "logos": {"count": 1, "sha256": sha256(logos.encode()).hexdigest()},
    }
    assert inventory("--check", str(source)) == "File inventories match.\n"


@pytest.mark.parametrize("kind", ["attachments", "logos"])
def test_missing_or_replaced_file_with_matching_checksum_fails_comparison(kind, agent, tmp_path):
    source = tmp_path / "source.json"
    with transaction.atomic():
        original = store(kind, agent, b"original")
        source.write_text(inventory(), encoding="utf-8")
        transaction.set_rollback(True)
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))
    store(kind, agent, b"replaced", pk=original.pk)
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))


@pytest.mark.parametrize(
    ("kind", "damage"),
    [
        ("attachments", {"missing_blob": True}),
        ("attachments", {"size": 1}),
        ("attachments", {"checksum": "0" * 64}),
        ("logos", {"size": 1}),
        ("logos", {"checksum": "0" * 64}),
    ],
)
def test_damage_prevents_baseline_without_disclosing_details(kind, damage, agent):
    record = store(kind, agent, b"private bytes", **damage)
    output = StringIO()
    with pytest.raises(CommandError, match=kind) as error:
        call_command("file_inventory", stdout=output, stderr=output)
    assert not output.getvalue()
    assert "private" not in str(error.value)
    assert record.sha256 not in str(error.value)


def test_empty_archive_requires_a_matching_inventory(tmp_path):
    source = tmp_path / "source.json"
    with pytest.raises(CommandError, match="Cannot read"):
        inventory("--check", str(source))
    source.write_text(inventory(), encoding="utf-8")
    assert inventory("--check", str(source)) == "File inventories match.\n"
    with source.open("a", encoding="utf-8") as stream:
        stream.write("extra")
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))


def test_blob_without_attachment_prevents_baseline():
    # The foreign key is deferred until commit. Discard the incomplete restore.
    with transaction.atomic():
        AttachmentBlob.objects.create(attachment_id=42, data=b"orphan")
        with pytest.raises(CommandError, match="attachments"):
            inventory()
        transaction.set_rollback(True)
