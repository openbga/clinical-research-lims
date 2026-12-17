"""Compare frozen sponsor CSVs and their history across a backup and restore."""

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


def _digest_line(values):
    # Keep column order and multiline text, ignoring the order of test code keys.
    return (json.dumps(values, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _specification_inventory():
    # Include versions that have never been used to prepare a file.
    digest = sha256()
    count = 0
    for spec in Specification.objects.order_by("pk").iterator():
        row = [
            spec.pk,
            spec.study_id,
            spec.version,
            spec.columns,
            spec.test_codes,
            spec.reason,
            spec.created_by_id,
            spec.created_at.astimezone(UTC).isoformat(),
        ]
        digest.update(_digest_line(row))
        count += 1
    return {"specifications": count, "specifications_sha256": digest.hexdigest()}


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
        digest.update(_digest_line(row))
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
        digest.update(_digest_line(link))
        count += 1
    return {"rows": count, "row_links_sha256": digest.hexdigest()}


@one_reading()
def transfer_inventory(
    *, include_events=False, include_row_links=False, include_specifications=False
):
    # Read only frozen inputs. Fetch specifications separately so a missing one
    # cannot silently exclude a transfer through an inner join.
    batches = Transfer.objects.order_by("pk").prefetch_related(
        Prefetch("specification", queryset=Specification.objects.only("columns")), "rows"
    )
    if not include_specifications:
        batches = batches.only("specification", "checksum")
    preparations = sha256()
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
        if include_specifications:
            preparation = [
                batch.pk,
                batch.specification_id,
                batch.prepared_by_id,
                batch.prepared_at.astimezone(UTC).isoformat(),
            ]
            preparations.update(_digest_line(preparation))
        count += 1
    inventory = {"transfers": count, "sha256": archive.hexdigest()}
    if include_events:
        inventory.update(_event_inventory())
    if include_row_links:
        inventory.update(_row_link_inventory())
    if include_specifications:
        inventory.update(_specification_inventory())
        inventory["preparations_sha256"] = preparations.hexdigest()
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
        parser.add_argument(
            "--include-specifications",
            action="store_true",
            help="Hash specification versions, transfer links, preparers and preparation times. "
            "Use the same option with --check.",
        )

    def handle(self, *args, check=None, **options):
        current = transfer_inventory(
            include_events=options["include_events"],
            include_row_links=options["include_row_links"],
            include_specifications=options["include_specifications"],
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
