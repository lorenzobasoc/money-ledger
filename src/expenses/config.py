import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "expenses.toml"
REQUIRED_SECTIONS = ("categories", "storage")


@dataclass(frozen=True)
class Config:
    categories: dict[str, str]
    shared_with: str
    hints: str
    storage: dict


def load(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("EXPENSES_CONFIG_PATH") or DEFAULT_PATH)
    with open(path, "rb") as f:
        data = tomllib.load(f)
    for section in REQUIRED_SECTIONS:
        if section not in data:
            raise ValueError(f"Sezione mancante nel file di configurazione: {section}")
    return Config(
        categories=data["categories"],
        shared_with=data.get("sharing", {}).get("person", ""),
        hints=data.get("classifier", {}).get("hints", ""),
        storage=data["storage"],
    )
