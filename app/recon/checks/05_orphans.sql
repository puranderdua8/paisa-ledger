-- Both directions: an entry whose transfer or account is gone, and a posted or reversed
-- transfer with no entries. Outer joins, not "NOT EXISTS(..) OR NOT EXISTS(..)": an OR of
-- subqueries cannot become a join and probes the other table once per entry.
SELECT 'ledger_entry' AS entity_type,
       e.id AS entity_id,
       0::bigint AS expected,
       e.amount AS actual,
       jsonb_build_object(
           'transfer_id', e.transfer_id,
           'account_id', e.account_id,
           'direction', e.direction,
           'account_deltas', jsonb_build_object(
               e.account_id::text,
               CASE e.direction WHEN 'credit' THEN -e.amount ELSE e.amount END)
       ) AS details
  FROM ledger_entries e
  LEFT JOIN transfers t ON t.id = e.transfer_id
  LEFT JOIN accounts a ON a.id = e.account_id
 WHERE t.id IS NULL OR a.id IS NULL
UNION ALL
SELECT 'transfer',
       t.id,
       t.amount,
       0::bigint,
       jsonb_build_object(
           'status', t.status,
           'account_deltas', jsonb_build_object(
               t.from_account_id::text, -t.amount, t.to_account_id::text, t.amount)
       )
  FROM transfers t
 WHERE t.status IN ('posted', 'reversed')
   AND NOT EXISTS (SELECT 1 FROM ledger_entries e WHERE e.transfer_id = t.id)
