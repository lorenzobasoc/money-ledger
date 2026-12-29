from datetime import date
from decimal import Decimal
from pathlib import Path
import logging
import sys

import pytest

from expenses.conversion import Rate
from expenses.config import Config
from expenses.domain import Entry, Expense
from expenses.importer import run
from expenses.importer.journal import Journal, check_continuity
from expenses.importer.run import build_classifier, import_source
from expenses.importer.sources.notion import NotionSource, SourceLine
from expenses.service import sync_lock_path, write_lock
from expenses.storage.memory import MemoryStore

CATEGORIES = {"Food": "Food label", "Other": "Other label"}
HINTS = "Regola di test: Pizza: Food."


class Notion:
    def __init__(self):
        self.text = 'Valuta: EUR\n9\nLunch 12 B'
        self.fail_tick = False
    def read_currency(self, page):
        return getattr(self, 'currency', 'EUR')
    def read_page(self, page):
        return [SourceLine('b', i, text) for i, text in enumerate(self.text.split('\n'))]
    def mark_imported(self, expenses):
        if self.fail_tick:
            raise RuntimeError('Notion unavailable')
        lines = self.text.split('\n')
        for e in expenses:
            if not lines[e.line_index].endswith('✅'):
                lines[e.line_index] += ' ✅'
        self.text = '\n'.join(lines)


class Store(MemoryStore):
    """MemoryStore that counts the batches written, as the sheet store writes one batch per call."""
    def __init__(self):
        super().__init__()
        self.writes = 0
    def add_imports(self, records):
        self.writes += 1
        super().add_imports(records)


def classifier(expenses, examples):
    return {e.source_id: 'Food label' for e in expenses}


def first_record(store):
    return next(iter(store.imports().values()))


def test_commit_then_tick_failure_retry_does_not_duplicate_and_month_is_pinned(tmp_path):
    notion, store = Notion(), Store()
    with Journal(tmp_path / 'sync.db') as journal:
        notion.fail_tick = True
        with pytest.raises(RuntimeError):
            import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        assert store.writes == 1
        assert first_record(store)['personal_eur'] == '6.00'
        notion.fail_tick = False
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 12, 1), classifier=lambda *args: pytest.fail('must not classify twice'))
        assert store.writes == 1
        assert notion.text.endswith('✅')
        assert first_record(store)['date'] == '2026-11-09'


def test_delete_imported_then_add_new_expense_and_currency(tmp_path):
    notion, store = Notion(), Store()
    with Journal(tmp_path / 'sync.db') as journal:
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        notion.text = 'Valuta: EUR'
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        notion.text = 'Valuta: EUR\n10\nCoffee 2'
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        assert store.writes == 2
        assert len(store.imports()) == 2
        notion.text = 'Valuta: EUR'
        assert import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier) == []


def test_dry_run_has_no_external_writes_and_no_state_file(tmp_path):
    notion, store = Notion(), Store()
    path = tmp_path / 'sync.db'
    with Journal(path, dry_run=True) as journal:
        preview = import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), dry_run=True, classifier=classifier)
    assert preview[0]['shared_eur'] == '6.00'
    assert store.writes == 0
    assert not notion.text.endswith('✅')
    assert not path.exists()


def test_checked_lines_are_not_imported(tmp_path):
    notion, store = Notion(), Store()
    notion.text += ' ✅'
    with Journal(tmp_path / 'sync.db') as journal:
        assert import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=lambda *args: pytest.fail()) == []
    assert store.writes == 0


def test_lost_journal_fails_closed_instead_of_duplicating(tmp_path):
    notion, store = Notion(), Store()
    notion.fail_tick = True
    with Journal(tmp_path / 'original.db') as journal:
        with pytest.raises(RuntimeError):
            import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
    with Journal(tmp_path / 'lost.db') as journal:
        with pytest.raises(ValueError, match='journal'):
            import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
    assert store.writes == 1


@pytest.mark.parametrize('edited', ['Lunch 99 B ✅', 'Lunch 99 B'])
def test_edit_imported_expense_does_not_block_unchecked_expenses(tmp_path, edited):
    notion, store = Notion(), Store()
    with Journal(tmp_path / 'sync.db') as journal:
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        notion.text = f'Valuta: EUR\n9\n{edited}\nCoffee 2'
        preview = import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        assert [r['description'] for r in preview] == (['Coffee'] if edited.endswith('✅') else ['Lunch', 'Coffee'])
        assert all(line.endswith('✅') for line in notion.text.split('\n')[2:])
        assert first_record(store)['amount'] == '12'
        assert import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=lambda *args: pytest.fail()) == []
    assert store.writes == 2


def test_removed_tick_is_restored_without_duplicate_import(tmp_path):
    notion, store = Notion(), Store()
    with Journal(tmp_path / 'sync.db') as journal:
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier)
        notion.text = 'Valuta: EUR\n9\nLunch 12 B'
        assert import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=lambda *args: pytest.fail()) == []
        assert notion.text.endswith('✅')
    assert store.writes == 1


def test_lost_journal_checks_previous_year_before_new_year_import(tmp_path):
    store = Store()
    store.add_imports([{'id': 'previous-year-import', 'date': '2026-12-09', 'description': 'Lunch',
                        'category': 'Food label', 'personal_eur': '6.00', 'shared_eur': '6.00', 'shared': True}])
    writes_before = store.writes
    with Journal(tmp_path / 'lost.db') as journal:
        with pytest.raises(ValueError, match='journal'):
            check_continuity(journal, store)
    assert store.writes == writes_before


def test_worker_uses_currency_select_without_text_header(tmp_path):
    notion, store = Notion(), Store()
    notion.text = '9\nLunch 12 B'
    notion.currency = 'USD'
    def rate(currency, day):
        assert currency == 'USD'
        return Rate('USD', day, day, Decimal('0.9'))
    with Journal(tmp_path / 'sync.db') as journal:
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=classifier, rate_getter=rate)
    record = first_record(store)
    assert record['personal_eur'] == '5.40'
    assert record['shared_eur'] == '5.40'


def test_sync_passes_recent_store_entries_to_classifier(tmp_path):
    notion, store = Notion(), Store()
    store.add([Expense(date(2026, 11, 2), 'Pizza', 'Food label', Decimal('5.00'), Decimal('0'), False)])
    seen = {}
    def spy(expenses, examples):
        seen['examples'] = list(examples)
        return {e.source_id: 'Food label' for e in expenses}
    with Journal(tmp_path / 'sync.db') as journal:
        import_source(NotionSource(notion, 'p'), journal, store, date(2026, 11, 10), classifier=spy)
    assert seen['examples'] == [Entry(date(2026, 11, 2), 'Pizza', 'Food label', Decimal('5.00'))]


def test_build_classifier_sends_category_keys_and_hints(monkeypatch):
    settings = {'provider': 'api', 'base_url': 'https://api.mistral.ai/v1', 'model': 'm'}
    cfg = Config(CATEGORIES, 'Alex', HINTS, {}, classifier=settings)
    calls = {}
    provider = object()
    def fake_build_provider(received):
        calls['settings'] = received
        return provider
    def fake_classify(expenses, examples, categories, hints, *, provider):
        calls.update(examples=examples, categories=categories, hints=hints, provider=provider)
        return {}
    monkeypatch.setattr(run, 'build_provider', fake_build_provider)
    monkeypatch.setattr(run, 'classify', fake_classify)
    examples = [Entry(date(2026, 11, 2), 'Pizza', 'Food label', Decimal('5.00'))]
    build_classifier(cfg)([], examples)
    assert calls == {'settings': settings, 'examples': [{'description': 'Pizza', 'category': 'Food'}],
                     'categories': CATEGORIES, 'hints': HINTS, 'provider': provider}


def test_sync_lock_path_default_is_shared_with_api(monkeypatch):
    monkeypatch.delenv('SYNC_LOCK_PATH', raising=False)
    assert sync_lock_path() == Path('data/notion-sync.lock')
    monkeypatch.setenv('SYNC_LOCK_PATH', '/var/tmp/custom.lock')
    assert sync_lock_path() == Path('/var/tmp/custom.lock')


def test_busy_lock_skips_the_run_without_touching_remote(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    lock, state = tmp_path / 'sync.lock', tmp_path / 'sync.db'
    monkeypatch.setenv('SYNC_LOCK_PATH', str(lock))
    monkeypatch.setenv('SYNC_STATE_PATH', str(state))
    monkeypatch.setattr(sys, 'argv', ['run'])
    with write_lock(lock):
        assert run.main() == 0
    assert not state.exists()
    assert 'già in corso' in caplog.text
