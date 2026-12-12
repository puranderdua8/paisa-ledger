-- migrate:up
-- The three accounts that belong to no user. cash_in and cash_out stand for the
-- outside world (bank rails); fee_revenue collects fees.
INSERT INTO accounts (kind, system_code, label)
VALUES ('system', 'cash_in', 'Cash in'),
       ('system', 'cash_out', 'Cash out'),
       ('system', 'fee_revenue', 'Fee revenue');

-- migrate:down
DELETE FROM accounts WHERE kind = 'system';
