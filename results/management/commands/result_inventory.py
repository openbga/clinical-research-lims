"""Compare all result revisions and independent decisions across a backup and restore."""

import json
from hashlib import sha256
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.concurrency import one_reading
from results.models import Result, ResultReview


def _inventory(model):
    # Include every stored field, with raw foreign keys and no joins. Keep the exact
    # Decimal and timestamp (including microseconds) as text in each JSON line.
    digest = sha256()
    count = 0
    for row in model.objects.order_by("pk").values().iterator():
        line = json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)
        digest.update((line + "\n").encode("ascii"))
        count += 1
    return {"count": count, "sha256": digest.hexdigest()}


@one_reading()
def result_inventory():
    return json.dumps({"results": _inventory(Result), "reviews": _inventory(ResultReview)}) + "\n"


class Command(BaseCommand):
    help = "Print or compare counts and digests of all result revisions and review decisions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", type=Path, metavar="FILE", help="Compare with the pre-backup inventory."
        )

    def handle(self, *args, check=None, **options):
        current = result_inventory()
        if check is None:
            self.stdout.write(current)
            return
        try:
            expected = check.read_text(encoding="utf-8")
        except OSError, UnicodeError:
            raise CommandError("Cannot read the source result inventory.") from None
        if current != expected:
            raise CommandError("Result inventories differ. Check the backup and restore.")
        self.stdout.write("Result inventories match.")
