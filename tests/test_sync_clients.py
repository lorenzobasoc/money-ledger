from datetime import date
import json
import os
from types import SimpleNamespace

import pytest

from expenses.notion_sync.claude import classify
from expenses.notion_sync.model import SourceLine, parse_page
from expenses.notion_sync.notion import Notion

CATEGORIES = {"Food": "Food label", "Other": "Other label"}
HINTS = "Regola di test: Pizza: Food."


def block(text, identifier='b'):
    return {'id': identifier, 'type': 'paragraph', 'has_children': False,
            'paragraph': {'rich_text': [{'type': 'text', 'text': {'content': text}, 'plain_text': text, 'annotations': {'bold': True}}]}}


def test_read_pagination_and_tick_preserves_other_lines_and_style():
    original = block('Valuta: USD\n9\nLunch 130 B\nTaxi 90')
    calls = []
    def request(method, path, payload=None):
        calls.append((method, path, payload))
        if 'children' in path:
            return {'results': [original], 'has_more': False}
        if method == 'GET':
            return original
        return {}
    client = Notion(request)
    expenses = parse_page('p', client.read_page('p'), today=date(2026, 11, 10))
    client.mark_imported(expenses[:1])
    rich = calls[-1][2]['paragraph']['rich_text']
    assert ''.join(r['text']['content'] for r in rich) == 'Valuta: USD\n9\nLunch 130 B ✅\nTaxi 90'
    assert rich[0]['annotations']['bold'] is True
    assert calls[-1][0] == 'PATCH'


def test_notion_does_not_overwrite_concurrent_edit():
    old = block('Valuta: EUR\n9\ncena 12')
    new = block('Valuta: EUR\n9\ncena 99')
    def request(method, path, payload=None):
        assert method == 'GET'
        return {'results': [old], 'has_more': False} if 'children' in path else new
    client = Notion(request)
    expenses = parse_page('p', client.read_page('p'), today=date(2026, 11, 10))
    with pytest.raises(ValueError, match='modificat'):
        client.mark_imported(expenses)


def test_tick_rejects_changed_day_header_even_when_expense_unchanged():
    old = block('Valuta: EUR\n9\ncena 12')
    new = block('Valuta: EUR\n10\ncena 12')
    def request(method, path, payload=None):
        assert method == 'GET'
        return {'results': [old], 'has_more': False} if 'children' in path else new
    client = Notion(request)
    expenses = parse_page('p', client.read_page('p'), today=date(2026, 11, 10))
    with pytest.raises(ValueError, match='modificat'):
        client.mark_imported(expenses)


def test_notion_pagination_keeps_block_order():
    def request(method, path, payload=None):
        if 'start_cursor=next' in path:
            return {'results': [block('cena 12', 'c')], 'has_more': False}
        return {'results': [block('Valuta: EUR\n9', 'a')], 'has_more': True, 'next_cursor': 'next'}
    client = Notion(request)
    result = parse_page('p', client.read_page('p'), today=date(2026, 11, 10))
    assert result[0].description == 'cena'
    assert result[0].block_id == 'c'


def test_currency_is_read_from_notion_select_property():
    def request(method, path, payload=None):
        assert (method, path) == ('GET', '/pages/p')
        return {'properties': {'Valuta': {'type': 'select', 'select': {'name': 'USD'}}}}
    assert Notion(request).read_currency('p') == 'USD'


@pytest.mark.parametrize('properties', [{}, {'Valuta': {'type': 'select', 'select': None}}, {'Valuta': {'type': 'rich_text', 'rich_text': []}}])
def test_currency_select_required(properties):
    with pytest.raises(ValueError, match='Valuta'):
        Notion(lambda *args: {'properties': properties}).read_currency('p')


def _auth_ok(command, **kwargs):
    return SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}')


@pytest.fixture
def no_api_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith('ANTHROPIC_') or name.startswith('CLAUDE_CODE_USE_'):
            monkeypatch.delenv(name)


@pytest.mark.parametrize('category', ['Food', 'Other'])
def test_claude_validates_output_and_uses_no_tools(no_api_env, category):
    expenses = parse_page('p', [SourceLine('b', 0, 'Valuta: EUR'), SourceLine('b', 1, '9'), SourceLine('b', 2, 'pizza 12')], today=date(2026, 11, 9))
    def run(command, **kwargs):
        if 'auth' in command:
            return _auth_ok(command)
        assert command[command.index('--model') + 1] == 'claude-haiku-5-5'
        assert command[command.index('--tools') + 1] == ''
        assert '--bare' not in command
        schema = json.loads(command[command.index('--json-schema') + 1])
        allowed = schema['properties']['categories']['items']['properties']['category']['enum']
        assert allowed == ['Food', 'Other']
        assert HINTS in command[command.index('--system-prompt') + 1]
        sent = json.loads(kwargs['input'])
        assert sent['examples'] == [{'description': 'Pizza', 'category': 'Food'}]
        assert [e['description'] for e in sent['expenses']] == ['pizza']
        return SimpleNamespace(returncode=0, stdout=json.dumps({'structured_output': {'categories': [{'id': expenses[0].source_id, 'category': category}]}}))
    result = classify(expenses, [{'description': 'Pizza', 'category': 'Food'}], CATEGORIES, HINTS, runner=run)
    assert result == {expenses[0].source_id: CATEGORIES[category]}


@pytest.mark.parametrize('output', [
    {'categories': []},
    {'categories': [{'id': 'other-id', 'category': 'Food'}]},
    {'categories': [{'id': 'ID', 'category': 'Unknown'}]},
])
def test_claude_rejects_invalid_structured_output(no_api_env, output):
    expenses = parse_page('p', [SourceLine('b', 0, 'Valuta: EUR'), SourceLine('b', 1, '9'), SourceLine('b', 2, 'pizza 12')], today=date(2026, 11, 9))
    output = json.loads(json.dumps(output).replace('"ID"', json.dumps(expenses[0].source_id)))
    def run(command, **kwargs):
        if 'auth' in command:
            return _auth_ok(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps({'structured_output': output}))
    with pytest.raises(ValueError):
        classify(expenses, [], CATEGORIES, HINTS, runner=run)


def test_claude_rejects_api_billing(monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'test-no-real-key')
    with pytest.raises(ValueError, match='API'):
        classify([object()], [], CATEGORIES, HINTS)


def test_claude_refuses_non_subscription_auth(monkeypatch):
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    with pytest.raises(ValueError, match='abbonamento'):
        classify([object()], [], CATEGORIES, HINTS,
                 runner=lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"authMethod":"api_key"}'))
