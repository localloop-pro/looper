"""Find an answer in the blocks of the map: suburb < council < city < state <
country. Shared by GET /api/within and by GET /api/search when Ask Looper sends
the person's own words.

Look inside the block that was asked about, however deeply nested the answer is.
If nothing is there, look in the next block out until something is.

TypeDB walks the blocks with a recursive function sent with the query (`with
fun`), so nothing has to be stored for "Bondi is in Australia". SQLite applies
the same rule as the fallback.
"""
import logging
import os
import re
from typing import NamedTuple

from models import Business, fold_accents
from services import query_terms
from services.graph import brain_sync, graph, graph_id, places

logger = logging.getLogger("looper.blocks")

# Both functions recurse on their own argument first. That is TypeDB's
# recommended form: one answer table instead of one per place visited.
_BLOCKS_ABOVE = """
with fun blocks_above($place: geo_region) -> { geo_region }:
  match
    { located_in (contained: $place, container: $up); } or
    { let $middle in blocks_above($place);
      located_in (contained: $middle, container: $up); };
  return { $up };
"""
_BLOCKS_INSIDE = """
with fun blocks_inside($place: geo_region) -> { geo_region }:
  match
    $down isa geo_region;  # located_in holds businesses too
    { located_in (contained: $down, container: $place); } or
    { let $middle in blocks_inside($place);
      located_in (contained: $down, container: $middle); };
  return { $down };
"""


def _match(block: places.Block) -> str:
    level, name = block
    return f"match $place isa {level}, has name {graph.tql(name)}; "


class Answer(NamedTuple):
    engine: str                       # "graph" or "fallback"
    steps: list[list[places.Block]]   # the blocks, from the one asked outward
    found_in: list[places.Block]      # the step that answered; empty if none did
    businesses: list[Business]


class _Graph:
    name = "graph"

    def above(self, block: places.Block) -> set[places.Block]:
        rows = graph.read(
            _BLOCKS_ABOVE + _match(block)
            + "let $up in blocks_above($place); $up isa! $level, has name $name;",
            "level", "name")
        if not rows and block[0] != "country":
            raise LookupError("place is not in the graph yet")
        return {row for row in rows if row[0] in places.LEVELS}

    def inside(self, block: places.Block, located) -> list[Business]:
        ids = {row[0] for row in graph.read(
            _BLOCKS_INSIDE + _match(block)
            + "{ located_in (contained: $b, container: $place); } or "
              "{ let $down in blocks_inside($place); "
              "located_in (contained: $b, container: $down); }; "
              "$b isa business_entity, has hybrid_card_id $id, has is_active true;",
            "id")}
        return [biz for biz, _ in located if graph_id(biz) in ids]


class _Sqlite:
    name = "fallback"

    def above(self, block: places.Block) -> set[places.Block]:
        return places.above(block)

    def inside(self, block: places.Block, located) -> list[Business]:
        return [biz for biz, suburb in located
                if block == suburb or block in places.above(suburb)]


def find_answer(block: places.Block, candidates: list[Business]) -> Answer:
    """The candidates inside `block`, or inside the nearest block out that has any."""
    located = []
    for biz in candidates:
        suburb = brain_sync.certain_suburb(biz.suburb, biz.lat, biz.lng)
        if suburb and biz.is_active is not False:
            located.append((biz, ("suburb", suburb)))

    if os.getenv("TYPEDB_ENABLED", "false").lower() == "true":
        try:
            return _search(_Graph(), block, located)
        except Exception as exc:
            # Imported here: routes.discover imports routes.search, which imports this.
            from routes.discover import _graph_failure_summary
            logger.warning("blocks graph engine failed, using fallback: %s",
                           _graph_failure_summary(exc))
    return _search(_Sqlite(), block, located)


def _search(engine, block: places.Block, located) -> Answer:
    steps = [[block], *places.by_level(engine.above(block))]
    for step in steps if located else []:
        found = {biz.id: biz for part in step for biz in engine.inside(part, located)}
        if found:
            return Answer(engine.name, steps, step, list(found.values()))
    return Answer(engine.name, steps, [], [])


def describe(step) -> list[dict]:
    return [{"level": level, "name": name} for level, name in step]


def names(step) -> str:
    return " and ".join(name for _, name in step)


# ── Reading a question ("any bakeries near Bondi?") ─────────────────────────

# Words that are about asking, not about the thing asked for.
_FILLER = frozenset("""
a about an and any anything are around at be best by can close closest connect could do
does find for from get give go good great have help hey how i in is it know
like list local look looking looper me my near nearby nearest need now of okay
on open or our out place places please recommend right see show some something
somewhere suggest take tell that the there these this to today tonight top up
us want was we what whats where wheres which who with would you
""".split())
# "What listings are active in Bondi?" asks for everything there.
_ANYTHING = frozenset("""
active activity all area block every everything going happening listed listing
listings new posts whats
""".split())
_DISTANCE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:k|km|kms|kilomet\w+|m|met\w+)\b")


class Question(NamedTuple):
    block: places.Block
    subject: str                          # "bakeries"
    groups: list[list[query_terms.Term]]  # what counts as a match for it


def read_question(text: str) -> Question | None:
    """The place and the thing in a question, or None unless it clearly has both.

    None also when a distance is given ("within 2 km of Bondi"): then the
    distance decides, not the blocks.
    """
    folded = (fold_accents(text) or "").replace("'", "").replace("\u2019", "")
    if _DISTANCE.search(folded):
        return None
    words = re.findall(r"[a-z0-9]+", folded)
    found, rest = places.split(words)
    if not found:
        return None
    block = places.by_level(found)[0][0]
    if any(other != block and other not in places.above(block) for other in found):
        return None  # "Bondi or Coogee": two places, neither inside the other
    subject = [word for word in rest if word not in _FILLER and len(word) > 1]
    if not subject:
        return None
    groups = query_terms.expand([query_terms.singular(word) for word in subject])
    for group in groups:
        for term in group:
            term.anywhere = False  # whole-word starts only: "hair" is not "chair"
    return Question(block, " ".join(subject), groups)


class Area(NamedTuple):
    name: str         # "Bondi Beach"
    everything: bool  # "what's on in Bondi Beach?": no particular thing asked for


def read_area(text: str) -> Area | None:
    """The one suburb a question is about, whether or not it names a thing."""
    folded = (fold_accents(text) or "").replace("'", "").replace("\u2019", "")
    if _DISTANCE.search(folded):
        return None
    found, rest = places.split(re.findall(r"[a-z0-9]+", folded))
    suburbs = [name for level, name in found if level == "suburb"]
    if len(suburbs) != 1 or any(block not in places.above(("suburb", suburbs[0]))
                                for block in found if block[0] != "suburb"):
        return None
    subject = [w for w in rest if w not in _FILLER and w not in _ANYTHING and len(w) > 1]
    return Area(suburbs[0], not subject)


def matches(question: Question, biz: Business) -> bool:
    """Category or name only: a word in passing in a description is not an answer."""
    return any(query_terms.group_matches(group, fold_accents(value))
               for group in question.groups for value in (biz.category, biz.name))
