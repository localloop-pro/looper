"""Load the category pairs in brain/data/goes_with.csv into TypeDB.

TypeDB ends up matching the file exactly: edit the file, run this again.

Usage:
    python brain/seed_goes_with.py [--host localhost:1729] [--db localloop]

Requires: migrate.py must have been run first.
"""
import argparse
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

from brain.categories import goes_with  # noqa: E402
from brain.client import (address_from_env, database_from_env,  # noqa: E402
                          open_driver, tql)


def seed(host: str, db_name: str) -> int:
    from typedb.driver import TransactionType  # type: ignore[import]

    pairs = [(a, b) for a, others in sorted(goes_with().items()) for b in sorted(others)]
    with open_driver(host) as driver:
        with driver.transaction(db_name, TransactionType.WRITE) as tx:
            tx.query("match $r isa goes_with; delete $r;").resolve()
            for name in sorted(goes_with()):
                tx.query(f"put $c isa business_category, has category_name {tql(name)};").resolve()
            for a, b in pairs:
                tx.query(
                    f"match $a isa business_category, has category_name {tql(a)}; "
                    f"$b isa business_category, has category_name {tql(b)}; "
                    f"insert goes_with (from-category: $a, to-category: $b);").resolve()
            tx.commit()
    print(f"Goes-with seed complete: {len(pairs)} directed pairs.")
    return len(pairs)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="LOOPER TypeDB goes-with seeder")
    p.add_argument("--host", default=address_from_env())
    p.add_argument("--db", default=database_from_env())
    args = p.parse_args()
    seed(args.host, args.db)
