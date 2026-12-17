"""Places inside places, read from brain/data/suburbs.csv.

    suburb < council < city < state < country

A place can sit in more than one block: Paddington is in two councils. Used to seed TypeDB, to understand a
place name, and by the SQLite fallback.
"""
from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

from brain.categories import category_key as fold

SUBURBS_CSV = Path(__file__).parent / "data" / "suburbs.csv"
LEVELS = ("suburb", "council", "city", "state", "country")  # smallest first
# What people say → the name in the file (both accent-folded).
_ALIASES = {
    "new south wales": "nsw",
    "randwick council": "randwick city council",
    "woollahra municipal council": "woollahra council",
    "byron council": "byron shire council",
    "byron shire": "byron shire council",
    "sydney council": "city of sydney",
    "sydney city council": "city of sydney",
    "city of sydney council": "city of sydney",
}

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
    # Greater Sydney holds many councils; Byron Bay sits inside its one shire.
    for city in [b for b in found if b[0] == "city"]:
        councils = {up for block, ups in found.items() if city in ups and block[0] == "suburb"
                    for up in ups if up[0] == "council"}
        if len(councils) > 1:
            for council in councils:
                found[council].add(city)
        else:
            found[city] |= councils
    return {block: frozenset(above) for block, above in found.items()}


def find(text: str | None) -> Block | None:
    """The block with this name; the smallest wins ("Waverley" is the suburb)."""
    key = fold(text)
    key = _ALIASES.get(key, key)
    return next((block for level in LEVELS for block in sorted(parents())
                 if block[0] == level and fold(block[1]) == key), None)


@lru_cache(maxsize=1)
def _spoken() -> list[tuple[list[str], Block]]:
    """Every way to say a place, as words, longest first."""
    names = {fold(name) for _, name in parents()} | set(_ALIASES)
    return sorted(((name.split(), find(name)) for name in names),
                  key=lambda item: (-len(item[0]), item[0]))


def split(words: list[str]) -> tuple[set[Block], list[str]]:
    """Folded words → (the places named, the other words). Longest name first,
    so "bondi junction" is never read as "bondi"."""
    found: set[Block] = set()
    rest: list[str] = []
    i = 0
    while i < len(words):
        for name, block in _spoken():
            if words[i:i + len(name)] == name:
                found.add(block)
                i += len(name)
                break
        else:
            rest.append(words[i])
            i += 1
    return found, rest


@lru_cache(maxsize=1)
def _centres() -> dict[str, tuple[float, float]]:
    with SUBURBS_CSV.open(encoding="utf-8") as fh:
        return {row["name"].strip(): (float(row["lat"]), float(row["lng"]))
                for row in csv.DictReader(fh)}


def centre(block: Block) -> tuple[float, float] | None:
    """A suburb's centre. Larger blocks have none: "1 km from NSW" means nothing."""
    return _centres().get(block[1]) if block[0] == "suburb" else None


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
