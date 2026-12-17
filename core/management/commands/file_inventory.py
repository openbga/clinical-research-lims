"""Compare stored attachments and laboratory logos across a backup and restore."""

import json
from hashlib import sha256
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from core.concurrency import one_reading

# Hash in PostgreSQL so file contents stay in the database. A full join also
# exposes missing blobs and blobs without a corresponding attachment.
ATTACHMENTS = """
    SELECT a.id, a.size = octet_length(b.data), a.sha256, encode(sha256(b.data), 'hex')
    FROM attachments_attachment a
    FULL JOIN attachments_attachmentblob b ON b.attachment_id = a.id
    ORDER BY a.id
"""
LOGOS = """
    SELECT id, size = octet_length(image), sha256, encode(sha256(image), 'hex')
    FROM core_lablogo
    ORDER BY id
"""


def _summary(kind, query):
    archive = sha256()
    count = 0
    with connection.chunked_cursor() as cursor:
        cursor.execute(query)
        for pk, size_matches, stored, actual in cursor:
            if not size_matches or stored != actual:
                raise CommandError(f"Check {kind} for missing data or a size or checksum mismatch.")
            archive.update(f"{pk}:{actual}\n".encode("ascii"))
            count += 1
    return {"count": count, "sha256": archive.hexdigest()}


@one_reading()
def file_inventory():
    inventory = {
        "attachments": _summary("attachments", ATTACHMENTS),
        "logos": _summary("logos", LOGOS),
    }
    return json.dumps(inventory) + "\n"


class Command(BaseCommand):
    help = "Verify all stored attachments and logos and print or compare their inventories."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", type=Path, metavar="FILE", help="Compare with the pre-backup inventory."
        )

    def handle(self, *args, check=None, **options):
        current = file_inventory()
        if check is None:
            self.stdout.write(current)
            return
        try:
            with check.open(encoding="utf-8") as source:
                expected = source.read(len(current) + 1)
        except OSError, UnicodeError:
            raise CommandError("Cannot read the source file inventory.") from None
        if current != expected:
            raise CommandError("File inventories differ. Check the backup and restore.")
        self.stdout.write("File inventories match.")
