-- Each transfer's entries are what the transfer says: for a posted or reversed one, a
-- debit of its amount on the source and a credit of its amount on the destination; for a
-- held or rejected one, nothing. A transfer with no entries at all is left to the orphan
-- check.
WITH sums AS (
    SELECT t.id, t.status, t.amount, t.from_account_id, t.to_account_id,
           coalesce(sum(e.amount) FILTER (WHERE e.direction = 'debit'), 0)::bigint AS debits,
           coalesce(sum(e.amount) FILTER (WHERE e.direction = 'credit'), 0)::bigint AS credits,
           count(*) AS entries,
           count(*) FILTER (
               WHERE e.amount = t.amount
                 AND ((e.direction = 'debit' AND e.account_id = t.from_account_id)
                   OR (e.direction = 'credit' AND e.account_id = t.to_account_id))
           ) AS matching,
           count(DISTINCT e.direction) AS directions
      FROM transfers t
      JOIN ledger_entries e ON e.transfer_id = t.id
     GROUP BY t.id
), broken AS (
    SELECT *, CASE WHEN status IN ('posted', 'reversed') THEN amount ELSE 0 END AS due
      FROM sums
     WHERE status IN ('held', 'rejected')
        OR entries <> 2 OR matching <> 2 OR directions <> 2
)
SELECT 'transfer' AS entity_type,
       b.id AS entity_id,
       b.due AS expected,
       CASE WHEN b.debits <> b.due THEN b.debits ELSE b.credits END AS actual,
       jsonb_build_object(
           'status', b.status,
           'debits', b.debits,
           'credits', b.credits,
           'entries', (SELECT jsonb_agg(jsonb_build_object(
                                  'id', id, 'account_id', account_id,
                                  'direction', direction, 'amount', amount) ORDER BY id)
                         FROM ledger_entries WHERE transfer_id = b.id),
           -- per account, how far the entries are from what the transfer says they are
           'account_deltas', (
               SELECT coalesce(jsonb_object_agg(account_id, delta), '{}')
                 FROM (SELECT account_id, sum(amount)::bigint AS delta
                         FROM (VALUES (b.from_account_id, -b.due), (b.to_account_id, b.due)
                               UNION ALL
                               SELECT account_id,
                                      CASE direction WHEN 'credit' THEN -amount ELSE amount END
                                 FROM ledger_entries WHERE transfer_id = b.id
                              ) AS moves (account_id, amount)
                        GROUP BY account_id
                       HAVING sum(amount) <> 0) per_account)
       ) AS details
  FROM broken b
 ORDER BY b.id
