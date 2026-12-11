import pytest

from expenses.config import Config
from expenses.importer import sources


def cfg(*enabled):
    return Config({}, '', '', {}, list(enabled))


def test_default_config_builds_one_notion_source_per_page(monkeypatch):
    monkeypatch.setenv('NOTION_TOKEN', 't')
    monkeypatch.setenv('NOTION_PAGE_IDS', 'a, b,a')
    assert [s.key for s in sources.build_sources(Config({}, '', '', {}))] == ['a', 'b']


def test_empty_page_list_is_an_error(monkeypatch):
    monkeypatch.setenv('NOTION_TOKEN', 't')
    monkeypatch.setenv('NOTION_PAGE_IDS', ' ,')
    with pytest.raises(ValueError, match='NOTION_PAGE_IDS'):
        sources.build_sources(cfg('notion'))


def test_unknown_source_is_named():
    with pytest.raises(ValueError, match='banca'):
        sources.build_sources(cfg('banca'))


def test_no_enabled_source_is_an_error():
    with pytest.raises(ValueError, match='Nessuna fonte'):
        sources.build_sources(cfg())


def test_duplicate_keys_are_rejected(monkeypatch):
    class Fake:
        key = 'same'
    monkeypatch.setitem(sources.SOURCES, 'a', lambda: [Fake()])
    monkeypatch.setitem(sources.SOURCES, 'b', lambda: [Fake()])
    with pytest.raises(ValueError, match='same'):
        sources.build_sources(cfg('a', 'b'))
