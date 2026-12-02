from __future__ import annotations

from tracebackEngine.contracts import LlmProvider
from tracebackEngine.inference.mock import MockProvider
from tracebackEngine.inference.ollama import OllamaProvider
from tracebackEngine.settings import InferenceSettings


def buildProvider(settings: InferenceSettings) -> LlmProvider:
    """Only local providers exist. An unknown name is an error, never a silent switch to a hosted API."""
    name = settings.provider.lower()
    if name == "ollama":
        return OllamaProvider(settings)
    if name == "mock":
        return MockProvider(model=settings.model)
    raise ValueError(f"Unsupported inference provider {settings.provider!r}; supported: 'ollama', 'mock'")
