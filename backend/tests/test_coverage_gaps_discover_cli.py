"""Coverage gaps (#275): discover TypeDB happy path, antimeridian bounds,
and the facebook_pipeline argparse entry point."""
import runpy
import sys
import types
from contextlib import contextmanager

from models import Business


def _biz(db, **kw):
    defaults = dict(name="Bondi Cuts", category="hairdresser", suburb="Bondi",
                    lat=-33.8915, lng=151.2743, is_active=True)
    defaults.update(kw)
    b = Business(**defaults)
    db.add(b)
    db.commit()
    db.refresh(b)
    return b


class _NewCell:
    def __init__(self, v):
        self._v = v

    def is_type(self):
        return False

    def get_value(self):
        return self._v


class _Row:
    def __init__(self, cell, hid, sname):
        self._d = {"hid": cell(hid), "sname": cell(sname)}

    def get(self, key):
        return self._d[key]


def _fake_typedb(rows):
    @contextmanager
    def _ctx(value):
        yield value

    answer = types.SimpleNamespace(as_concept_rows=lambda: rows)
    tx = types.SimpleNamespace(
        query=lambda _q: types.SimpleNamespace(resolve=lambda: answer))
    driver = types.SimpleNamespace(transaction=lambda *_a: _ctx(tx),
                                   close=lambda: None)
    mod = types.ModuleType("typedb.driver")
    mod.TypeDB = types.SimpleNamespace(driver=lambda *_a: driver)
    mod.Credentials = lambda *_a: None
    mod.DriverOptions = lambda *_a, **_k: None
    mod.DriverTlsConfig = types.SimpleNamespace(disabled=lambda: None)
    mod.TransactionType = types.SimpleNamespace(READ="read")
    return mod


def _enable(monkeypatch, rows):
    monkeypatch.setenv("TYPEDB_ENABLED", "true")
    monkeypatch.setitem(sys.modules, "typedb", types.ModuleType("typedb"))
    monkeypatch.setitem(sys.modules, "typedb.driver", _fake_typedb(rows))


def test_graph_happy_path(client, db, monkeypatch):
    _biz(db, name="Carded New", hybrid_card_id="card-new")
    _biz(db, name="Carded Legacy", hybrid_card_id="card-old")
    _biz(db, name="Carded Far", hybrid_card_id="card-far")
    rows = [_Row(_NewCell, "card-new", "Bondi"),
            _Row(_NewCell, "card-old", "Bondi"),
            _Row(_NewCell, "card-far", "Byron Bay")]
    _enable(monkeypatch, rows)
    body = client.get("/api/discover", params={"suburb": "Bondi"}).json()
    assert body["engine"] == "graph"
    names = {r["name"] for r in body["results"]}
    assert {"Carded New", "Carded Legacy"} <= names


def test_graph_no_coordinate_business_in_known_suburb(client, db, monkeypatch):
    _biz(db, name="No Coords Bondi", suburb="Bondi", lat=None, lng=None)
    _biz(db, name="No Coords Byron", suburb="Byron Bay", lat=None, lng=None)
    _enable(monkeypatch, [])
    body = client.get("/api/discover", params={"suburb": "Bondi"}).json()
    assert body["engine"] == "graph"
    assert {r["name"] for r in body["results"]} == {"No Coords Bondi"}
    assert body["results"][0]["distance_km"] is None


def test_antimeridian_east_and_west(client, db):
    _biz(db, name="Fiji East", suburb="Taveuni", lat=-16.8, lng=-179.9)
    _biz(db, name="Fiji West", suburb="Taveuni", lat=-16.8, lng=179.9)
    _biz(db, name="Far Away", suburb="Taveuni", lat=-16.8, lng=0.0)
    for lng in (179.95, -179.95):
        body = client.get("/api/discover",
                          params={"lat": -16.8, "lng": lng, "radius_km": 30}).json()
        assert {r["name"] for r in body["results"]} == {"Fiji East", "Fiji West"}


def test_facebook_pipeline_cli(monkeypatch):
    """Run only the `__main__` block of facebook_pipeline with a fake
    run_pipeline, so no database or network is touched."""
    import services.facebook_pipeline as fp
    src = open(fp.__file__).read()
    marker = 'if __name__ == "__main__":'
    # keep line numbers so coverage attributes the block to the real file
    main = "\n" * src[:src.index(marker)].count("\n") + src[src.index(marker):]
    calls = []
    for argv in (["fp"], ["fp", "--demo", "--limit", "5"],
                 ["fp", "--token", "T", "--group-id", "G", "--limit", "7"]):
        monkeypatch.setattr(sys, "argv", argv)
        ns = {"__name__": "__main__",
              "run_pipeline": lambda **kw: calls.append(kw)}
        exec(compile(main, fp.__file__, "exec"), ns)
    assert calls == [{"limit": 50}, {"limit": 5},
                     {"graph_api_token": "T", "group_id": "G", "limit": 7}]


def test_graph_category_and_radius_filters(client, db, monkeypatch):
    _biz(db, name="Bondi Cuts")
    _biz(db, name="Bondi Cafe", category="Café")
    _biz(db, name="Byron Cuts", lat=-28.6474, lng=153.6120)
    _enable(monkeypatch, [])
    body = client.get("/api/discover",
                      params={"suburb": "Bondi", "category": "hairdresser",
                              "radius_km": 2}).json()
    assert body["engine"] == "graph"
    assert {r["name"] for r in body["results"]} == {"Bondi Cuts"}
