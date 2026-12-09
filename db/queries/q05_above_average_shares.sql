-- Q-05 | Efe Arda Demir | FR-06, FR-07
-- Member shares of expenses above their trip/category average.
-- For each category of the trip, keeps expenses whose amount is strictly
-- greater than that category's average amount, then reports how many of those
-- expenses each member shares and the total of their shares in them.
-- Only members who share at least min_expenses such expenses are listed (N in
-- the M2 plan, default 1). Departed members' historical shares are included.
--   psql -d trip_planner -v trip_id=1 -f db/queries/q05_above_average_shares.sql
--   psql -d trip_planner -v trip_id=6 -v min_expenses=3 -f db/queries/q05_above_average_shares.sql

\if :{?trip_id}
\else
    \set trip_id 1
\endif
\if :{?min_expenses}
\else
    \set min_expenses 1
\endif

WITH category_average AS (
    SELECT trip_id, category, avg(amount) AS average_amount
    FROM expenses
    WHERE trip_id = :trip_id
    GROUP BY trip_id, category
),
above_average AS (
    SELECT e.expense_id, e.category, e.amount, c.average_amount
    FROM expenses AS e
    JOIN category_average AS c USING (trip_id, category)
    WHERE e.amount > c.average_amount
)
SELECT a.category,
       u.display_name AS member,
       count(DISTINCT a.expense_id) AS above_average_expenses,
       sum(s.share_amount) AS share_total,
       round(max(a.average_amount), 2) AS category_average
FROM above_average AS a
JOIN expense_shares AS s ON s.expense_id = a.expense_id
JOIN users AS u ON u.user_id = s.user_id
GROUP BY a.category, u.user_id, u.display_name
HAVING count(DISTINCT a.expense_id) >= :min_expenses
ORDER BY a.category, share_total DESC, member;
