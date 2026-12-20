"""brain.sync.sync_pin — the parts that run without a TypeDB server."""
import importlib
import pathlib
import sys

BRAIN = pathlib.Path(__file__).resolve().parents[2] / "brain"


def _sync(monkeypatch, enabled: str):
    monkeypatch.setenv("TYPEDB_ENABLED", enabled)
    sys.path.insert(0, str(BRAIN))
    sys.modules.pop("sync", None)
    return importlib.import_module("sync")


def test_disabled_brain_is_a_quiet_success(monkeypatch):
    sync = _sync(monkeypatch, "false")
    assert sync.sync_pin(pin_id="p-1", category="News", title="Markets", lat=-33.89, lng=151.27,
                         is_active=True, po_box="BB-12", locality="Bondi Beach") is True


def test_block_slug_is_unique_per_suburb():
    sys.path.insert(0, str(BRAIN))
    sync = importlib.import_module("sync")
    assert sync.block_slug(" BB-12 ", "Bondi Beach") == "bondi-beach--bb-12"
    assert sync.block_slug("BB-12", "Bondi") != sync.block_slug("BB-12", "Bondi Beach")
    # labels that differ in a character are different blocks
    assert sync.block_slug("BB 12", "Bondi Beach") != sync.block_slug("BB-12", "Bondi Beach")
    assert sync.block_slug("bb  12", "Bondi Beach") == sync.block_slug("BB 12", "Bondi Beach")


def test_schema_files_declare_the_block_and_pin():
    tql = (BRAIN / "schema" / "004_community_pin.tql").read_text()
    assert "entity po_box_block sub geo_region;" in tql
    assert "entity community_pin," in tql
    assert "relation posted_by," in tql
