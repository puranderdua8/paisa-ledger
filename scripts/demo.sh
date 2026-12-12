#!/usr/bin/env bash
# End-to-end demo against a running stack: a payment, a retry, a held transfer and its
# release, a reconciliation run and a statement question. Exits non-zero if any step does
# not behave as documented.
#
#   docker compose up -d --build     # then:
#   scripts/demo.sh                  # PAUSE=1 waits for Enter between steps
#
# Needs curl, jq and uuidgen. Every run creates two new users.
set -euo pipefail

API_URL="${API_URL:-http://localhost:${API_HOST_PORT:-8000}}"
ADMIN_TOKEN="${ADMIN_TOKEN:-dev-admin-token}"
PAUSE="${PAUSE:-0}"
BODY_FILE="$(mktemp)"
trap 'rm -f "$BODY_FILE"' EXIT

step() {
  if [[ "$PAUSE" == 1 ]]; then read -r -p $'\n[Enter] ' _; fi
  printf '\n=== %s ===\n' "$*"
}

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

# call METHOD PATH EXPECTED_STATUS [curl args...]: leaves the response body in $REPLY_BODY.
call() {
  local method="$1" path="$2" expected="$3" status
  shift 3
  echo "> $method $path" >&2
  status="$(curl -sS -o "$BODY_FILE" -w '%{http_code}' -X "$method" "$API_URL$path" "$@")" ||
    fail "cannot reach $API_URL"
  REPLY_BODY="$(cat "$BODY_FILE")"
  echo "< $status $REPLY_BODY" >&2
  [[ "$status" == "$expected" ]] || fail "$method $path answered $status, expected $expected"
}

# post PATH EXPECTED_STATUS KEY JSON [curl args...]
post() {
  local path="$1" expected="$2" key="$3" json="$4"
  shift 4
  call POST "$path" "$expected" -H "Idempotency-Key: $key" \
    -H 'Content-Type: application/json' -d "$json" "$@"
}

field() { jq -r "$1" <<<"$REPLY_BODY"; }

expect() {
  local got
  got="$(field "$1")"
  [[ "$got" == "$2" ]] || fail "$1 is $got, expected $2"
}

balance_is() { # USER_ID WALLET_ID PAISE
  call GET "/wallets/$2/balance" 200 -H "X-User-Id: $1"
  expect .balance_paise "$3"
}

for _ in $(seq 1 30); do
  curl -fsS "$API_URL/healthz" >/dev/null 2>&1 && break
  sleep 1
done

step "0. The stack is up"
call GET /healthz 200

step "1. Two users, one wallet each"
run="$(date +%s)$((RANDOM % 1000))"
open_user() { # NAME SUFFIX: sets USER_ID and WALLET_ID
  post /users 201 "$(uuidgen)" \
    "{\"name\":\"$1\",\"email\":\"demo-$run-$2@example.com\",\"phone\":\"+9$run$2\"}"
  USER_ID="$(field .id)"
  post "/users/$USER_ID/wallets" 201 "$(uuidgen)" '{"label":"main"}' -H "X-User-Id: $USER_ID"
  WALLET_ID="$(field .id)"
}
open_user "Asha Demo" 1
asha=$USER_ID asha_wallet=$WALLET_ID
open_user "Ravi Demo" 2
ravi=$USER_ID ravi_wallet=$WALLET_ID

step "2. Asha tops up ₹20,000 and pays Ravi ₹500"
post "/wallets/$asha_wallet/topup" 201 "$(uuidgen)" '{"amount_paise":2000000}' -H "X-User-Id: $asha"
payment="{\"from_wallet_id\":$asha_wallet,\"to_wallet_id\":$ravi_wallet,\"amount_paise\":50000,\"note\":\"lunch\"}"
key="$(uuidgen)"
post /transfers 201 "$key" "$payment" -H "X-User-Id: $asha"
expect .status posted
first="$REPLY_BODY"
balance_is "$asha" "$asha_wallet" 1950000
balance_is "$ravi" "$ravi_wallet" 50000
call GET "/wallets/$asha_wallet/statement?limit=5" 200 -H "X-User-Id: $asha"

step "3. The client retries the same payment: same answer, no second transfer"
post /transfers 201 "$key" "$payment" -H "X-User-Id: $asha"
[[ "$REPLY_BODY" == "$first" ]] || fail "the replay differs from the first answer"
balance_is "$asha" "$asha_wallet" 1950000

step "3b. The same key with a different amount is refused"
post /transfers 422 "$key" "${payment/50000/60000}" -H "X-User-Id: $asha"
expect .code IDEMPOTENCY_KEY_REUSED
balance_is "$asha" "$asha_wallet" 1950000

step "4. ₹11,000 is over the daily limit without verified KYC: held, nothing moves"
post /transfers 201 "$(uuidgen)" \
  "{\"from_wallet_id\":$asha_wallet,\"to_wallet_id\":$ravi_wallet,\"amount_paise\":1100000}" \
  -H "X-User-Id: $asha"
expect .status held
held="$(field .id)"
balance_is "$asha" "$asha_wallet" 1950000
echo "The review queue, with what the rule saw:"
call GET "/admin/transfers?status=held&limit=200" 200 -H "X-Admin-Token: $ADMIN_TOKEN"

step "5. An admin releases it: now the money moves"
post "/admin/transfers/$held/release" 200 "$(uuidgen)" '{"reason":"checked with the customer"}' \
  -H "X-Admin-Token: $ADMIN_TOKEN"
expect .status posted
balance_is "$asha" "$asha_wallet" 850000
balance_is "$ravi" "$ravi_wallet" 1150000

step "6. Reconcile the books"
call POST /admin/reconciliation/run 201 -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Idempotency-Key: $(uuidgen)"
expect .status ok
expect .problem_count 0

step "7. A question in plain English, answered from the ledger"
post "/users/$asha/statement/ask" 200 "$(uuidgen)" \
  '{"question":"How much have I paid Ravi in total?"}' -H "X-User-Id: $asha"
expect .answer_paise 1150000
field .answer_text

printf '\nDemo passed. Asha is user %s, Ravi is user %s.\n' "$asha" "$ravi"
