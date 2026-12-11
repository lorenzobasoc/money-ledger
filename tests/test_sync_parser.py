from datetime import date
from decimal import Decimal

import pytest

from expenses.importer.sources.notion import SourceLine, parse_page


def lines(text):
    return [SourceLine('block', i, line) for i, line in enumerate(text.splitlines())]


def test_text_currency_shared_numeric_merchant_and_tick():
    result = parse_page('page', lines('Valuta: USD\n\n9\nLunch 130 B\nTaxi 130 B ✅\n\n10\nCoffee 110 B'), today=date(2026, 11, 10))
    assert [(e.day, e.description, e.amount, e.shared, e.checked) for e in result] == [
        (9, 'Lunch', Decimal('130'), True, False),
        (9, 'Taxi', Decimal('130'), True, True),
        (10, 'Coffee', Decimal('110'), True, False)]
    assert result[0].currency == 'USD'


def test_deleting_other_lines_does_not_change_identity():
    before = parse_page('page', lines('Valuta: EUR\n12\npane 12 ✅\nlatte 1'), today=date(2026, 11, 12))
    after = parse_page('page', lines('Valuta: EUR\n12\nlatte 1'), today=date(2026, 11, 12))
    assert before[1].source_id == after[0].source_id


def test_duplicate_purchases_have_distinct_ids():
    result = parse_page('p', lines('Valuta: EUR\n12\npane 12\npane 12'), today=date(2026, 11, 12))
    assert len({e.source_id for e in result}) == 2


@pytest.mark.parametrize('text', ['12\npane 2', 'Valuta: USD\n32\npane 2', 'Valuta: EUR\n12\npane NaN',
                                  'Valuta: EUR\n12\npane -2', 'Valuta: EUR\npane 2'])
def test_rejects_invalid_input(text):
    with pytest.raises(ValueError):
        parse_page('p', lines(text), today=date(2026, 11, 12))


def test_currency_from_page_property_without_body_header():
    result = parse_page('p', lines('9\nLunch 130 B'), today=date(2026, 11, 10), currency='USD')
    assert result[0].currency == 'USD'
    assert result[0].description == 'Lunch'


def test_body_header_cannot_override_currency_property():
    with pytest.raises(ValueError, match='valuta|Valuta'):
        parse_page('p', lines('Valuta: EUR\n9\nLunch 130'), today=date(2026, 11, 10), currency='USD')


def test_source_id_is_stable_across_releases():
    # Calcolato col codice precedente: se cambia, le spese già importate vengono reimportate.
    result = parse_page('page', [SourceLine('block', 0, '9'), SourceLine('block', 1, 'Lunch 12,50 B')],
                        today=date(2026, 11, 10), currency='EUR')
    assert result[0].source_id == 'a9ab6613e7a31a57d1f939ad2526cb2941614131fa68fbd32170308a370ed5c5'
