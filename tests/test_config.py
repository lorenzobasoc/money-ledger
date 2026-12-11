from pathlib import Path

import pytest

from expenses.config import load


def test_load_example():
    cfg = load(Path("config/expenses.example.toml"))
    assert cfg.categories["Food"] == "Food label" and cfg.shared_with == "Alex"
    assert cfg.storage["backend"] == "google-sheets"


@pytest.mark.parametrize("toml,missing", [
    ('[storage]\nbackend="google-sheets"\n', "categories"),
    ('[categories]\nFood="x"\n', "storage"),
])
def test_missing_section_is_named(tmp_path, toml, missing):
    p = tmp_path / "c.toml"
    p.write_text(toml)
    with pytest.raises(ValueError, match=missing):
        load(p)


def test_load_without_argument_reads_env_path(tmp_path, monkeypatch):
    p = tmp_path / "c.toml"
    p.write_text('[categories]\nFood="x"\n[storage]\nbackend="google-sheets"\n')
    monkeypatch.setenv("EXPENSES_CONFIG_PATH", str(p))
    assert load().categories == {"Food": "x"}


def test_sources_default_to_notion():
    assert load(Path("config/expenses.example.toml")).sources == ["notion"]


@pytest.mark.parametrize("section,expected", [('', ["notion"]), ('[sources]\nenabled=["x"]\n', ["x"])])
def test_enabled_sources(tmp_path, section, expected):
    p = tmp_path / "c.toml"
    p.write_text('[categories]\nFood="x"\n[storage]\nbackend="google-sheets"\n' + section)
    assert load(p).sources == expected


def test_sources_must_be_a_list(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[categories]\nFood="x"\n[storage]\nbackend="google-sheets"\n[sources]\nenabled="notion"\n')
    with pytest.raises(ValueError, match="enabled"):
        load(p)
