BEGIN;
SET LOCAL lock_timeout = '5s';

DO $install$
BEGIN
    PERFORM set_config('search_path', format('%I, pg_catalog', current_schema()), true);
    PERFORM omni_projection_check_reader_protocol();
    IF to_regclass('omni_projection_retry_audit') IS NOT NULL
        OR to_regclass('omni_projection_retry_wait') IS NOT NULL THEN
        RAISE EXCEPTION 'Projection retry recovery already installed';
    END IF;
    LOCK TABLE omni_projection_event, omni_projection_job IN ACCESS EXCLUSIVE MODE;
END
$install$;

CREATE TABLE omni_projection_retry_wait (
    event_id bigint NOT NULL REFERENCES omni_projection_job(event_id),
    previous_fence bigint NOT NULL CHECK (previous_fence > 0),
    first_seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (event_id, previous_fence)
);
CREATE TRIGGER omni_projection_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON omni_projection_retry_wait EXECUTE FUNCTION omni_projection_deny_rewrite();
ALTER TABLE omni_projection_retry_wait ENABLE ALWAYS TRIGGER omni_projection_immutable;

CREATE TABLE omni_projection_retry_audit (
    event_id bigint NOT NULL REFERENCES omni_projection_job(event_id),
    previous_fence bigint NOT NULL CHECK (previous_fence > 0),
    previous_attempts integer NOT NULL CHECK (previous_attempts = 5),
    failure_code text NOT NULL CHECK (failure_code ~ '^[A-Z_]{1,48}$'),
    rearmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (event_id, previous_fence),
    FOREIGN KEY (event_id, previous_fence)
        REFERENCES omni_projection_retry_wait(event_id, previous_fence)
);
CREATE TRIGGER omni_projection_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON omni_projection_retry_audit EXECUTE FUNCTION omni_projection_deny_rewrite();
ALTER TABLE omni_projection_retry_audit ENABLE ALWAYS TRIGGER omni_projection_immutable;

CREATE OR REPLACE FUNCTION omni_projection_check_reader_protocol() RETURNS void
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    PERFORM omni_projection_check_publisher();
    IF NOT EXISTS (
        SELECT FROM omni_projection_reader_generation
        WHERE singleton AND published_generation <= generation
    ) OR NOT EXISTS (
        SELECT FROM pg_trigger
        WHERE tgrelid = 'omni_projection_event'::regclass
            AND tgname = 'omni_projection_reader_invalidate'
            AND tgenabled = 'A' AND tgtype = 7 AND tgqual IS NULL AND tgnargs = 0
            AND tgfoid = 'omni_projection_invalidate_patient_searches()'::regprocedure
    ) OR NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = to_regclass('hfj_search')
            AND attname = 'search_deleted' AND NOT attisdropped
    ) THEN
        RAISE EXCEPTION 'Patient reader publication protocol is unavailable' USING ERRCODE = '55000';
    END IF;
    IF NOT EXISTS (
        SELECT FROM pg_trigger
        WHERE tgrelid = 'omni_projection_retry_audit'::regclass
            AND tgname = 'omni_projection_immutable' AND tgenabled = 'A'
            AND tgtype = 58 AND tgqual IS NULL AND tgnargs = 0
            AND tgfoid = 'omni_projection_deny_rewrite()'::regprocedure
    ) OR NOT EXISTS (
        SELECT FROM pg_trigger
        WHERE tgrelid = 'omni_projection_retry_wait'::regclass
            AND tgname = 'omni_projection_immutable' AND tgenabled = 'A'
            AND tgtype = 58 AND tgqual IS NULL AND tgnargs = 0
            AND tgfoid = 'omni_projection_deny_rewrite()'::regprocedure
    ) OR EXISTS (
        SELECT FROM omni_projection_retry_audit a JOIN omni_projection_job j USING (event_id)
        WHERE j.fence < a.previous_fence
    ) THEN
        RAISE EXCEPTION 'Projection retry audit protection is unavailable' USING ERRCODE = '55000';
    END IF;
END
$$;

CREATE FUNCTION omni_projection_rearm_exhausted() RETURNS boolean
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE
    job omni_projection_job;
    first_seen timestamptz;
BEGIN
    PERFORM omni_projection_acquire_reader_lock();
    PERFORM omni_projection_check_reader_protocol();
    IF EXISTS (SELECT FROM omni_projection_event WHERE classification = 'unresolved') THEN
        RETURN false;
    END IF;
    SELECT * INTO job FROM omni_projection_job
    WHERE state = 'exhausted' AND attempts = 5
    ORDER BY event_id LIMIT 1 FOR UPDATE SKIP LOCKED;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF job.failure_code IS NULL OR EXISTS (
        SELECT FROM omni_projection_receipt WHERE event_id = job.event_id
    ) THEN
        RAISE EXCEPTION 'Exhausted projection job is inconsistent' USING ERRCODE = '55000';
    END IF;
    INSERT INTO omni_projection_retry_wait(event_id, previous_fence)
    VALUES (job.event_id, job.fence) ON CONFLICT DO NOTHING;
    SELECT first_seen_at INTO first_seen FROM omni_projection_retry_wait
    WHERE event_id = job.event_id AND previous_fence = job.fence;
    IF first_seen > clock_timestamp() - interval '60 seconds' THEN
        RETURN false;
    END IF;
    INSERT INTO omni_projection_retry_audit(event_id, previous_fence, previous_attempts, failure_code)
    VALUES (job.event_id, job.fence, job.attempts, job.failure_code);
    UPDATE omni_projection_job SET state = 'retry', attempts = 0,
        available_at = clock_timestamp(), failure_code = NULL
    WHERE event_id = job.event_id AND state = 'exhausted' AND fence = job.fence;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Exhausted projection job changed during recovery' USING ERRCODE = '55000';
    END IF;
    RETURN true;
END
$$;
REVOKE ALL ON FUNCTION omni_projection_rearm_exhausted() FROM PUBLIC;

COMMIT;
