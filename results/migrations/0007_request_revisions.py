"""Switch the revision key and its guards together, after the singleton backfill."""

from django.db import migrations, models

GUARDS = """
-- A decision and an entry must see each other even before revision one.
-- Take the same request lock, then read its latest decision in a fresh statement.
CREATE FUNCTION results_require_open_request(target bigint) RETURNS void AS $$
BEGIN
    PERFORM 1 FROM results_testrequest WHERE id = target FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Result does not match the original requirement';
    END IF;
    IF (SELECT action FROM results_requestdisposition
        WHERE request_id = target ORDER BY sequence DESC LIMIT 1) = 'close' THEN
        RAISE EXCEPTION 'Reopen the request before recording a result or review';
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION results_check_requirement() RETURNS trigger AS $$
DECLARE
    target bigint;
BEGIN
    SELECT q.id INTO target FROM results_testrequest q
    JOIN studies_requirement r ON r.id = q.requirement_id
    WHERE q.specimen_id = NEW.specimen_id AND r.test_code = NEW.test_code AND r.unit = NEW.unit
        AND (
            (r.result_format = 'numeric' AND NEW.number IS NOT NULL)
            OR (r.result_format = 'qualitative' AND NEW.qualitative ~ '[^[:space:]]')
            OR (r.result_format = 'coded' AND NEW.code <> '' AND NEW.code = ANY(r.allowed_codes))
        );
    PERFORM results_require_open_request(target);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION results_check_review_request() RETURNS trigger AS $$
DECLARE
    target bigint;
BEGIN
    SELECT q.id INTO target FROM results_result observation
    JOIN results_testrequest q ON q.specimen_id = observation.specimen_id
    JOIN studies_requirement r ON r.id = q.requirement_id AND r.test_code = observation.test_code
    WHERE observation.id = NEW.result_id AND observation.qc = 'pass';
    PERFORM results_require_open_request(target);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER result_review_request BEFORE INSERT ON results_resultreview
    FOR EACH ROW EXECUTE FUNCTION results_check_review_request();

DROP TRIGGER request_disposition_pending ON results_requestdisposition;
CREATE FUNCTION results_check_disposition() RETURNS trigger AS $$
DECLARE
    target record;
    previous record;
    latest record;
BEGIN
    SELECT q.specimen_id, r.test_code INTO target FROM results_testrequest q
    JOIN specimens_specimen s ON s.id = q.specimen_id
    JOIN studies_requirement r ON r.id = q.requirement_id
    WHERE q.id = NEW.request_id AND s.status = 'accepted' AND s.received_at IS NOT NULL
    FOR NO KEY UPDATE OF s, q;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM specimens_discrepancy
        WHERE specimen_id = target.specimen_id AND resolved_at IS NULL
    ) THEN
        RAISE EXCEPTION 'A decision requires an eligible specimen';
    END IF;

    SELECT sequence, action INTO previous FROM results_requestdisposition
    WHERE request_id = NEW.request_id ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> COALESCE(previous.sequence, 0) + 1
        OR NEW.action <> (CASE WHEN previous.action = 'close' THEN 'reopen' ELSE 'close' END) THEN
        RAISE EXCEPTION 'Check the latest request decision before closing or reopening';
    END IF;

    SELECT observation.id, observation.qc, review.decision INTO latest
    FROM results_result observation
    LEFT JOIN results_resultreview review ON review.result_id = observation.id
    WHERE observation.specimen_id = target.specimen_id AND observation.test_code = target.test_code
    ORDER BY observation.revision DESC LIMIT 1;
    IF NEW.result_id IS DISTINCT FROM latest.id
        OR (latest.id IS NOT NULL AND latest.qc <> 'hold' AND latest.decision IS DISTINCT FROM 'return')
        OR EXISTS (
            SELECT 1 FROM results_result observation
            LEFT JOIN results_resultreview review ON review.result_id = observation.id
            WHERE observation.specimen_id = target.specimen_id AND observation.test_code = target.test_code
                AND (observation.entered_by_id = NEW.actor_id OR review.decision = 'release')
        ) THEN
        RAISE EXCEPTION 'A request decision requires an independent reviewer and no pending or released result';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER request_disposition_valid BEFORE INSERT ON results_requestdisposition
    FOR EACH ROW EXECUTE FUNCTION results_check_disposition();
"""

REVERSE = """
-- Offline only. Check first, holding off writers until both guards and indexes
-- have been restored. Do not let a later rollback erase a single decision.
LOCK TABLE studies_requirement, specimens_specimen, results_testrequest, results_result,
    results_resultreview, results_requestdisposition IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM studies_requirement WHERE container_id IS NOT NULL)
        OR EXISTS (SELECT 1 FROM results_requestdisposition)
        OR EXISTS (
            SELECT 1 FROM specimens_specimen s
            LEFT JOIN results_testrequest q ON q.specimen_id = s.id
            WHERE s.requirement_id IS DISTINCT FROM q.requirement_id
        )
        OR EXISTS (
            SELECT 1 FROM results_result observation
            JOIN specimens_specimen s ON s.id = observation.specimen_id
            LEFT JOIN studies_requirement r ON r.id = s.requirement_id
            WHERE observation.test_code IS DISTINCT FROM r.test_code
        )
        OR EXISTS (
            SELECT 1 FROM results_result GROUP BY specimen_id, revision HAVING count(*) > 1
        ) THEN
        RAISE EXCEPTION 'Cannot restore single-test history. Keep this schema and deploy a request-aware release.';
    END IF;
END;
$$;

DROP TRIGGER request_disposition_valid ON results_requestdisposition;
DROP FUNCTION results_check_disposition();
CREATE TRIGGER request_disposition_pending BEFORE INSERT ON results_requestdisposition
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
DROP TRIGGER result_review_request ON results_resultreview;
DROP FUNCTION results_check_review_request();

-- Restore the exact singleton predicate from 0003.
CREATE OR REPLACE FUNCTION results_check_requirement() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM specimens_specimen s
        JOIN studies_visit v ON v.id = s.visit_id
        JOIN studies_requirement r ON r.id = s.requirement_id AND r.plan_id = v.plan_id
        WHERE s.id = NEW.specimen_id AND r.test_code = NEW.test_code AND r.unit = NEW.unit
          AND (
            (r.result_format = 'numeric' AND NEW.number IS NOT NULL)
            OR (r.result_format = 'qualitative' AND btrim(NEW.qualitative) <> '')
            OR (r.result_format = 'coded' AND NEW.code = ANY(r.allowed_codes))
          )
    ) THEN
        RAISE EXCEPTION 'Result does not match the original requirement';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP FUNCTION results_require_open_request(bigint);
"""


class Migration(migrations.Migration):
    dependencies = [("results", "0006_backfill_requests")]
    operations = [
        migrations.AddConstraint(
            model_name="result",
            constraint=models.UniqueConstraint(
                fields=("specimen", "test_code", "revision"), name="result_test_revision"
            ),
        ),
        migrations.RemoveConstraint(model_name="result", name="result_revision"),
        migrations.RunSQL(GUARDS, REVERSE),
    ]
