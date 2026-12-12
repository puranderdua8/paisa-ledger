"""Ollama's chat API, with the output constrained to a JSON schema."""

import json

import httpx

from app.llm.base import LLMError


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = base_url
        self.model = model
        self.timeout = timeout
        self.transport = transport

    async def complete_json(self, system: str, user: str, json_schema: dict) -> dict:
        request = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": json_schema,
            "stream": False,
            "options": {"temperature": 0},
        }
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url, timeout=self.timeout, transport=self.transport
            ) as http:
                response = await http.post("/api/chat", json=request)
                response.raise_for_status()
            reply = json.loads(response.json()["message"]["content"])
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
        if not isinstance(reply, dict):
            raise LLMError("the model did not answer with a JSON object")
        return reply
