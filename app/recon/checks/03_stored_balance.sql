-- Each account's stored balance equals credits minus debits of its entries.
SELECT 'account' AS entity_type,
       a.id AS entity_id,
       coalesce(d.balance, 0) AS expected,
       a.balance AS actual,
       jsonb_build_object('kind', a.kind) AS details
  FROM accounts a
  LEFT JOIN (SELECT account_id,
                    sum(CASE direction WHEN 'credit' THEN amount ELSE -amount END)::bigint
                        AS balance
               FROM ledger_entries
              GROUP BY account_id) d ON d.account_id = a.id
 WHERE a.balance <> coalesce(d.balance, 0)
 ORDER BY a.id
