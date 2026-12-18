import json
from hashlib import sha256
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.concurrency import one_reading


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


class HistoryInventoryCommand(BaseCommand):
    """Compare whole tables of records in one snapshot, without printing individual rows."""

    label: str
    tables: dict

    @one_reading()
    def inventory(self):
        return json.dumps({key: _inventory(model) for key, model in self.tables.items()}) + "\n"

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", type=Path, metavar="FILE", help="Compare with the pre-backup inventory."
        )

    def handle(self, *args, check=None, **options):
        current = self.inventory()
        if check is None:
            self.stdout.write(current)
            return
        try:
            with check.open(encoding="utf-8") as source:
                expected = source.read(len(current) + 1)
        except OSError, UnicodeError:
            raise CommandError(f"Cannot read the source {self.label} inventory.") from None
        if current != expected:
            raise CommandError(
                f"{self.label.capitalize()} inventories differ. Check the backup and restore."
            )
        self.stdout.write(f"{self.label.capitalize()} inventories match.")
