from datetime import date
from decimal import Decimal
import json
import os
from types import SimpleNamespace

import pytest

from expenses.importer.classify import SYSTEM_PROMPT, classify
from expenses.importer.sources.base import SourceExpense
from expenses.llm import PROVIDERS, build_provider
from expenses.llm import api as api_module
from expenses.llm.api import ApiProvider
from expenses.llm.base import ProviderError
from expenses.llm.claude_cli import ClaudeCliProvider

CATEGORIES = {"Food": "Food label", "Other": "Other label"}
HINTS = "Regola di test: Pizza: Food."
EXPENSE = SourceExpense('id-1', 'b', 'pizza 12', Decimal('12'), 'EUR', False, False)


class StubProvider:
    name = 'stub'
    def __init__(self, output):
        self.output, self.calls = output, []
    def ask(self, instructions, text, schema):
        self.calls.append((instructions, text, schema))
        return self.output


# --- classify: la logica di dominio parla solo con il provider ---

def test_classify_sends_keys_schema_and_hints_to_provider():
    provider = StubProvider({'categories': [{'id': 'id-1', 'category': 'Food'}]})
    examples = [{'description': 'Pizza', 'category': 'Food'}]
    result = classify([EXPENSE], examples, CATEGORIES, HINTS, provider=provider)
    assert result == {'id-1': 'Food label'}
    instructions, text, schema = provider.calls[0]
    assert instructions.startswith(SYSTEM_PROMPT) and HINTS in instructions
    payload = json.loads(text)
    assert payload == {'examples': examples, 'expenses': [{'id': 'id-1', 'description': 'pizza 12'}]}
    assert schema['properties']['categories']['items']['properties']['category']['enum'] == ['Food', 'Other']


def test_classify_empty_expenses_does_not_call_provider():
    provider = StubProvider({'categories': []})
    assert classify([], [], CATEGORIES, HINTS, provider=provider) == {}
    assert provider.calls == []


@pytest.mark.parametrize('output', [
    {'categories': []},
    {'categories': [{'id': 'other-id', 'category': 'Food'}]},
    {'categories': [{'id': 'id-1', 'category': 'Unknown'}]},
    {'categories': [{'id': 'id-1', 'category': 'Food'}, {'id': 'id-1', 'category': 'Other'}]},
])
def test_classify_rejects_invalid_output(output):
    with pytest.raises(ValueError):
        classify([EXPENSE], [], CATEGORIES, HINTS, provider=StubProvider(output))


# --- ClaudeCliProvider ---

def _auth_ok(command, **kwargs):
    return SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}')


@pytest.fixture
def no_api_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith('ANTHROPIC_') or name.startswith('CLAUDE_CODE_USE_'):
            monkeypatch.delenv(name)


@pytest.mark.parametrize('category', ['Food', 'Other'])
def test_cli_ask_sends_schema_and_returns_structured_output(no_api_env, category):
    def run(command, **kwargs):
        if 'auth' in command:
            return _auth_ok(command)
        assert command[command.index('--model') + 1] == 'claude-haiku-5-5'
        assert command[command.index('--tools') + 1] == ''
        assert '--bare' not in command
        schema = json.loads(command[command.index('--json-schema') + 1])
        assert schema['properties']['categories']['items']['properties']['category']['enum'] == ['Food', 'Other']
        assert HINTS in command[command.index('--system-prompt') + 1]
        assert kwargs['input'] == '{"expenses": []}'
        return SimpleNamespace(returncode=0, stdout=json.dumps(
            {'structured_output': {'categories': [{'id': 'id-1', 'category': category}]}}))
    provider = ClaudeCliProvider({'model': 'claude-haiku-5-5'}, runner=run)
    assert provider.ask(HINTS, '{"expenses": []}', {'properties': {'categories': {
        'items': {'properties': {'category': {'enum': ['Food', 'Other']}}}}}}) == {
        'categories': [{'id': 'id-1', 'category': category}]}


@pytest.mark.parametrize('result', [
    SimpleNamespace(returncode=1, stdout=''),
    SimpleNamespace(returncode=0, stdout='not json'),
    SimpleNamespace(returncode=0, stdout=json.dumps({'is_error': True})),
    SimpleNamespace(returncode=0, stdout=json.dumps({'structured_output': ['not', 'a', 'dict']})),
])
def test_cli_ask_rejects_bad_responses(no_api_env, result):
    def run(command, **kwargs):
        if 'auth' in command:
            return _auth_ok(command)
        return result
    with pytest.raises(ProviderError):
        ClaudeCliProvider({}, runner=run).ask('i', 't', {})


def test_cli_rejects_api_billing(monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-no-real-key')
    with pytest.raises(ProviderError, match='API'):
        ClaudeCliProvider({}).ask('i', 't', {})


def test_cli_refuses_non_subscription_auth(monkeypatch):
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    runner = lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"authMethod":"api_key"}')
    with pytest.raises(ProviderError, match='abbonamento'):
        ClaudeCliProvider({}, runner=runner).ask('i', 't', {})


def test_cli_binary_defaults_to_claude_bin_env(monkeypatch):
    monkeypatch.setenv('CLAUDE_BIN', '/opt/claude')
    assert ClaudeCliProvider({}).binary == '/opt/claude'
    assert ClaudeCliProvider({'binary': '/usr/bin/claude'}).binary == '/usr/bin/claude'


# --- ApiProvider ---

MISTRAL_SETTINGS = {'provider': 'api', 'base_url': 'https://api.mistral.ai/v1',
                    'model': 'mistral-medium-latest', 'api_key_env': 'MISTRAL_API_KEY'}


def _api_request(calls, answer={'categories': []}):
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        return {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'rispondi', 'arguments': json.dumps(answer)}}]}}]}
    return request


def test_api_ask_forces_tool_call_and_parses_arguments(monkeypatch):
    monkeypatch.setenv('MISTRAL_API_KEY', 'test-no-real-key')
    calls = []
    provider = ApiProvider(MISTRAL_SETTINGS, request=_api_request(calls, {'categories': [{'id': 'id-1', 'category': 'Food'}]}))
    schema = {'type': 'object'}
    result = provider.ask(HINTS, '{"expenses": []}', schema)
    assert result == {'categories': [{'id': 'id-1', 'category': 'Food'}]}
    method, path, body = calls[0]
    assert (method, path) == ('POST', '/chat/completions')
    assert body['model'] == 'mistral-medium-latest'
    assert body['tool_choice'] == {'type': 'function', 'function': {'name': 'rispondi'}}
    assert body['tools'][0]['function']['parameters'] == schema
    assert HINTS in body['messages'][0]['content'] and 'rispondi' in body['messages'][0]['content']
    assert body['messages'][1] == {'role': 'user', 'content': '{"expenses": []}'}


@pytest.mark.parametrize('data', [
    {'choices': [{'message': {'content': 'no tool call'}}]},
    {'choices': [{'message': {'tool_calls': [{'function': {'arguments': 'not json'}}]}}]},
    {'choices': [{'message': {'tool_calls': [{'function': {'arguments': '[1, 2]'}}]}}]},
])
def test_api_ask_rejects_invalid_responses(monkeypatch, data):
    monkeypatch.setenv('MISTRAL_API_KEY', 'test-no-real-key')
    provider = ApiProvider(MISTRAL_SETTINGS, request=lambda *a: data)
    with pytest.raises(ProviderError, match='risultato'):
        provider.ask('i', 't', {})


def test_api_ask_wraps_http_errors(monkeypatch):
    monkeypatch.setenv('MISTRAL_API_KEY', 'test-no-real-key')
    def failing(method, path, payload=None):
        raise RuntimeError('HTTP 429: https://api.mistral.ai/v1/chat/completions')
    with pytest.raises(ProviderError, match='API del modello'):
        ApiProvider(MISTRAL_SETTINGS, request=failing).ask('i', 't', {})


def test_api_requires_base_url_and_model():
    with pytest.raises(ValueError, match='base_url'):
        ApiProvider({'provider': 'api', 'model': 'm'})


def test_api_requires_key_env_and_sends_bearer(monkeypatch):
    monkeypatch.delenv('MISTRAL_API_KEY', raising=False)
    with pytest.raises(ProviderError, match='MISTRAL_API_KEY'):
        ApiProvider(MISTRAL_SETTINGS, request=lambda *a: {})
    monkeypatch.setenv('MISTRAL_API_KEY', 'test-no-real-key')
    captured = {}
    def fake_json_client(base, headers=None, **kwargs):
        captured.update(base=base, headers=headers)
        return lambda *a: {}
    monkeypatch.setattr(api_module, 'json_client', fake_json_client)
    ApiProvider(MISTRAL_SETTINGS)
    assert captured['base'] == 'https://api.mistral.ai/v1'
    assert captured['headers']['Authorization'] == 'Bearer test-no-real-key'


# --- registro ---

def test_build_provider_defaults_to_claude_cli():
    assert isinstance(build_provider({}), ClaudeCliProvider)


def test_build_provider_unknown_name_is_listed():
    with pytest.raises(ValueError, match='sconosciuto'):
        build_provider({'provider': 'nope'})
    assert set(PROVIDERS) == {'claude-cli', 'api'}
