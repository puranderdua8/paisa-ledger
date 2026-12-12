# Demo

[Watch the recorded demo](demo.mp4) (3½ minutes, no sound).

[`scripts/demo.sh`](../scripts/demo.sh) runs the whole story against a live stack and stops
at the first step that does not behave as described here. CI runs it on every change.

## Run it

```bash
docker compose up -d --build
```

```bash
scripts/demo.sh
```

It needs `curl`, `jq` and `uuidgen`. The first start downloads the model (about 2 GB), and
step 7 answers `503 LLM_UNAVAILABLE` until that finishes. To skip the model altogether:

```bash
LLM_PROVIDER=mock docker compose up -d --build postgres migrate api worker
```

Every run creates two new users, so it can be repeated. Step 6 expects clean books: after
`make corrupt`, start over with `docker compose down -v`.

## Five-minute walkthrough

`PAUSE=1 scripts/demo.sh` waits for Enter before each step.

| Time | Step | What to point at |
|---|---|---|
| 0:00 | 0–1: health, two users | money is integer paise; every `POST` carries an `Idempotency-Key` |
| 0:40 | 2: top up and pay | one transfer, two ledger entries; both balances move together |
| 1:30 | 3: retry, then reuse the key | the same body comes back; a changed amount gets `422` |
| 2:20 | 4: ₹11,000 | `held`, balance unchanged; the queue shows `KYC_DAILY_LIMIT` and what it saw |
| 3:00 | 5: release | the admin decision posts the entries; the change is audited |
| 3:40 | 6: reconciliation | `status: ok`, `problem_count: 0` |
| 4:20 | 7: the question | the amount, the transfer ids behind it, and `interpreted_as` |

To show the audit trail after step 5:

```bash
docker compose exec postgres psql -U postgres -d paisa -c "select transfer_id, from_status, to_status, changed_by, reason, changed_at from transfer_status_history order by id desc limit 5"
```

To show reconciliation catching damage, continue with the
[corruption drill](../README.md#reconciliation) afterwards. It has no undo.
