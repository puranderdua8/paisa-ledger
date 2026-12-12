-- No user wallet is below zero according to its entries. The CHECK on accounts.balance
-- only guards the stored number.
SELECT 'account' AS entity_type,
       a.id AS entity_id,
       0::bigint AS expected,
       sum(CASE e.direction WHEN 'credit' THEN e.amount ELSE -e.amount END)::bigint AS actual,
       '{}'::jsonb AS details
  FROM accounts a
  JOIN ledger_entries e ON e.account_id = a.id
 WHERE a.kind = 'user_wallet'
 GROUP BY a.id
HAVING sum(CASE e.direction WHEN 'credit' THEN e.amount ELSE -e.amount END) < 0
 ORDER BY a.id
