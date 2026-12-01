-- expense_shares | Owner: Efe Arda Demir
-- Loaded by db/schema.sql in dependency order; do not run on its own.

-- Table 8: Efe Arda Demir
CREATE TABLE expense_shares (
    expense_id INTEGER NOT NULL REFERENCES expenses (expense_id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users (user_id) ON DELETE RESTRICT,
    share_amount NUMERIC(12, 2) NOT NULL
        CHECK (share_amount >= 0 AND share_amount <= 9999999999.99),
    PRIMARY KEY (expense_id, user_id)
);

-- Supports per-member share lookups (balances, "my shares").
CREATE INDEX expense_shares_user_idx ON expense_shares (user_id);
