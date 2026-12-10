import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from expenses.config import Config
from expenses.domain import Entry, Expense, Month
from expenses.storage import build_store
from expenses.storage.google_sheets import GoogleSheetsStore, shared_rows

CATEGORIES = {"Food": "Food label", "Other": "Other label"}
HEADERS = ['Data', 'Descrizione', 'Tipologia', 'Importo']


class Worksheet:
    def __init__(self, title, identifier, shared=None, main=None):
        self.title, self.id = title, identifier
        self.row_count, self.col_count = 100, 10
        self.shared = shared or []
        self.main = main

    def get(self, range_name, **kwargs):
        if range_name == 'A:D':
            return self.main if self.main is not None else [HEADERS, [8, 'vecchia', 'Other label', 1]]
        return self.shared


class Spreadsheet:
    def __init__(self, shared=None):
        self.month = Worksheet('Novembre', 1, shared)
        self.ledger = Worksheet('_colf_imports', 2)
        self.calls = []

    def worksheets(self):
        return [self.month, self.ledger]

    def fetch_sheet_metadata(self, params=None):
        fmt = getattr(self, 'money_format', None)
        cell = {'userEnteredFormat': {'numberFormat': fmt}} if fmt else {}
        return {'sheets': [{'data': [{'rowData': [{'values': [cell]}]}]}]}

    def batch_update(self, body):
        self.calls.append(body)


class MonthSheet:
    def __init__(self, title, main, shared):
        self.title, self.main, self.shared = title, main, shared

    def get(self, range_name, **kwargs):
        return self.main if range_name == 'A:D' else self.shared


def store_for(spreadsheet):
    return GoogleSheetsStore(lambda _id: spreadsheet, {"2026": "sheet-2026"}, CATEGORIES)


def item(identifier='id'):
    return {'id': identifier, 'date': '2026-11-09', 'description': 'Cena', 'category': 'Food label',
            'personal_eur': '1.75', 'shared_eur': '1.76', 'shared': True, 'currency': 'USD',
            'amount': '130', 'rate': '0.027', 'rate_date': '2026-11-09'}


def expense(**changes):
    base = Expense(date(2026, 11, 9), 'Cena', 'Food label', Decimal('1.75'), Decimal('1.76'), True)
    return Expense(**{**base.__dict__, **changes})


def updates_of(spreadsheet):
    return [r['updateCells'] for r in spreadsheet.calls[0]['requests'] if 'updateCells' in r]


def test_shared_layout_and_preservation():
    assert shared_rows([[8], ['pizza', 2]], [item()]) == [[8, ''], ['pizza', 2], ['', ''], [9, ''], ['Cena', 1.76]]
    with pytest.raises(ValueError):
        shared_rows([['Quota', 'Cena', '10']], [item()])


def test_single_atomic_request_main_shared_and_ledger():
    spreadsheet = Spreadsheet()
    store_for(spreadsheet).add_imports([item()])
    assert len(spreadsheet.calls) == 1
    main, shared, ledger = updates_of(spreadsheet)
    assert main['start'] == {'sheetId': 1, 'rowIndex': 2, 'columnIndex': 0}
    assert main['rows'][0]['values'][3]['userEnteredValue'] == {'numberValue': 1.75}
    assert shared['start']['rowIndex'] == 22
    assert shared['rows'][1]['values'][1]['userEnteredValue'] == {'numberValue': 1.76}
    record = json.loads(ledger['rows'][0]['values'][1]['userEnteredValue']['stringValue'])
    assert record['id'] == 'id' and record['shared_eur'] == '1.76'


def test_invalid_legacy_layout_never_writes():
    spreadsheet = Spreadsheet([['Quota', 'Pizza', 10]])
    with pytest.raises(ValueError):
        store_for(spreadsheet).add_imports([item()])
    assert spreadsheet.calls == []


def test_existing_sheet_header_whitespace_is_preserved():
    spreadsheet = Spreadsheet()
    spreadsheet.month.main = [['Data', 'Descrizione', 'Tipologia', ' Importo'], [8, 'vecchia', 'Other label', 1]]
    store_for(spreadsheet).add_imports([item()])
    assert updates_of(spreadsheet)[0]['start']['rowIndex'] == 2


def test_shared_appends_even_when_new_day_is_earlier():
    existing = [[10], ['pizza', 2]]
    assert shared_rows(existing, [item()]) == [[10, ''], ['pizza', 2], ['', ''], [9, ''], ['Cena', 1.76]]
    assert existing == [[10], ['pizza', 2]]


def test_shared_appends_to_last_day_without_rewriting_earlier_groups():
    existing = [[9], ['pranzo', 4], ['', ''], [10], ['pizza', 2]]
    expense_row = {**item(), 'date': '2026-11-10'}
    assert shared_rows(existing, [expense_row]) == [[9, ''], ['pranzo', 4], ['', ''], [10, ''], ['pizza', 2], ['Cena', 1.76]]


def test_google_shared_write_targets_only_new_tail_rows():
    spreadsheet = Spreadsheet([[9], ['pizza', 2]])
    store_for(spreadsheet).add_imports([item()])
    updates = updates_of(spreadsheet)
    assert updates[1]['start'] == {'sheetId': 1, 'rowIndex': 24, 'columnIndex': 6}
    assert len(updates[1]['rows']) == 1


def test_main_and_shared_amounts_have_euro_currency_format():
    spreadsheet = Spreadsheet()
    store_for(spreadsheet).add_imports([item()])
    updates = updates_of(spreadsheet)
    for cell in (updates[0]['rows'][0]['values'][3], updates[1]['rows'][1]['values'][1]):
        fmt = cell['userEnteredFormat']['numberFormat']
        assert fmt['type'] == 'CURRENCY'
        assert '€' in fmt['pattern']


def test_money_cells_are_right_aligned_without_changing_other_alignment():
    spreadsheet = Spreadsheet()
    store_for(spreadsheet).add_imports([item()])
    alignments = [r['repeatCell'] for r in spreadsheet.calls[0]['requests'] if 'repeatCell' in r]
    assert len(alignments) == 2
    assert [a['range'] for a in alignments] == [
        {'sheetId': 1, 'startRowIndex': 2, 'endRowIndex': 3, 'startColumnIndex': 3, 'endColumnIndex': 4},
        {'sheetId': 1, 'startRowIndex': 22, 'endRowIndex': 24, 'startColumnIndex': 7, 'endColumnIndex': 8}]
    assert all(a['cell']['userEnteredFormat']['horizontalAlignment'] == 'RIGHT' for a in alignments)
    assert all(a['fields'] == 'userEnteredFormat.horizontalAlignment' for a in alignments)


def test_amounts_inherit_existing_accounting_format_instead_of_replacing_it():
    spreadsheet = Spreadsheet()
    spreadsheet.money_format = {'type': 'NUMBER', 'pattern': '_-* #,##0.00" €"_-'}
    store_for(spreadsheet).add_imports([item()])
    updates = updates_of(spreadsheet)
    for cell in (updates[0]['rows'][0]['values'][3], updates[1]['rows'][1]['values'][1]):
        assert cell['userEnteredFormat']['numberFormat'] == spreadsheet.money_format


def test_recent_takes_latest_rows_across_months_with_labels():
    spreadsheet = Spreadsheet()
    october = Worksheet('Ottobre', 3, main=[HEADERS, [1, 'a', 'Other label', 1], [2, 'b', 'Food', 2]])
    spreadsheet.month.main = [HEADERS, ['x', 'c', 'Food label', 3], ['', 'd', 'sconosciuta', 4]]
    spreadsheet.worksheets = lambda: [october, spreadsheet.month]
    assert store_for(spreadsheet).recent(date(2026, 11, 30), 2) == [
        Entry(date(2026, 10, 2), 'b', 'Food label', Decimal('2')),
        Entry(date(2026, 11, 1), 'c', 'Food label', Decimal('3'))]


def test_recent_reads_previous_year_only_when_more_are_needed():
    sheets = {'sheet-2025': SimpleNamespace(
                  worksheets=lambda: [Worksheet('Dicembre', 1, main=[HEADERS, [30, 'old', 'Other label', 5]])]),
              'sheet-2026': Spreadsheet()}
    sheets['sheet-2026'].month = Worksheet('Gennaio', 1, main=[HEADERS, [9, 'new', 'Food label', 6]])
    sheets['sheet-2026'].worksheets = lambda: [sheets['sheet-2026'].month]
    store = GoogleSheetsStore(sheets.__getitem__, {'2025': 'sheet-2025', '2026': 'sheet-2026'}, CATEGORIES)
    assert [e.description for e in store.recent(date(2026, 1, 15), 2)] == ['old', 'new']
    assert [e.description for e in store.recent(date(2026, 1, 15), 1)] == ['new']


def test_month_is_empty_when_month_tab_is_missing():
    store = GoogleSheetsStore(lambda _id: SimpleNamespace(worksheets=lambda: []), {'2026': 'x'}, CATEGORIES)
    assert store.month(2026, 12) == Month([], [])


def test_add_writes_main_and_shared_without_ledger():
    spreadsheet = Spreadsheet()
    store_for(spreadsheet).add([expense()])
    assert len(spreadsheet.calls) == 1
    requests = spreadsheet.calls[0]['requests']
    assert not any('addSheet' in r for r in requests)
    updates = updates_of(spreadsheet)
    assert [u['start']['sheetId'] for u in updates] == [1, 1]
    assert updates[0]['start'] == {'sheetId': 1, 'rowIndex': 2, 'columnIndex': 0}
    assert updates[1]['start']['rowIndex'] == 22 and updates[1]['start']['columnIndex'] == 6


def test_add_missing_tab_raises_and_empty_is_noop():
    spreadsheet = Spreadsheet()
    store_for(spreadsheet).add([])
    assert spreadsheet.calls == []
    with pytest.raises(ValueError, match="Marzo"):
        store_for(spreadsheet).add([expense(day=date(2026, 3, 1))])
    assert spreadsheet.calls == []


def test_month_parses_main_and_shared():
    main = [HEADERS, [8, 'Market', 'Food label', 3.25], [9, 'Taxi', 'Other label', 4], []]
    sheet = MonthSheet('Dicembre', main, [[8, ''], ['cena', 6.5]])
    store = GoogleSheetsStore(lambda _id: SimpleNamespace(worksheets=lambda: [sheet]), {'2026': 'x'}, CATEGORIES)
    assert store.month(2026, 12) == Month(
        rows=[Entry(date(2026, 12, 8), 'Market', 'Food label', Decimal('3.25')),
              Entry(date(2026, 12, 9), 'Taxi', 'Other label', Decimal('4'))],
        shared=[Entry(date(2026, 12, 8), 'cena', '', Decimal('6.5'))])


def test_remove_deletes_last_match_and_empty_shared_day():
    main = [HEADERS, [9, 'Cena', 'Food label', 1.75], [9, 'Cena', 'Food label', 1.75], [10, 'Taxi', 'Other label', 4]]
    sheet = MonthSheet('Novembre', main, [[8, ''], ['pizza', 2], ['', ''], [9, ''], ['Cena', 1.76]])
    sheet.id, sheet.row_count, sheet.col_count = 1, 100, 10
    calls = []
    spreadsheet = SimpleNamespace(worksheets=lambda: [sheet], batch_update=calls.append,
                                  fetch_sheet_metadata=lambda params=None: {})
    GoogleSheetsStore(lambda _id: spreadsheet, {'2026': 'x'}, CATEGORIES).remove([expense()])
    requests = calls[0]['requests']
    assert [r['deleteRange']['range']['startRowIndex'] for r in requests if 'deleteRange' in r] == [2]
    shared = next(r['updateCells'] for r in requests if 'updateCells' in r)
    cells = [[c.get('userEnteredValue', {}) for c in row['values']] for row in shared['rows']]
    assert cells[1] == [{'stringValue': 'pizza'}, {'numberValue': 2.0}]
    assert cells[2:] == [[{}, {}]] * 3  # riga, intestazione del 9 e separatore svuotati


def test_remove_missing_row_writes_nothing():
    sheet = MonthSheet('Novembre', [HEADERS], [])
    calls = []
    store = GoogleSheetsStore(lambda _id: SimpleNamespace(worksheets=lambda: [sheet], batch_update=calls.append),
                              {'2026': 'x'}, CATEGORIES)
    with pytest.raises(ValueError):
        store.remove([expense()])
    assert calls == []


def test_unconfigured_year_is_named():
    store = GoogleSheetsStore(lambda _id: None, {"2026": "x"}, {})
    with pytest.raises(ValueError, match="2027"):
        store.month(2027, 1)


def test_missing_credentials_env_is_named(monkeypatch):
    monkeypatch.delenv("MONEY_LEDGER_TEST_MISSING_CREDENTIALS", raising=False)
    cfg = Config(CATEGORIES, "", "", {"backend": "google-sheets",
                                      "google-sheets": {"credentials_env": "MONEY_LEDGER_TEST_MISSING_CREDENTIALS",
                                                        "spreadsheets": {"2026": "x"}}})
    with pytest.raises(ValueError, match="MONEY_LEDGER_TEST_MISSING_CREDENTIALS"):
        build_store(cfg)


def test_recent_skips_text_amounts_instead_of_raising():
    spreadsheet = Spreadsheet()
    spreadsheet.month.main = [HEADERS, [3, 'ok', 'Food label', 3], [4, 'typed', 'Food label', '1,50']]
    spreadsheet.worksheets = lambda: [spreadsheet.month]
    assert store_for(spreadsheet).recent(date(2026, 11, 30), 5) == [
        Entry(date(2026, 11, 3), 'ok', 'Food label', Decimal('3'))]


def two_year_store(s25, s26):
    sheets = {'s25': s25, 's26': s26}
    return GoogleSheetsStore(sheets.__getitem__, {'2025': 's25', '2026': 's26'}, CATEGORIES)


def test_same_record_in_two_years_ledgers_is_not_a_conflict():
    record = item('dup')
    s25, s26 = Spreadsheet(), Spreadsheet()
    s25.ledger.shared = [['dup', json.dumps(record)]]
    s26.ledger.shared = [['dup', json.dumps(record)]]
    assert two_year_store(s25, s26).imports() == {'dup': record}


def test_conflicting_record_in_two_years_ledgers_is_refused():
    s25, s26 = Spreadsheet(), Spreadsheet()
    s25.ledger.shared = [['dup', json.dumps(item('dup'))]]
    s26.ledger.shared = [['dup', json.dumps({**item('dup'), 'personal_eur': '9.00'})]]
    with pytest.raises(ValueError, match='non valido'):
        two_year_store(s25, s26).imports()


def test_add_imports_spanning_two_years_writes_one_batch_per_year():
    old = {**item('old'), 'date': '2025-12-05', 'shared': False}
    s25, s26 = Spreadsheet(), Spreadsheet()
    s25.month = Worksheet('Dicembre', 1)
    s25.ledger.shared = [['old', json.dumps(old)]]
    s26.month = Worksheet('Gennaio', 1)
    new25 = {**item('new25'), 'date': '2025-12-06', 'shared': False}
    new26 = {**item('new26'), 'date': '2026-01-09', 'shared': False}
    two_year_store(s25, s26).add_imports([new25, new26])
    assert len(s25.calls) == 1 and len(s26.calls) == 1
    for spreadsheet, record, offset in ((s25, new25, 1), (s26, new26, 0)):
        ledger_writes = [r['updateCells'] for r in spreadsheet.calls[0]['requests']
                         if 'updateCells' in r and r['updateCells']['start']['sheetId'] == 2]
        assert len(ledger_writes) == 1
        assert ledger_writes[0]['start']['rowIndex'] == offset
        written = json.loads(ledger_writes[0]['rows'][0]['values'][1]['userEnteredValue']['stringValue'])
        assert written['id'] == record['id']


def test_second_year_failing_validation_sends_nothing():
    s25, s26 = Spreadsheet(), Spreadsheet()
    s25.month = Worksheet('Dicembre', 1)
    s26.month = Worksheet('Gennaio', 1, shared=[['Quota', 'Pizza', 10]])
    new25 = {**item('new25'), 'date': '2025-12-06', 'shared': False}
    new26 = {**item('new26'), 'date': '2026-01-09'}
    with pytest.raises(ValueError):
        two_year_store(s25, s26).add_imports([new25, new26])
    assert s25.calls == [] and s26.calls == []
