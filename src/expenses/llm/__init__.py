"""Registro dei fornitori LLM. Un fornitore nuovo = un file in questa cartella + una riga qui."""
from collections.abc import Callable

from .api import ApiProvider
from .base import LlmProvider, ProviderError
from .claude_cli import ClaudeCliProvider

PROVIDERS: dict[str, Callable[[dict], LlmProvider]] = {'claude-cli': ClaudeCliProvider, 'api': ApiProvider}


def build_provider(settings: dict) -> LlmProvider:
    name = settings.get('provider', 'claude-cli')
    if name not in PROVIDERS:
        raise ValueError(f"fornitore LLM sconosciuto {name!r}; disponibili: {', '.join(PROVIDERS)}")
    return PROVIDERS[name](settings)
