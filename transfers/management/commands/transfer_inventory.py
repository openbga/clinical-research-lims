"""Compare frozen sponsor CSVs, events and row links across a backup and restore."""

import json
from datetime import UTC
from hashlib import sha256
from pathlib import Path

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Prefetch

from core.concurrency import one_reading
from transfers.layout import checksum, csv_bytes
from transfers.models import Event, Specification, Transfer, TransferRow


def _event_inventory():
    digest = sha256()
    count = 0
    for event in Event.objects.order_by("pk").iterator():
        # One JSON array per line keeps even multiline references and reasons distinct.
        row = [
            event.pk,
            event.transfer_id,
            event.actor_id,
            event.recorded_at.astimezone(UTC).isoformat(),
            event.occurred_at.astimezone(UTC).isoformat() if event.occurred_at else None,
            event.action,
            event.reference,
            event.reason,
        ]
        digest.update((json.dumps(row, separators=(",", ":")) + "\n").encode("ascii"))
        count += 1
    return {"events": count, "events_sha256": digest.hexdigest()}


def _row_link_inventory():
    # CSV cells retain their original text even if a restored foreign key differs.
    links = TransferRow.objects.order_by("pk").values_list(
        "pk", "transfer_id", "ordinal", "result_id", "previous_id"
    )
    digest = sha256()
    count = 0
    for link in links.iterator():
        digest.update((json.dumps(link, separators=(",", ":")) + "\n").encode("ascii"))
        count += 1
    return {"rows": count, "row_links_sha256": digest.hexdigest()}


@one_reading()
def transfer_inventory(*, include_events=False, include_row_links=False):
    # Read only frozen inputs. Fetch specifications separately so a missing one
    # cannot silently exclude a transfer through an inner join.
    batches = (
        Transfer.objects.order_by("pk")
        .only("specification", "checksum")
        .prefetch_related(
            Prefetch("specification", queryset=Specification.objects.only("columns")), "rows"
        )
    )
    archive = sha256()
    count = 0
    for batch in batches.iterator(chunk_size=20):
        try:
            digest = checksum(csv_bytes(batch.specification, batch.rows.all()))
        except ObjectDoesNotExist, ValidationError, AttributeError, KeyError, TypeError, ValueError:
            # A malformed field or missing key may contain private study data.
            raise CommandError("Cannot reproduce a frozen sponsor file.") from None
        if digest != batch.checksum:
            raise CommandError("A frozen sponsor file differs from its saved checksum.")
        archive.update(f"{batch.pk}:{digest}\n".encode("ascii"))
        count += 1
    inventory = {"transfers": count, "sha256": archive.hexdigest()}
    if include_events:
        inventory.update(_event_inventory())
    if include_row_links:
        inventory.update(_row_link_inventory())
    return json.dumps(inventory) + "\n"


class Command(BaseCommand):
    help = "Verify all frozen sponsor files and print or compare their combined digest."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", type=Path, metavar="FILE", help="Compare with the pre-backup inventory."
        )
        parser.add_argument(
            "--include-events",
            action="store_true",
            help="Include handoffs, voids and sponsor replies. Use the same option with --check.",
        )
        parser.add_argument(
            "--include-row-links",
            action="store_true",
            help="Hash row IDs, positions and links to transfers, results and previous rows. "
            "Use the same option with --check.",
        )

    def handle(self, *args, check=None, include_events=False, include_row_links=False, **options):
        current = transfer_inventory(
            include_events=include_events, include_row_links=include_row_links
        )
        if check is None:
            self.stdout.write(current)
            return
        try:
            expected = check.read_text(encoding="utf-8")
        except OSError, UnicodeError:
            raise CommandError("Cannot read the source transfer inventory.") from None
        if current != expected:
            raise CommandError("Transfer inventories differ. Check the backup and restore.")
        self.stdout.write("Transfer inventories match.")
