# Concurrent payments

One wallet holds ₹500. A hundred requests each try to pay ₹10 from it at the same moment.
Exactly fifty can succeed.

## The naive version: lost updates

[`app/ledger/naive_transfer.py`](../app/ledger/naive_transfer.py) reads the balance without a
lock, checks it in Python, then writes `old balance - amount` back.

```text
$ make break-it
100 concurrent payments of 1000 from a wallet of 50000

| mode | succeeded | rejected | retries | stored balance | ledger balance | seconds |
|---|---|---|---|---|---|---|
| naive | 100 | 0 | 0 | 45000 | -50000 | 0.28 |
| serializable | 50 | 50 | 950 | 0 | 0 | 1.06 |
| locked | 50 | 50 | 0 | 0 | 0 | 0.21 |
```

Amounts are in paise. In the naive row:

- All 100 payments succeed, so ₹1,000 leaves a wallet that held ₹500.
- The stored balance says ₹450 is still there: each write was a lost update, erasing the ones
  that committed after it had read.
- The ledger says the wallet is ₹500 overdrawn.

`CHECK (balance >= 0)` does not help, because every value written is positive. The deferred
ledger trigger does not help either: each transfer on its own is balanced. The exact stored
balance varies from run to run.

The same code is reachable as `POST /lab/naive-transfer` when the API runs with `LAB_MODE=1`.
The script uses the `paisa_test` database, because the damage cannot be undone.

## The locked version

[`app/ledger/transfer_service.py`](../app/ledger/transfer_service.py) locks both accounts
before reading them:

```sql
SELECT id, kind, user_id, status, balance FROM accounts
 WHERE id = ANY($1) ORDER BY id FOR UPDATE;
```

- **The check is made on locked rows.** A payment that has to wait re-reads the balance the
  previous one committed.
- **Locks are taken in ascending id order.** A paying B while B pays A cannot deadlock, since
  both ask for the lower id first.
- **Balances are updated relatively** (`balance = balance - x`), and the `CHECK` stays as a
  backstop.
- **A wait is bounded** by `lock_timeout = 5s`; the request then fails with `409 WALLET_BUSY`
  and nothing has moved.

[`tests/test_stampede.py`](../tests/test_stampede.py) runs the hundred-payment case twenty
times, and [`tests/test_locking.py`](../tests/test_locking.py) holds a lock from a second
session to show the waiting, the re-read and the lock order.

## Why not serializable?

It is also correct, but under contention on one wallet most attempts are aborted and must be
run again. With 1,000 concurrent payments from one funded wallet:

```text
$ make break-it ARGS="--requests 1000 --funds 1000000 --mode serializable --mode locked"

| mode | succeeded | rejected | retries | stored balance | ledger balance | seconds |
|---|---|---|---|---|---|---|
| serializable | 1000 | 0 | 18980 | 0 | 0 | 19.75 |
| locked | 1000 | 0 | 0 | 0 | 0 | 2.16 |
```

About nineteen retries per payment, and roughly nine times longer. These numbers come from a
laptop with a 20-connection pool; read the ratio rather than the absolute times. The retry
loop here backs off by a random 0-20 ms, and a different backoff would change the figures.

## Limits

System accounts are locked like any other, so every top-up queues on the single `cash_in`
row (and every withdrawal on `cash_out` and `fee_revenue`). Splitting a system account into
several buckets would remove that queue.
