"""Compare PostgreSQL trigger metadata across a backup and restore."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction


def trigger_inventory():
    with transaction.atomic(), connection.cursor() as cursor:
        # Deparse with the same name qualification on both databases. Roll back
        # SET LOCAL even when called inside an existing transaction.
        cursor.execute("SET LOCAL search_path = pg_catalog")
        cursor.execute("""
            SELECT n.nspname, c.relname, t.tgname, t.tgenabled,
                   encode(sha256(convert_to(pg_get_triggerdef(t.oid), 'UTF8')), 'hex'),
                   encode(sha256(convert_to(pg_get_functiondef(t.tgfoid), 'UTF8')), 'hex')
            FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE NOT t.tgisinternal AND c.relpersistence <> 't'
        """)
        rows = cursor.fetchall()
        transaction.set_rollback(True)

    if not rows:
        raise CommandError("No non-internal triggers found. Check the database and migrations.")
    # Sort independently of database collation. One line per trigger keeps diffs local.
    return "".join(
        json.dumps(
            {
                "schema": schema,
                "table": table,
                "trigger": trigger,
                "enabled": enabled,
                "trigger_sha256": trigger_hash,
                "function_sha256": function_hash,
            }
        )
        + "\n"
        for schema, table, trigger, enabled, trigger_hash, function_hash in sorted(rows)
    )


class Command(BaseCommand):
    help = "Print a PostgreSQL trigger inventory or check it against a pre-backup inventory."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", type=Path, metavar="FILE", help="Fail if the inventory differs from FILE."
        )

    def handle(self, *args, check=None, **options):
        current = trigger_inventory()
        if check is None:
            self.stdout.write(current)
            return
        try:
            expected = check.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise CommandError("Cannot read the source trigger inventory.") from error
        if current != expected:
            raise CommandError(
                "Trigger inventories differ. Save the restored inventory and compare the files."
            )
        self.stdout.write("Trigger inventories match.")
