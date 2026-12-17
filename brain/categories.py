"""Which kinds of place go together, read from brain/data/goes_with.csv.

Used to seed TypeDB and by the SQLite fallback, so both give the same answer.
"""
from __future__ import annotations

import csv
import unicodedata
from functools import lru_cache
from pathlib import Path

GOES_WITH_CSV = Path(__file__).parent / "data" / "goes_with.csv"


def category_key(category: str | None) -> str:
    """"Café " → "cafe": one spelling per category."""
    decomposed = unicodedata.normalize("NFKD", category or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip().lower()


@lru_cache(maxsize=1)
def goes_with() -> dict[str, frozenset[str]]:
    """Category → the categories that go with it (works in both directions)."""
    pairs: dict[str, set[str]] = {}
    with GOES_WITH_CSV.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            a, b = category_key(row["category_a"]), category_key(row["category_b"])
            if a and b and a != b:
                pairs.setdefault(a, set()).add(b)
                pairs.setdefault(b, set()).add(a)
    return {key: frozenset(values) for key, values in pairs.items()}
