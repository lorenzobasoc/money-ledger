"""Fornitore via API HTTP in formato OpenAI chat completions (Mistral, OpenRouter, OpenAI, Ollama...).

La risposta strutturata arriva come tool call obbligatorio, come in colf."""
import json
import os

from ..http import json_client
from .base import ProviderError

TOOL_NAME = 'rispondi'


class ApiProvider:
    def __init__(self, settings: dict, request=None):
        if not settings.get('base_url') or not settings.get('model'):
            raise ValueError('Il profilo api richiede base_url e model')
        self.settings = settings
        # Modello e URL nel nome: una configurazione nata con un altro modello non si confonde.
        self.name = f"api:{settings.get('base_url')}:{settings.get('model')}"
        headers = {}
        env = settings.get('api_key_env')  # assente per gli endpoint senza key (Ollama)
        if env:
            if not os.environ.get(env):
                raise ProviderError(f"Manca la variabile {env} con la key dell'API")
            headers['Authorization'] = f'Bearer {os.environ[env]}'
        # json_client concatena base + path: il path porta lo slash iniziale.
        self.request = request or json_client(settings['base_url'].rstrip('/'), headers)

    def ask(self, instructions: str, text: str, schema: dict) -> dict:
        tool = {'type': 'function', 'function': {
            'name': TOOL_NAME, 'description': 'Consegna il risultato. Chiamalo una volta sola.',
            'parameters': schema}}
        body = {'model': self.settings['model'],
                'messages': [
                    {'role': 'system', 'content': f'{instructions}\nRispondi solo chiamando lo strumento `{TOOL_NAME}`.'},
                    {'role': 'user', 'content': text}],
                'tools': [tool], 'tool_choice': {'type': 'function', 'function': {'name': TOOL_NAME}}}
        try:
            data = self.request('POST', '/chat/completions', body)
        except RuntimeError as error:
            raise ProviderError(f"Errore dell'API del modello: {error}") from error
        try:
            answer = json.loads(data['choices'][0]['message']['tool_calls'][0]['function']['arguments'])
        except (ValueError, LookupError, TypeError, KeyError):
            answer = None
        if not isinstance(answer, dict):
            raise ProviderError('Il modello non ha restituito il risultato richiesto')
        return answer
