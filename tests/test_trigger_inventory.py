"""Recovery checks compare catalog definitions without exposing their contents."""

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

pytestmark = pytest.mark.django_db


def inventory(*args):
    output = StringIO()
    call_command("trigger_inventory", *args, stdout=output)
    return output.getvalue()


def test_migrated_history_trigger_and_repeatable_comparison(tmp_path):
    source = tmp_path / "source.jsonl"
    original = inventory()
    source.write_text(original, encoding="utf-8")
    rows = [json.loads(line) for line in original.splitlines()]
    keys = [(row["schema"], row["table"], row["trigger"]) for row in rows]
    assert keys == sorted(keys)
    assert ("public", "core_auditevent", "audit_immutable") in keys
    assert all("RI_ConstraintTrigger" not in row["trigger"] for row in rows)
    assert "Historical records cannot" not in original
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL search_path = public, pg_catalog")
        cursor.execute("CREATE TEMP TABLE scratch (id int)")
        cursor.execute("""
            CREATE TRIGGER scratch_trigger BEFORE DELETE ON scratch
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation()
        """)
        assert inventory("--check", str(source)) == "Trigger inventories match.\n"
        cursor.execute("SHOW search_path")
        assert cursor.fetchone() == ("public, pg_catalog",)


@pytest.mark.parametrize(
    "change",
    [
        "DROP TRIGGER example_guard ON example_history",
        "ALTER TABLE example_history DISABLE TRIGGER example_guard",
        "CREATE OR REPLACE TRIGGER example_guard BEFORE UPDATE ON example_history "
        "FOR EACH ROW EXECUTE FUNCTION example_rule('example argument')",
        "CREATE OR REPLACE FUNCTION example_rule() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RETURN OLD; END; $$",
    ],
)
def test_changed_restore_fails_comparison(tmp_path, change):
    source = tmp_path / "source.jsonl"
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE example_history (id int)")
        cursor.execute("""
            CREATE FUNCTION example_rule() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'example body'; END; $$
        """)
        cursor.execute("""
            CREATE TRIGGER example_guard BEFORE DELETE ON example_history
            FOR EACH ROW EXECUTE FUNCTION example_rule('example argument')
        """)
        original = inventory()
        assert "example_guard" in original
        assert "example body" not in original and "example argument" not in original
        source.write_text(original, encoding="utf-8")
        cursor.execute(change)
        with pytest.raises(CommandError, match="inventories differ"):
            inventory("--check", str(source))


def test_missing_or_empty_source_cannot_pass(tmp_path):
    source = tmp_path / "source.jsonl"
    with pytest.raises(CommandError, match="Cannot read"):
        inventory("--check", str(source))
    source.touch()
    with pytest.raises(CommandError, match="inventories differ"):
        inventory("--check", str(source))
