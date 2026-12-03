-- Shared trigger functions and cross-table triggers.
-- Loaded by db/schema.sql after every table exists.

CREATE FUNCTION set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := statement_timestamp();
    RETURN NEW;
END;
$$;

CREATE TRIGGER activities_touch BEFORE UPDATE ON activities
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER activity_responses_touch BEFORE UPDATE ON activity_responses
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER reservations_touch BEFORE UPDATE ON reservations
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER expenses_touch BEFORE UPDATE ON expenses
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER settlements_touch BEFORE UPDATE ON settlements
FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE FUNCTION prevent_trip_reassignment() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION USING ERRCODE = '23514',
        MESSAGE = format('Cannot change trip_id on %I', TG_TABLE_NAME);
END;
$$;

CREATE TRIGGER activities_keep_trip BEFORE UPDATE ON activities
FOR EACH ROW WHEN (OLD.trip_id IS DISTINCT FROM NEW.trip_id)
EXECUTE FUNCTION prevent_trip_reassignment();

CREATE TRIGGER reservations_keep_trip BEFORE UPDATE ON reservations
FOR EACH ROW WHEN (OLD.trip_id IS DISTINCT FROM NEW.trip_id)
EXECUTE FUNCTION prevent_trip_reassignment();

CREATE TRIGGER expenses_keep_trip BEFORE UPDATE ON expenses
FOR EACH ROW WHEN (OLD.trip_id IS DISTINCT FROM NEW.trip_id)
EXECUTE FUNCTION prevent_trip_reassignment();

CREATE TRIGGER settlements_keep_trip BEFORE UPDATE ON settlements
FOR EACH ROW WHEN (OLD.trip_id IS DISTINCT FROM NEW.trip_id)
EXECUTE FUNCTION prevent_trip_reassignment();

CREATE FUNCTION require_active_activity_member() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM activities AS activity
        JOIN trip_members AS member ON member.trip_id = activity.trip_id
        WHERE activity.activity_id = NEW.activity_id
          AND member.user_id = NEW.user_id
          AND member.membership_status = 'active'
    ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'Activity responses require active membership in the activity trip';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER activity_responses_require_membership
BEFORE INSERT OR UPDATE ON activity_responses
FOR EACH ROW EXECUTE FUNCTION require_active_activity_member();

CREATE FUNCTION mark_trip_financial_history() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE trips
    SET has_financial_history = TRUE
    WHERE trip_id = NEW.trip_id AND NOT has_financial_history;
    RETURN NULL;
END;
$$;

CREATE TRIGGER expenses_mark_financial_history AFTER INSERT ON expenses
FOR EACH ROW EXECUTE FUNCTION mark_trip_financial_history();

CREATE TRIGGER settlements_mark_financial_history AFTER INSERT ON settlements
FOR EACH ROW EXECUTE FUNCTION mark_trip_financial_history();

CREATE FUNCTION protect_trip_financial_history() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'Trips with financial history must be archived instead of deleted';
    ELSIF NOT NEW.has_financial_history OR NEW.currency IS DISTINCT FROM OLD.currency THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'Cannot clear financial history or change the currency of this trip';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trips_protect_finance BEFORE UPDATE OR DELETE ON trips
FOR EACH ROW WHEN (OLD.has_financial_history)
EXECUTE FUNCTION protect_trip_financial_history();

CREATE FUNCTION validate_expense_shares(p_expense_id INTEGER) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    parent_trip_id INTEGER;
    expected_amount NUMERIC;
    allocated_amount NUMERIC;
BEGIN
    SELECT trip_id, amount INTO parent_trip_id, expected_amount
    FROM expenses WHERE expense_id = p_expense_id;

    -- A deleted expense has no remaining split to validate.
    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT sum(share_amount) INTO allocated_amount
    FROM expense_shares WHERE expense_id = p_expense_id;

    IF allocated_amount IS DISTINCT FROM expected_amount THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = format('Expense %s requires shares that sum to %s',
                             p_expense_id, expected_amount);
    END IF;

    IF EXISTS (
        SELECT 1
        FROM expense_shares AS share
        WHERE share.expense_id = p_expense_id
          AND NOT EXISTS (
              SELECT 1
              FROM trip_members AS member
              WHERE member.trip_id = parent_trip_id
                AND member.user_id = share.user_id
                AND member.joined_at IS NOT NULL
          )
    ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = format('Expense %s has a share for someone who never joined its trip',
                             p_expense_id);
    END IF;
END;
$$;

CREATE FUNCTION check_expense_split() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM validate_expense_shares(OLD.expense_id);
    ELSE
        PERFORM validate_expense_shares(NEW.expense_id);
        IF TG_OP = 'UPDATE' AND OLD.expense_id IS DISTINCT FROM NEW.expense_id THEN
            PERFORM validate_expense_shares(OLD.expense_id);
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

-- Check final state so an expense and all its shares can be inserted together.
CREATE CONSTRAINT TRIGGER expenses_require_split
AFTER INSERT OR UPDATE ON expenses
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_expense_split();

CREATE CONSTRAINT TRIGGER expense_shares_require_valid_split
AFTER INSERT OR UPDATE OR DELETE ON expense_shares
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_expense_split();

CREATE FUNCTION validate_settlement_confirmation(p_settlement_id INTEGER) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM settlements WHERE settlement_id = p_settlement_id)
        AND NOT EXISTS (
            SELECT 1 FROM settlement_confirmations WHERE settlement_id = p_settlement_id
        )
    THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = format('Settlement %s requires one confirmation', p_settlement_id);
    END IF;
END;
$$;

CREATE FUNCTION check_settlement_confirmation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM validate_settlement_confirmation(OLD.settlement_id);
    ELSE
        PERFORM validate_settlement_confirmation(NEW.settlement_id);
        IF TG_OP = 'UPDATE' AND OLD.settlement_id IS DISTINCT FROM NEW.settlement_id THEN
            PERFORM validate_settlement_confirmation(OLD.settlement_id);
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

-- Insert the initial pending confirmation in the same transaction.
CREATE CONSTRAINT TRIGGER settlements_require_confirmation
AFTER INSERT OR UPDATE ON settlements
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_settlement_confirmation();

CREATE CONSTRAINT TRIGGER settlement_confirmations_keep_required_row
AFTER UPDATE OR DELETE ON settlement_confirmations
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_settlement_confirmation();
