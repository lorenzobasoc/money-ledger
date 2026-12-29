from datetime import date

import pytest

from expenses.importer.sources.notion import Notion, parse_page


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
    assert result[0].ref == 'c'


def test_currency_is_read_from_notion_select_property():
    def request(method, path, payload=None):
        assert (method, path) == ('GET', '/pages/p')
        return {'properties': {'Valuta': {'type': 'select', 'select': {'name': 'USD'}}}}
    assert Notion(request).read_currency('p') == 'USD'


@pytest.mark.parametrize('properties', [{}, {'Valuta': {'type': 'select', 'select': None}}, {'Valuta': {'type': 'rich_text', 'rich_text': []}}])
def test_currency_select_required(properties):
    with pytest.raises(ValueError, match='Valuta'):
        Notion(lambda *args: {'properties': properties}).read_currency('p')
