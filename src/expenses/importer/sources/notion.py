"""Notion source: expenses written as plain text lines in a page, ticked once imported."""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import hashlib
import json
import re
from urllib.parse import urlencode

from ...http import json_client
from .base import SourceExpense


@dataclass(frozen=True)
class SourceLine:
    block_id: str
    line_index: int
    text: str


@dataclass(frozen=True)
class NotionExpense(SourceExpense):
    line_index: int
    text: str
    day: int

    def expense_date(self, today: date) -> date:
        value = date(today.year, today.month, self.day)
        if value > today:
            raise ValueError(f'Giorno futuro o arretrato ambiguo: {self.day}')
        return value


def parse_page(page_id: str, lines: list[SourceLine], *, today: date, currency: str | None = None) -> list[NotionExpense]:
    seen_header = False
    for line in lines:
        if line.text.strip().lower().startswith('valuta:'):
            if seen_header:
                raise ValueError('Una sola intestazione Valuta per pagina')
            seen_header = True
            header = line.text.split(':', 1)[1].strip().upper()
            if currency is not None and header != currency:
                raise ValueError('Valuta nel testo diversa dalla proprietà Valuta della pagina')
            currency = header
    if not currency or not re.fullmatch('[A-Z]{3}', currency):
        raise ValueError('Intestazione richiesta: Valuta: EUR (o altro codice ISO)')
    day = None
    result = []
    counts = Counter()
    for line in lines:
        text = line.text.strip()
        if not text or text.lower().startswith('valuta:'):
            continue
        if re.fullmatch(r'\d{1,2}', text):
            day = int(text)
            if not 1 <= day <= 31:
                raise ValueError(f'Giorno non valido: {day}')
            continue
        checked = text.endswith('✅')
        raw = text.removesuffix('✅').strip()
        match = re.fullmatch(r'(.+?)\s+(\d+(?:[.,]\d+)?)\s*(B)?', raw, re.IGNORECASE)
        if day is None or not match:
            raise ValueError(f'Riga spesa non valida: blocco {line.block_id}, riga {line.line_index + 1}')
        description, amount, shared = match.groups()
        amount = Decimal(amount.replace(',', '.'))
        if amount <= 0:
            raise ValueError('Importo deve essere positivo')
        # Content identity survives deletion of unrelated lines in a multiline block.
        key = (page_id, line.block_id, day, description.strip(), str(amount), bool(shared))
        occurrence = counts[key]
        counts[key] += 1
        source_id = hashlib.sha256(json.dumps([*key, occurrence]).encode()).hexdigest()
        result.append(NotionExpense(source_id, line.block_id, description.strip(), amount,
                                    currency, bool(shared), checked,
                                    line.line_index, line.text, day))
    return result


_TEXT_TYPES = {'paragraph', 'bulleted_list_item', 'numbered_list_item',
               'heading_1', 'heading_2', 'heading_3'}


def text_of(block):
    kind = block['type']
    if kind not in _TEXT_TYPES:
        if kind == 'divider':
            return ''
        raise ValueError(f'Tipo blocco Notion non supportato: {kind}')
    rich = block[kind].get('rich_text', [])
    if any(item.get('type', 'text') != 'text' for item in rich):
        raise ValueError('Usare testo semplice per le spese, senza mention o formule')
    return ''.join(item['text']['content'] for item in rich)


class Notion:
    def __init__(self, request):
        self.request = request
        self.snapshots = {}

    @classmethod
    def from_token(cls, token: str):
        return cls(json_client('https://api.notion.com/v1', {
            'Authorization': f'Bearer {token}', 'Notion-Version': '2025-09-03'}))

    def read_currency(self, page_id: str) -> str:
        page = self.request('GET', f'/pages/{page_id}')
        prop = page.get('properties', {}).get('Valuta', {})
        value = prop.get('select') if prop.get('type') == 'select' else None
        if not value or not isinstance(value.get('name'), str) or not value['name'].strip():
            raise ValueError('Impostare la proprietà Select Valuta sulla pagina Notion (es. EUR)')
        return value['name'].strip().upper()

    def read_page(self, page_id: str) -> list[SourceLine]:
        lines = []
        cursor = None
        while True:
            query = urlencode({'page_size': 100, **({'start_cursor': cursor} if cursor else {})})
            response = self.request('GET', f'/blocks/{page_id}/children?{query}')
            for block in response['results']:
                self.snapshots[block['id']] = text_of(block)
                lines.extend(SourceLine(block['id'], i, line)
                             for i, line in enumerate(text_of(block).split('\n')))
                if block.get('has_children'):
                    lines.extend(self.read_page(block['id']))
            if not response.get('has_more'):
                return lines
            cursor = response['next_cursor']

    def mark_imported(self, expenses: list[NotionExpense]) -> None:
        grouped = defaultdict(list)
        for expense in expenses:
            grouped[expense.ref].append(expense)
        for block_id, group in grouped.items():
            block = self.request('GET', f'/blocks/{block_id}')
            original = text_of(block)
            expected = self.snapshots.get(block_id)
            normalize = lambda text: [line.rstrip().removesuffix('✅').rstrip() for line in text.split('\n')]
            if expected is None or normalize(original) != normalize(expected):
                raise ValueError(f'Blocco Notion modificato: {block_id}; tick da riconciliare')
            lines = original.split('\n')
            offsets = []
            for expense in group:
                i = expense.line_index
                if i >= len(lines) or lines[i].strip().removesuffix('✅').strip() != expense.text.strip().removesuffix('✅').strip():
                    raise ValueError(f'Blocco Notion modificato: {block_id}; tick da riconciliare')
                if not lines[i].strip().endswith('✅'):
                    offsets.append(sum(len(line) + 1 for line in lines[:i]) + len(lines[i].rstrip()))
            if not offsets:
                continue
            # Insert suffixes into rich-text spans without flattening formatting or links.
            rich = []
            start = 0
            for item in block[block['type']]['rich_text']:
                span = deepcopy({key: value for key, value in item.items()
                                 if key in {'type', 'text', 'annotations'}})
                content = span['text']['content']
                end = start + len(content)
                for offset in sorted((x for x in offsets if start < x <= end), reverse=True):
                    relative = offset - start
                    content = content[:relative] + ' ✅' + content[relative:]
                span['text']['content'] = content
                if len(content) > 2000:
                    # Preserve each span's attributes while respecting Notion's content limit.
                    for i in range(0, len(content), 2000):
                        part = deepcopy(span)
                        part['text']['content'] = content[i:i + 2000]
                        rich.append(part)
                else:
                    rich.append(span)
                start = end
            if len(rich) > 100:
                raise ValueError('Blocco troppo grande per aggiornamento Notion')
            self.request('PATCH', f'/blocks/{block_id}', {block['type']: {'rich_text': rich}})


class NotionSource:
    def __init__(self, client: Notion, page_id: str):
        self.client = client
        self.key = page_id

    def fetch(self, today: date) -> list[NotionExpense]:
        currency = self.client.read_currency(self.key)
        return parse_page(self.key, self.client.read_page(self.key), today=today, currency=currency)

    def mark_imported(self, expenses: list[NotionExpense]) -> None:
        self.client.mark_imported(expenses)
