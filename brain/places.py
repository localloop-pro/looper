"""Places inside places, read from brain/data/suburbs.csv.

    suburb < council < city < state < country

A place can sit in more than one block: Paddington is in two councils, and every
suburb is in both its council and its city. Used to seed TypeDB, to understand a
place name, and by the SQLite fallback.
"""
from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

from brain.categories import category_key as fold

SUBURBS_CSV = Path(__file__).parent / "data" / "suburbs.csv"
LEVELS = ("suburb", "council", "city", "state", "country")  # smallest first
_ALIASES = {"new south wales": "nsw"}

Block = tuple[str, str]  # (level, name)


@lru_cache(maxsize=1)
def parents() -> dict[Block, frozenset[Block]]:
    """Every block → the blocks it sits directly inside."""
    found: dict[Block, set[Block]] = {}
    with SUBURBS_CSV.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            suburb = ("suburb", row["name"].strip())
            councils = [("council", c.strip()) for c in row["parent_council"].split(";")]
            city = ("city", row["parent_city"].strip())
            state = ("state", row["parent_state"].strip())
            country = ("country", row["parent_country"].strip())
            found.setdefault(suburb, set()).update([*councils, city])
            for block in [*councils, city]:
                found.setdefault(block, set()).add(state)
            found.setdefault(state, set()).add(country)
            found.setdefault(country, set())
    return {block: frozenset(above) for block, above in found.items()}


def find(text: str | None) -> Block | None:
    """The block with this name; the smallest wins ("Waverley" is the suburb)."""
    key = fold(text)
    key = _ALIASES.get(key, key)
    return next((block for level in LEVELS for block in sorted(parents())
                 if block[0] == level and fold(block[1]) == key), None)


def by_level(blocks) -> list[list[Block]]:
    """Group blocks into steps outward, smallest level first."""
    steps = [sorted(b for b in blocks if b[0] == level) for level in LEVELS]
    return [step for step in steps if step]


def above(block: Block) -> set[Block]:
    """Every block that contains this one, at any depth."""
    seen: set[Block] = set()
    todo = [block]
    while todo:
        for up in parents().get(todo.pop(), ()):
            if up not in seen:
                seen.add(up)
                todo.append(up)
    return seen
