"""AI provider abstraction (FutureImplementation.md §17).

V1: one provider (OpenRouter) called directly from the API. Anything else (another
vendor, an orchestrator) must implement the same `analyze` contract.
"""
import json
import os
from dataclasses import dataclass, field
from typing import Protocol

from doctor_me import config

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts")


def load_prompt(version):
    with open(os.path.join(PROMPTS_DIR, f"{version}.md"), encoding="utf-8") as f:
        return f.read()


@dataclass
class ProviderResult:
    text: str
    model: str
    usage: dict = field(default_factory=dict)


class ProviderError(Exception):
    """The provider could not produce a response (timeout, HTTP error, ...)."""


class AnalysisProvider(Protocol):
    name: str

    def analyze(self, context: dict, *, locale: str, analysis_id: str, timeout_s: int) -> ProviderResult: ...


class DirectLLMProvider:
    """Calls the configured model through llm_client (OpenRouter)."""

    name = "openrouter"

    def __init__(self, model=None, prompt_version=None):
        self.model = model or config.LLM_ANALYSIS_MODEL
        self.prompt_version = prompt_version or config.PROMPT_VERSION
        self.system_prompt = load_prompt(self.prompt_version)

    def analyze(self, context, *, locale, analysis_id, timeout_s):
        from doctor_me.integrations import llm_client  # lazy: keeps evals/CLI free of the HTTP client

        payload = {"analysisId": analysis_id, "promptVersion": self.prompt_version,
                   "locale": locale, "context": context}
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        try:
            text, usage = llm_client.chat_completion(
                messages, self.model, timeout=timeout_s, operation="health_analysis")
        except llm_client.LLMError as e:
            raise ProviderError(str(e)) from e
        return ProviderResult(text=text, model=usage.get("_response_model", self.model), usage=usage)


_provider = None


def get_provider():
    """Process-wide provider (tests replace it via set_provider)."""
    global _provider
    if _provider is None:
        _provider = DirectLLMProvider()
    return _provider


def set_provider(provider):
    global _provider
    _provider = provider
