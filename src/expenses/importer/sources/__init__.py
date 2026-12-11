"""Sources the importer reads expenses from, chosen by the `[sources]` section of the config."""
import os
from collections.abc import Callable

from ...config import Config
from .base import Source
from .notion import Notion, NotionSource


def _notion() -> list[Source]:
    client = Notion.from_token(os.environ["NOTION_TOKEN"])
    # dict.fromkeys: a page listed twice is read once.
    pages = list(dict.fromkeys(p.strip() for p in os.environ["NOTION_PAGE_IDS"].split(",") if p.strip()))
    if not pages:
        raise ValueError("NOTION_PAGE_IDS vuoto")
    return [NotionSource(client, page) for page in pages]


# A new source: implement Source in its own module and add it here.
SOURCES: dict[str, Callable[[], list[Source]]] = {"notion": _notion}


def build_sources(cfg: Config) -> list[Source]:
    if not cfg.sources:
        raise ValueError("Nessuna fonte attiva in [sources]")
    result: dict[str, Source] = {}
    for name in cfg.sources:
        if name not in SOURCES:
            raise ValueError(f"Fonte sconosciuta: {name}")
        for source in SOURCES[name]():
            # The journal is indexed by key: two sources sharing one would re-import each other's expenses.
            if source.key in result:
                raise ValueError(f"Chiave di fonte ripetuta: {source.key}")
            result[source.key] = source
    return list(result.values())
