"""One fixed, parameterised query per kind of question.

Every query starts from ledger entries of the caller's own wallets
(`e.account_id = ANY(wallets)`), so no intent, however wrong, can reach another user's
money. Only posted transfers count: a reversed payment was not spent.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from pydantic import BaseModel

from app.errors import DomainError
from app.qa.parser import Intent
from app.risk.rules import BUSINESS_TZ

TZ = ZoneInfo(BUSINESS_TZ)
MAX_IDS = 100


class Answer(BaseModel):
    answer_paise: int
    answer_text: str
    transfer_count: int
    transfer_ids: list[int]  # newest first, at most MAX_IDS of them
    interpreted_as: Intent


# `total` and `count` are over every matching row; LIMIT only trims the ids returned.
_TOTALS = (
    "SELECT t.id, sum(e.amount) OVER () AS total, count(*) OVER () AS count "
    "  FROM ledger_entries e JOIN transfers t ON t.id = e.transfer_id "
    " WHERE e.account_id = ANY(%(wallets)s) "
    "   AND e.created_at >= %(start)s AND e.created_at < %(end)s "
    "   AND t.status = 'posted' "
)
_NEWEST = " ORDER BY e.created_at DESC, e.id DESC LIMIT %(limit)s"

SPENT = (
    _TOTALS + "AND e.direction = 'debit' AND t.type IN ('p2p', 'withdrawal', 'fee') "
    "AND NOT t.to_account_id = ANY(%(wallets)s)" + _NEWEST
)
RECEIVED = (
    _TOTALS + "AND e.direction = 'credit' AND t.type = 'p2p' "
    "AND NOT t.from_account_id = ANY(%(wallets)s)" + _NEWEST
)
PAID_TO = (
    _TOTALS + "AND e.direction = 'debit' AND t.type = 'p2p' "  # noqa: S608
    "AND t.to_account_id IN (SELECT id FROM accounts WHERE user_id = %(payee)s)" + _NEWEST
)
LARGEST = (
    "SELECT t.id, e.amount AS total, 1 AS count "
    "  FROM ledger_entries e JOIN transfers t ON t.id = e.transfer_id "
    " WHERE e.account_id = ANY(%(wallets)s) "
    "   AND e.created_at >= %(start)s AND e.created_at < %(end)s "
    "   AND t.status = 'posted' AND e.direction = 'debit' "
    "   AND t.type IN ('p2p', 'withdrawal') AND NOT t.to_account_id = ANY(%(wallets)s) "
    " ORDER BY e.amount DESC, e.created_at DESC, e.id DESC LIMIT 1"
)

# Names are only searched among people the caller has paid or been paid by.
_COUNTERPARTIES = (
    "WITH partners AS ("
    "  SELECT to_account_id AS account_id FROM transfers "
    "   WHERE from_account_id = ANY(%(wallets)s) AND type = 'p2p' "
    "     AND status IN ('posted', 'reversed') "
    "  UNION "
    "  SELECT from_account_id FROM transfers "
    "   WHERE to_account_id = ANY(%(wallets)s) AND type = 'p2p' "
    "     AND status IN ('posted', 'reversed')) "
    "SELECT DISTINCT u.id, u.name, lower(u.name) = lower(%(name)s) AS exact "
    "  FROM partners p JOIN accounts a ON a.id = p.account_id JOIN users u ON u.id = a.user_id "
    " WHERE u.name ILIKE %(pattern)s AND NOT p.account_id = ANY(%(wallets)s)"
)


def rupees(paise: int) -> str:
    return f"₹{paise // 100:,}.{paise % 100:02d}"


async def _payee(conn: AsyncConnection, wallets: list[int], name: str) -> tuple[int, str]:
    escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    cur = await conn.execute(
        _COUNTERPARTIES, {"wallets": wallets, "name": name, "pattern": f"%{escaped}%"}
    )
    found = await cur.fetchall()
    found = [row for row in found if row["exact"]] or found
    if not found:
        raise DomainError(
            "COUNTERPARTY_NOT_FOUND", "you have no payments with anyone of that name", 404
        )
    if len(found) > 1:
        raise DomainError(
            "COUNTERPARTY_AMBIGUOUS", "more than one person matches, use their full name"
        )
    return found[0]["id"], found[0]["name"]


async def answer(conn: AsyncConnection, user_id: int, intent: Intent) -> Answer:
    cur = await conn.execute(
        "SELECT id FROM accounts WHERE user_id = %s AND kind = 'user_wallet'", (user_id,)
    )
    wallets = [row["id"] for row in await cur.fetchall()]
    params = {
        "wallets": wallets,
        "start": datetime.combine(intent.from_date, time.min, TZ),
        "end": datetime.combine(intent.to_date, time.min, TZ) + timedelta(days=1),
        "limit": MAX_IDS,
    }
    name = None
    if intent.type == 3:
        params["payee"], name = await _payee(conn, wallets, intent.counterparty)
    sql = {1: SPENT, 2: RECEIVED, 3: PAID_TO, 4: LARGEST}[intent.type]
    rows = await (await conn.execute(sql, params)).fetchall()

    total = int(rows[0]["total"]) if rows else 0
    count = rows[0]["count"] if rows else 0
    period = f"from {intent.from_date:%d %b %Y} to {intent.to_date:%d %b %Y}"
    if intent.type == 1:
        text = f"You spent {rupees(total)} {period}."
    elif intent.type == 2:
        text = f"You received {rupees(total)} from other people {period}."
    elif intent.type == 3:
        text = f"You paid {name} {rupees(total)} {period}."
    elif rows:
        text = f"Your largest payment {period} was {rupees(total)}."
    else:
        text = f"You made no payments {period}."
    return Answer(
        answer_paise=total,
        answer_text=text,
        transfer_count=count,
        transfer_ids=[row["id"] for row in rows],
        interpreted_as=intent,
    )
