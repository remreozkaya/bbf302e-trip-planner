-- CRUD demo | Kıvanç Atasoy | settlements, settlement_confirmations (FR-08, FR-09)
-- Records a payment and its pending confirmation in one transaction, lets the
-- recipient confirm it, and shows the effect on balances. Runs inside BEGIN ... ROLLBACK.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/crud/kivanc_add_settlement.sql

\set trip_id 1
\set sender_id 3
\set recipient_id 1

BEGIN;

-- CREATE: the payment and its pending confirmation, together.
INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
                         amount, paid_on, note)
VALUES (:trip_id, :sender_id, :recipient_id, :sender_id, 108.33, '2026-12-22', 'Bank transfer')
RETURNING settlement_id AS new_settlement_id \gset

INSERT INTO settlement_confirmations (settlement_id) VALUES (:new_settlement_id);

-- The "every settlement has a confirmation" trigger runs at COMMIT; check it now.
SET CONSTRAINTS ALL IMMEDIATE;
SET CONSTRAINTS ALL DEFERRED;

-- READ: a pending confirmation has no responder and no response time.
SELECT s.settlement_id, sender.display_name AS sender, recipient.display_name AS recipient,
       s.amount, c.confirmation_status, c.responded_by_user_id, c.responded_at
FROM settlements AS s
JOIN settlement_confirmations AS c USING (settlement_id)
JOIN users AS sender ON sender.user_id = s.sender_user_id
JOIN users AS recipient ON recipient.user_id = s.recipient_user_id
WHERE s.trip_id = :trip_id
ORDER BY s.settlement_id;

-- UPDATE: only the recipient can respond (composite FK to the recipient).
UPDATE settlement_confirmations
SET confirmation_status = 'confirmed', responded_by_user_id = :recipient_id, responded_at = now()
WHERE settlement_id = :new_settlement_id
RETURNING settlement_id, confirmation_status, responded_by_user_id;

-- CONSTRAINT: a payment without a confirmation row is rejected.
DO $$
BEGIN
    INSERT INTO settlements (trip_id, sender_user_id, recipient_user_id, recorded_by_user_id,
                             amount, paid_on)
    VALUES (1, 2, 1, 2, 10.00, '2026-12-22');
    SET CONSTRAINTS ALL IMMEDIATE;
    RAISE EXCEPTION 'demo error: settlement without confirmation was accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Rejected as expected: %', SQLERRM;
END $$;

-- READ: confirmed payments now count in the trip balances (sum is always 0).
WITH movements AS (
    SELECT e.payer_user_id AS user_id, e.amount AS delta
    FROM expenses AS e WHERE e.trip_id = :trip_id
    UNION ALL
    SELECT s.user_id, -s.share_amount
    FROM expense_shares AS s JOIN expenses AS e USING (expense_id) WHERE e.trip_id = :trip_id
    UNION ALL
    SELECT st.sender_user_id, st.amount
    FROM settlements AS st JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE st.trip_id = :trip_id AND c.confirmation_status = 'confirmed'
    UNION ALL
    SELECT st.recipient_user_id, -st.amount
    FROM settlements AS st JOIN settlement_confirmations AS c USING (settlement_id)
    WHERE st.trip_id = :trip_id AND c.confirmation_status = 'confirmed'
)
SELECT u.display_name, coalesce(sum(mv.delta), 0) AS balance
FROM trip_members AS m
JOIN users AS u ON u.user_id = m.user_id
LEFT JOIN movements AS mv ON mv.user_id = m.user_id
WHERE m.trip_id = :trip_id AND m.joined_at IS NOT NULL
GROUP BY u.user_id, u.display_name
ORDER BY u.user_id;

ROLLBACK;
