"""Google Sheets backend: one spreadsheet per year, one tab per month, a hidden import ledger.

Request layout is ported unchanged from the Colf sheet code: one atomic batch_update per
spreadsheet, shared-expense block at G23:I, money formatting inherited from the sheet.
"""
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
import json

from ..domain import Entry, Expense, Month

LEDGER = '_colf_imports'
ITALIAN_MONTHS: tuple[str, ...] = (
    "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
    "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
)
SHEET_HEADERS: list[str] = ["Data", "Descrizione", "Tipologia", "Importo"]
SHARED_TOP = 22  # first row of the shared block (0-based): G23


def _group(items: list[dict], key: Callable[[date], int]) -> dict[int, list[dict]]:
    grouped = defaultdict(list)
    for item in items:
        grouped[key(date.fromisoformat(item['date']))].append(item)
    return grouped


def _record(expense: Expense) -> dict:
    return {'date': expense.day.isoformat(), 'description': expense.description, 'category': expense.category,
            'personal_eur': expense.personal_eur, 'shared_eur': expense.shared_eur, 'shared': expense.shared}


def _tab(worksheets, month: int):
    title = ITALIAN_MONTHS[month - 1]
    worksheet = next((ws for ws in worksheets if ws.title == title), None)
    if worksheet is None:
        raise ValueError(f'Tab mensile mancante: {title}')
    return worksheet


def _day(value, year: int, month: int) -> date:
    """Day from column A when it is a day number, else the 1st of the month."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer():
        try:
            return date(year, month, int(value))
        except ValueError:
            pass
    return date(year, month, 1)


def shared_rows(existing: list[list], items: list[dict]) -> list[list]:
    result = []
    current = None
    for row in existing:
        first, second, third = (list(row) + ['', '', ''])[:3]
        if third not in ('', None):
            raise ValueError('Blocco debitori legacy G:I: migrazione richiesta')
        if first in ('', None) and second in ('', None):
            result.append(['', ''])
        elif second in ('', None) and str(first).isdigit() and 1 <= int(first) <= 31:
            current = int(first)
            result.append([current, ''])
        elif current is not None and first not in ('', None):
            value = Decimal(str(second).replace(',', '.'))
            if not value.is_finite() or value < 0:
                raise ValueError('Importo condiviso non valido')
            result.append([str(first), float(value)])
        else:
            raise ValueError('Layout condivisi sconosciuto: atteso giorno e descrizione/importo')
    while result and result[-1] == ['', '']:
        result.pop()
    for item in items:
        if not item['shared']:
            continue
        day = date.fromisoformat(item['date']).day
        if not result or current != day:
            if result:
                result.append(['', ''])
            result.append([day, ''])
            current = day
        result.append([item['description'], float(item['shared_eur'])])
    return result


def _cell(value, *, money=False, money_format=None):
    if value == '' or value is None:
        return {}
    numeric = isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
    result = {'userEnteredValue': {'numberValue': float(value)} if numeric else {'stringValue': str(value)}}
    if money:
        result['userEnteredFormat'] = {'numberFormat': money_format or {'type': 'CURRENCY', 'pattern': '#,##0.00" €"'}}
    return result


def _write(sheet_id, row, col, values, money_columns=(), *, money_format=None):
    return {'updateCells': {'start': {'sheetId': sheet_id, 'rowIndex': row, 'columnIndex': col},
        'rows': [{'values': [_cell(value, money=i in money_columns, money_format=money_format) for i, value in enumerate(values_row)]}
                 for values_row in values], 'fields': 'userEnteredValue,userEnteredFormat.numberFormat'}}


def _right_align(sheet_id, row, end_row, column):
    return {'repeatCell': {'range': {'sheetId': sheet_id, 'startRowIndex': row,
        'endRowIndex': end_row, 'startColumnIndex': column, 'endColumnIndex': column + 1},
        'cell': {'userEnteredFormat': {'horizontalAlignment': 'RIGHT'}},
        'fields': 'userEnteredFormat.horizontalAlignment'}}


def _money_format(spreadsheet, worksheet, source_row):
    if worksheet.row_count < source_row or worksheet.col_count < 4:
        return None
    metadata = spreadsheet.fetch_sheet_metadata(params={
        'includeGridData': 'true', 'ranges': f"'{worksheet.title}'!D{source_row}",
        'fields': 'sheets(data(rowData(values(userEnteredFormat(numberFormat)))))'})
    for sheet in metadata.get('sheets', []):
        for data in sheet.get('data', []):
            for row in data.get('rowData', []):
                for cell in row.get('values', []):
                    fmt = cell.get('userEnteredFormat', {}).get('numberFormat', {})
                    if '€' in fmt.get('pattern', ''):
                        return fmt
    return None


def _is_row(row: list, item: dict) -> bool:
    day, description, category, amount = (list(row) + ['', '', '', ''])[:4]
    return (day == date.fromisoformat(item['date']).day and str(description) == item['description']
            and str(category) == item['category'] and str(amount) != ''
            and Decimal(str(amount)) == Decimal(item['personal_eur']))


def _remove_shared(rows: list[list], item: dict) -> None:
    """Drops the item's last occurrence under its day, and the day header if nothing is left under it."""
    day, current, found = date.fromisoformat(item['date']).day, None, None
    for i, (first, second) in enumerate(rows):
        if second == '':
            current = first if first != '' else current
        elif current == day and first == item['description'] and Decimal(str(second)) == Decimal(item['shared_eur']):
            found = i
    if found is None:
        raise ValueError(f'Quota condivisa non trovata sul foglio: {item["description"]}')
    del rows[found]
    header = found - 1
    if rows[header][0] != '' and rows[header][1] == '' and (found == len(rows) or rows[found][1] == ''):
        del rows[header]
        if header and rows[header - 1] == ['', '']:
            del rows[header - 1]


def _strip_blank_tail(values: list[list]) -> list[list]:
    while values and not any(value not in ('', None) for value in values[-1]):
        values.pop()
    return values


def _month_requests(spreadsheet, worksheets, items: list[dict]) -> list[dict]:
    requests = []
    for month, group in _group(items, lambda d: d.month).items():
        worksheet = _tab(worksheets, month)
        existing_main = _strip_blank_tail(list(worksheet.get('A:D', value_render_option='UNFORMATTED_VALUE')))
        if existing_main and [str(value).strip() for value in existing_main[0][:4]] != SHEET_HEADERS:
            raise ValueError('Intestazioni tabella principale inattese')
        main_row = len(existing_main) if existing_main else 0
        main = ([] if existing_main else [SHEET_HEADERS]) + [[date.fromisoformat(i['date']).day,
            i['description'], i['category'], Decimal(i['personal_eur'])] for i in group]
        existing_shared = _strip_blank_tail(list(worksheet.get(f'G{SHARED_TOP + 1}:I', value_render_option='UNFORMATTED_VALUE')))
        shared = any(i['shared'] for i in group)
        # Validate the new layout even when this batch has no shared expenses.
        updated_shared = shared_rows(existing_shared, group)
        money_format = _money_format(spreadsheet, worksheet, max(2, main_row))
        needed = max(main_row + len(main), SHARED_TOP + len(updated_shared))
        if needed > worksheet.row_count:
            requests.append({'appendDimension': {'sheetId': worksheet.id, 'dimension': 'ROWS',
                'length': needed - worksheet.row_count}})
        if worksheet.col_count < 9:
            requests.append({'appendDimension': {'sheetId': worksheet.id, 'dimension': 'COLUMNS',
                'length': 9 - worksheet.col_count}})
        requests.append(_write(worksheet.id, main_row, 0, main, (3,), money_format=money_format))
        requests.append(_right_align(worksheet.id, main_row, main_row + len(main), 3))
        if shared:
            start = SHARED_TOP + len(existing_shared)
            requests.append(_write(worksheet.id, start, 6, updated_shared[len(existing_shared):], (1,),
                                   money_format=money_format))
            requests.append(_right_align(worksheet.id, start, SHARED_TOP + len(updated_shared), 7))
    return requests


def _remove_requests(spreadsheet, items: list[dict]) -> list[dict]:
    """Inverse of _month_requests: rows are found by content, bottom up."""
    worksheets = spreadsheet.worksheets()
    requests = []
    for month, group in _group(items, lambda d: d.month).items():
        worksheet = _tab(worksheets, month)
        main = list(worksheet.get('A:D', value_render_option='UNFORMATTED_VALUE'))
        gone = set()
        for item in group:
            found = next((i for i in range(len(main) - 1, -1, -1)
                          if i not in gone and _is_row(main[i], item)), None)
            if found is None:
                raise ValueError(f'Riga non trovata sul foglio: {item["description"]}')
            gone.add(found)
        requests += [{'deleteRange': {'range': {'sheetId': worksheet.id, 'startRowIndex': i,
            'endRowIndex': i + 1, 'startColumnIndex': 0, 'endColumnIndex': 4}, 'shiftDimension': 'ROWS'}}
            for i in sorted(gone, reverse=True)]
        shared = [i for i in group if i['shared']]
        if not shared:
            continue
        existing = list(worksheet.get(f'G{SHARED_TOP + 1}:I', value_render_option='UNFORMATTED_VALUE'))
        rows = shared_rows(existing, [])
        for item in shared:
            _remove_shared(rows, item)
        padded = rows + [['', '']] * max(0, len(existing) - len(rows))
        requests.append(_write(worksheet.id, SHARED_TOP, 6, padded, (1,),
                               money_format=_money_format(spreadsheet, worksheet, 2)))
        if rows:
            requests.append(_right_align(worksheet.id, SHARED_TOP, SHARED_TOP + len(rows), 7))
    return requests


def _load_imports(spreadsheet) -> dict[str, dict]:
    ledger = next((ws for ws in spreadsheet.worksheets() if ws.title == LEDGER), None)
    if ledger is None:
        return {}
    result = {}
    for row in ledger.get('A:B'):
        if not row or not row[0]:
            continue
        if len(row) < 2:
            raise ValueError('Registro importazioni incompleto')
        record = json.loads(row[1])
        if record['id'] != row[0] or row[0] in result:
            raise ValueError('Registro importazioni non valido')
        result[row[0]] = record
    return result


def _import_requests(spreadsheet, items: list[dict], known: int) -> list[dict]:
    """Main rows, shared rows and ledger rows for one spreadsheet, in one batch. Never retry blindly."""
    worksheets = spreadsheet.worksheets()
    ledger = next((ws for ws in worksheets if ws.title == LEDGER), None)
    ledger_id = ledger.id if ledger else max(ws.id for ws in worksheets) + 1
    requests = []
    if ledger is None:
        requests.append({'addSheet': {'properties': {'sheetId': ledger_id, 'title': LEDGER,
            'hidden': True, 'gridProperties': {'rowCount': max(1000, len(items)), 'columnCount': 2}}}})
    elif ledger.row_count < known + len(items):
        requests.append({'appendDimension': {'sheetId': ledger.id, 'dimension': 'ROWS',
            'length': known + len(items) - ledger.row_count}})
    requests.extend(_month_requests(spreadsheet, worksheets, items))
    requests.append(_write(ledger_id, known, 0,
        [[item['id'], json.dumps(item, ensure_ascii=False, sort_keys=True)] for item in items]))
    return requests


def _merged(ledgers: dict[int, dict[str, dict]]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for ledger in ledgers.values():
        for identifier, record in ledger.items():
            # The same record may sit in two years' ledgers (a new year's sheet copied from an old one).
            if identifier in result and result[identifier] != record:
                raise ValueError('Registro importazioni non valido')
            result[identifier] = record
    return result


def _send(plans) -> None:
    for spreadsheet, requests in plans:
        if requests:
            spreadsheet.batch_update({'requests': requests})


class GoogleSheetsStore:
    def __init__(self, open_spreadsheet: Callable[[str], object], spreadsheets: dict[str, str],
                 categories: dict[str, str]):
        self._open = open_spreadsheet
        self._ids = spreadsheets  # {"2026": "<spreadsheet id>"}
        self._labels = {name: label for key, label in categories.items() for name in (key, label)}
        self._opened: dict[int, object] = {}

    def _sheet(self, year: int):
        identifier = self._ids.get(str(year))
        if identifier is None:
            raise ValueError(f'Anno {year} non configurato: manca il foglio in storage.google-sheets.spreadsheets')
        if year not in self._opened:
            self._opened[year] = self._open(identifier)
        return self._opened[year]

    def _years(self) -> list[int]:
        return sorted(int(year) for year in self._ids)

    def _ledgers(self) -> dict[int, dict[str, dict]]:
        return {year: _load_imports(self._sheet(year)) for year in self._years()}

    def month(self, year: int, month: int) -> Month:
        worksheet = next((ws for ws in self._sheet(year).worksheets() if ws.title == ITALIAN_MONTHS[month - 1]), None)
        if worksheet is None:
            return Month([], [])
        rows = [Entry(date(year, month, int(r[0])), str(r[1]), str(r[2]), Decimal(str(r[3])))
                for r in (list(r) + ['', '', '', ''] for r in worksheet.get('A:D', value_render_option='UNFORMATTED_VALUE'))
                if isinstance(r[0], (int, float)) and not isinstance(r[0], bool) and r[3] not in ('', None)]
        shared, day = [], None
        for r in worksheet.get(f'G{SHARED_TOP + 1}:I', value_render_option='UNFORMATTED_VALUE'):
            first, second = (list(r) + ['', ''])[:2]
            if first in ('', None):
                continue
            if second in ('', None):
                day = int(first)
            elif day is not None:
                shared.append(Entry(date(year, month, day), str(first), '', Decimal(str(second))))
        return Month(rows, shared)

    def recent(self, until: date, limit: int) -> list[Entry]:
        """Last rows up to the month of `until`, oldest first; the previous year only if configured and needed."""
        years = [until.year] + ([until.year - 1] if str(until.year - 1) in self._ids else [])
        newest_first: list[Entry] = []
        for year in years:
            if len(newest_first) >= limit:
                break
            tabs = {ws.title: ws for ws in self._sheet(year).worksheets()}
            last_month = until.month if year == until.year else 12
            for month in range(last_month, 0, -1):
                if len(newest_first) >= limit:
                    break
                worksheet = tabs.get(ITALIAN_MONTHS[month - 1])
                if worksheet is None:
                    continue
                rows = []
                for r in worksheet.get('A:D', value_render_option='UNFORMATTED_VALUE'):
                    day, description, category, amount = (list(r) + ['', '', '', ''])[:4]
                    label = self._labels.get(str(category))
                    if label is None or str(description).strip() == '' or amount in ('', None):
                        continue
                    try:
                        eur = Decimal(str(amount))
                    except InvalidOperation:
                        continue  # hand-typed text such as "1,50", not an amount
                    rows.append(Entry(_day(day, year, month), str(description).strip(), label, eur))
                newest_first.extend(reversed(rows))
        return list(reversed(newest_first[:limit]))

    def imports(self) -> dict[str, dict]:
        return _merged(self._ledgers())

    def add(self, expenses: list[Expense]) -> None:
        plans = []
        for year, group in _group([_record(e) for e in expenses], lambda d: d.year).items():
            spreadsheet = self._sheet(year)
            plans.append((spreadsheet, _month_requests(spreadsheet, spreadsheet.worksheets(), group)))
        _send(plans)

    def remove(self, expenses: list[Expense]) -> None:
        plans = []
        for year, group in _group([_record(e) for e in expenses], lambda d: d.year).items():
            spreadsheet = self._sheet(year)
            plans.append((spreadsheet, _remove_requests(spreadsheet, group)))
        _send(plans)

    def add_imports(self, records: list[dict]) -> None:
        if not records:
            return
        ledgers = self._ledgers()
        known = _merged(ledgers)
        if any(r['id'] in known for r in records):
            raise ValueError('Importazione già registrata; rileggere registro prima di riprovare')
        plans = []
        for year, group in _group(records, lambda d: d.year).items():
            spreadsheet = self._sheet(year)
            plans.append((spreadsheet, _import_requests(spreadsheet, group, len(ledgers[year]))))
        _send(plans)
