-- Across the whole ledger, debits equal credits.
SELECT 'ledger' AS entity_type,
       NULL::bigint AS entity_id,
       debits AS expected,
       credits AS actual,
       jsonb_build_object('total_debits', debits, 'total_credits', credits) AS details
  FROM (SELECT coalesce(sum(amount) FILTER (WHERE direction = 'debit'), 0)::bigint AS debits,
               coalesce(sum(amount) FILTER (WHERE direction = 'credit'), 0)::bigint AS credits
          FROM ledger_entries) totals
 WHERE debits <> credits
