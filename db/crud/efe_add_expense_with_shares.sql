-- CRUD demo | Efe Arda Demir | expenses, expense_shares (FR-06, FR-07)
-- Inserts an expense and its equal split in one transaction, reads it back,
-- updates it, shows that a wrong split is rejected, then deletes it.
-- Runs inside BEGIN ... ROLLBACK, so the seed data is unchanged afterwards.
--   psql -v ON_ERROR_STOP=1 -d trip_planner -f db/crud/efe_add_expense_with_shares.sql

\set trip_id 1
\set payer_id 3

BEGIN;

-- CREATE: 100.00 EUR split equally between users 1, 2, 3.
-- Leftover cent goes to the lowest user_id: 33.34 + 33.33 + 33.33 = 100.00.
INSERT INTO expenses (trip_id, payer_user_id, created_by_user_id, amount, expense_date,
                      category, description, split_method)
VALUES (:trip_id, :payer_id, :payer_id, 100.00, '2026-12-21', 'food',
        'Pizza night', 'equal')
RETURNING expense_id AS new_expense_id \gset

INSERT INTO expense_shares (expense_id, user_id, share_amount) VALUES
    (:new_expense_id, 1, 33.34),
    (:new_expense_id, 2, 33.33),
    (:new_expense_id, 3, 33.33);

-- The split trigger is deferred to COMMIT; force the check now for the demo.
SET CONSTRAINTS ALL IMMEDIATE;
SET CONSTRAINTS ALL DEFERRED;

-- READ: the expense with its participants.
SELECT e.expense_id, e.description, e.amount, payer.display_name AS paid_by,
       member.display_name AS participant, s.share_amount
FROM expenses AS e
JOIN users AS payer ON payer.user_id = e.payer_user_id
JOIN expense_shares AS s ON s.expense_id = e.expense_id
JOIN users AS member ON member.user_id = s.user_id
WHERE e.expense_id = :new_expense_id
ORDER BY member.user_id;

-- UPDATE: correct the amount to 90.00 and rewrite the shares together.
UPDATE expenses SET amount = 90.00 WHERE expense_id = :new_expense_id;
UPDATE expense_shares SET share_amount = 30.00 WHERE expense_id = :new_expense_id;
SET CONSTRAINTS ALL IMMEDIATE;
SET CONSTRAINTS ALL DEFERRED;

SELECT e.amount, sum(s.share_amount) AS shares_total, e.updated_at > e.created_at AS updated_at_refreshed
FROM expenses AS e JOIN expense_shares AS s USING (expense_id)
WHERE e.expense_id = :new_expense_id
GROUP BY e.expense_id;

-- CONSTRAINT: shares that do not add up to the amount are rejected.
DO $$
BEGIN
    UPDATE expense_shares SET share_amount = 10.00
    WHERE expense_id = (SELECT max(expense_id) FROM expenses) AND user_id = 1;
    SET CONSTRAINTS ALL IMMEDIATE;
    RAISE EXCEPTION 'demo error: wrong split was accepted';
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'Rejected as expected: %', SQLERRM;
END $$;

-- DELETE: removing the expense removes its shares (ON DELETE CASCADE).
DELETE FROM expenses WHERE expense_id = :new_expense_id;
SELECT count(*) AS remaining_shares FROM expense_shares WHERE expense_id = :new_expense_id;

ROLLBACK;
