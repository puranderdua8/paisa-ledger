from app.config import get_settings
from app.llm.base import LLMClient, LLMError
from app.llm.mock import MockLLM
from app.llm.ollama import OllamaClient

__all__ = ["LLMClient", "LLMError", "get_llm"]


def get_llm() -> LLMClient:
    """The configured model. A FastAPI dependency, so that tests can swap it."""
    s = get_settings()
    if s.llm_provider == "ollama":
        return OllamaClient(s.ollama_base_url, s.llm_model, s.llm_timeout_seconds)
    return MockLLM()
