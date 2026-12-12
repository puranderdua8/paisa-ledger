-- migrate:up
-- Invariants that a CHECK cannot express. They hold for every writer, including
-- ad-hoc SQL run by the schema owner.

-- 1. History is append-only. Mistakes are fixed with a reversal transfer.
CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END
$$;

CREATE TRIGGER ledger_entries_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger_entries
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER transfer_status_history_append_only
    BEFORE UPDATE OR DELETE OR TRUNCATE ON transfer_status_history
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
CREATE TRIGGER transfers_no_delete
    BEFORE DELETE OR TRUNCATE ON transfers
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();

-- 2. A transfer only moves through its lifecycle; what it moved never changes.
CREATE FUNCTION guard_transfer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status NOT IN ('held', 'posted') THEN
            RAISE EXCEPTION 'a new transfer must be held or posted, not %', NEW.status
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF (to_jsonb(NEW) - 'status' - 'posted_at') <> (to_jsonb(OLD) - 'status' - 'posted_at') THEN
        RAISE EXCEPTION 'transfer %: only status and posted_at can change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status = OLD.status THEN
        IF NEW.posted_at IS DISTINCT FROM OLD.posted_at THEN
            RAISE EXCEPTION 'transfer %: posted_at only changes with status', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF NOT ((OLD.status = 'held' AND NEW.status IN ('posted', 'rejected'))
               OR (OLD.status = 'posted' AND NEW.status = 'reversed'
                   AND NEW.posted_at = OLD.posted_at)) THEN
        RAISE EXCEPTION 'transfer %: illegal status change % -> %', OLD.id, OLD.status, NEW.status
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER transfers_guard
    BEFORE INSERT OR UPDATE ON transfers
    FOR EACH ROW EXECUTE FUNCTION guard_transfer();

-- 3. Every status change is recorded with who and when. The application names the
-- actor with SET LOCAL app.actor; without it the change is refused. SECURITY DEFINER
-- lets this trigger write the history although ledger_app cannot.
CREATE FUNCTION audit_transfer_status() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
DECLARE
    actor    text := nullif(current_setting('app.actor', true), '');
    previous transfer_status := CASE WHEN TG_OP = 'UPDATE' THEN OLD.status END;
BEGIN
    IF previous IS NOT DISTINCT FROM NEW.status THEN
        RETURN NULL;
    END IF;
    IF actor IS NULL THEN
        RAISE EXCEPTION 'transfer %: set app.actor before changing its status', NEW.id
            USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO transfer_status_history (transfer_id, from_status, to_status, changed_by, reason)
    VALUES (NEW.id, previous, NEW.status, actor,
            nullif(current_setting('app.reason', true), ''));
    RETURN NULL;
END
$$;

CREATE TRIGGER transfers_audit
    AFTER INSERT OR UPDATE OF status ON transfers
    FOR EACH ROW EXECUTE FUNCTION audit_transfer_status();

-- 4. Double entry, checked at COMMIT. A posted (or later reversed) transfer has exactly
-- one debit of its amount on the source and one credit of its amount on the
-- destination. A held or rejected transfer has no entries.
CREATE FUNCTION assert_transfer_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    tid      bigint;
    t        transfers%ROWTYPE;
    total    bigint;
    matching bigint;
BEGIN
    IF TG_TABLE_NAME = 'transfers' THEN
        tid := NEW.id;
    ELSE
        tid := NEW.transfer_id;
    END IF;
    SELECT * INTO t FROM transfers WHERE id = tid;

    SELECT count(*),
           count(*) FILTER (WHERE amount = t.amount
                              AND ((direction = 'debit' AND account_id = t.from_account_id)
                                OR (direction = 'credit' AND account_id = t.to_account_id)))
      INTO total, matching
      FROM ledger_entries
     WHERE transfer_id = tid;

    IF t.status IN ('held', 'rejected') THEN
        IF total <> 0 THEN
            RAISE EXCEPTION 'transfer % is % and must have no ledger entries', tid, t.status
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF total <> 2 OR matching <> 2
          OR (SELECT count(DISTINCT direction) FROM ledger_entries WHERE transfer_id = tid) <> 2 THEN
        RAISE EXCEPTION 'transfer % is unbalanced: it needs one debit of % on account % '
                        'and one credit of % on account %',
                        tid, t.amount, t.from_account_id, t.amount, t.to_account_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$;

CREATE CONSTRAINT TRIGGER transfers_balanced
    AFTER INSERT OR UPDATE OF status ON transfers
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION assert_transfer_balanced();
CREATE CONSTRAINT TRIGGER ledger_entries_balanced
    AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION assert_transfer_balanced();

-- migrate:down
DROP TRIGGER ledger_entries_balanced ON ledger_entries;
DROP TRIGGER transfers_balanced ON transfers;
DROP TRIGGER transfers_audit ON transfers;
DROP TRIGGER transfers_guard ON transfers;
DROP TRIGGER transfers_no_delete ON transfers;
DROP TRIGGER transfer_status_history_append_only ON transfer_status_history;
DROP TRIGGER ledger_entries_append_only ON ledger_entries;
DROP FUNCTION assert_transfer_balanced(), audit_transfer_status(), guard_transfer(), forbid_change();
