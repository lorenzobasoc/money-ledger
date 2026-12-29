"""Contratti neutri rispetto al fornitore LLM: una richiesta strutturata con schema JSON."""
from typing import Protocol


class ProviderError(Exception):
    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message


class LlmProvider(Protocol):
    name: str

    def ask(self, instructions: str, text: str, schema: dict) -> dict: ...
    # ProviderError se il modello non risponde secondo lo schema
