import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "expenses.toml"
REQUIRED_SECTIONS = ("categories", "storage")


@dataclass(frozen=True)
class Config:
    categories: dict[str, str]
    shared_with: str
    hints: str
    storage: dict
    sources: list[str] = field(default_factory=lambda: ["notion"])
    classifier: dict = field(default_factory=dict)  # profilo [classifier] attivo, senza hints


def load(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("EXPENSES_CONFIG_PATH") or DEFAULT_PATH)
    with open(path, "rb") as f:
        data = tomllib.load(f)
    for section in REQUIRED_SECTIONS:
        if section not in data:
            raise ValueError(f"Sezione mancante nel file di configurazione: {section}")
    sources = data.get("sources", {}).get("enabled", ["notion"])
    if not isinstance(sources, list):
        raise ValueError("[sources] enabled deve essere una lista")
    classifier = dict(data.get("classifier", {}))
    profiles = {k: classifier.pop(k) for k, v in list(classifier.items()) if isinstance(v, dict)}
    if use := classifier.pop("use", None):
        if use not in profiles:
            raise ValueError(f"profilo del classificatore sconosciuto {use!r}; disponibili: {', '.join(profiles)}")
        classifier |= profiles[use]
    hints = classifier.pop("hints", "")
    return Config(
        categories=data["categories"],
        shared_with=data.get("sharing", {}).get("person", ""),
        hints=hints,
        storage=data["storage"],
        sources=sources,
        classifier=classifier,
    )
