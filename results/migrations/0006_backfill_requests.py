"""Derive requests without writing to any existing history table."""

from django.db import migrations


def backfill(apps, schema_editor):
    # The insert trigger is already live. A concurrent legacy writer commits both
    # the specimen and its request, or neither. Keep its request ID on a conflict.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO results_testrequest (specimen_id, requirement_id)
                SELECT s.id, s.requirement_id FROM specimens_specimen s
                JOIN studies_visit v ON v.id = s.visit_id
                JOIN studies_requirement r ON r.id = s.requirement_id
                    AND r.plan_id = v.plan_id AND r.specimen_type = s.specimen_type
                    AND r.container_id IS NULL
                WHERE s.parent_id IS NULL
                ORDER BY s.id
            ON CONFLICT (specimen_id, requirement_id) DO NOTHING
            """
        )
        # Equality plus the unique pair means exactly one request per old line,
        # and none for extras or children. No grouping until the rollout is complete.
        cursor.execute(
            """
            SELECT EXISTS (SELECT 1 FROM studies_requirement WHERE container_id IS NOT NULL)
                OR EXISTS (
                    SELECT 1 FROM specimens_specimen s
                    LEFT JOIN results_testrequest q ON q.specimen_id = s.id
                    WHERE s.requirement_id IS DISTINCT FROM q.requirement_id
                        OR (s.parent_id IS NOT NULL AND q.id IS NOT NULL)
                )
            """
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "Cannot match every expected container to one original test. "
                "Check the visit plans and container types before retrying this upgrade."
            )
        # Observations may predate the original format trigger. Check the exact
        # requirement as well as the code, without reporting any study data.
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM results_result observation
                WHERE NOT EXISTS (
                    SELECT 1 FROM results_testrequest q
                    JOIN studies_requirement r ON r.id = q.requirement_id
                    WHERE q.specimen_id = observation.specimen_id
                        AND r.test_code = observation.test_code AND r.unit = observation.unit
                        AND (
                            (r.result_format = 'numeric' AND observation.number IS NOT NULL)
                            OR (r.result_format = 'qualitative' AND observation.qualitative ~ '[^[:space:]]')
                            OR (r.result_format = 'coded' AND observation.code <> ''
                                AND observation.code = ANY(r.allowed_codes))
                        )
                )
            )
            """
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "Cannot match every result to its original test. "
                "Check historical test codes, units and formats before retrying this upgrade."
            )


class Migration(migrations.Migration):
    dependencies = [("results", "0005_test_requests")]
    # Leave all derived rows in place for old writers until 0005 drops the table.
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
