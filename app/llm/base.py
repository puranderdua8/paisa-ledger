"""The only way the application talks to a language model.

The model parses a question and writes an explanation. It never decides anything, writes
no SQL, and its output is validated by the caller before use.
"""

from typing import Protocol


class LLMError(Exception):
    """The model could not be reached, or did not answer with a JSON object."""


class LLMClient(Protocol):
    async def complete_json(self, system: str, user: str, json_schema: dict) -> dict:
        """One JSON object shaped by `json_schema`. Raises LLMError."""
        ...
