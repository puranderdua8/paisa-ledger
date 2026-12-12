"""An offline, deterministic stand-in: it answers from a script.

`replies` maps a user message to what the model "said" for it; an Exception is raised
instead. Anything unscripted is answered with a fixed explanation, or "not a question I
know", depending on which schema asks.
"""

EXPLANATION = {
    "explanation": "This transfer tripped a fraud rule. A person should look at it.",
    "label": "review",
}
UNSUPPORTED = {"type": 0, "from_date": None, "to_date": None, "counterparty": None}


class MockLLM:
    def __init__(self, replies: dict[str, object] | None = None):
        self.replies = dict(replies or {})
        self.calls: list[tuple[str, str]] = []  # (system, user) of every request

    async def complete_json(self, system: str, user: str, json_schema: dict) -> dict:
        self.calls.append((system, user))
        if user in self.replies:
            reply = self.replies[user]
        else:
            reply = EXPLANATION if "label" in json_schema["properties"] else UNSUPPORTED
        if isinstance(reply, Exception):
            raise reply
        return dict(reply)
