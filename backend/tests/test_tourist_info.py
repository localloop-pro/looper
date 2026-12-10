"""GET /api/tourist-info: nearby attraction filtering and ordering."""
from datetime import datetime, timezone

from models import MapPin, User

LAT, LNG = -33.8908, 151.2748  # Bondi Beach


def _pin(db, user, title, lat, lng, pin_type="tourist_attraction", active=True):
    db.add(MapPin(user_id=user.id, pin_type=pin_type, title=title, description=f"{title} d",
                  lat=lat, lng=lng, is_active=active,
                  created_at=datetime.now(timezone.utc)))


def _get(client):
    resp = client.get("/api/tourist-info", params={"lat": LAT, "lng": LNG})
    assert resp.status_code == 200
    return resp.json()


def test_attractions_filtered_and_sorted_by_distance(client, db):
    user = User(first_name="A", mobile_number="0400000010", join_code="JC0010")
    db.add(user)
    db.commit()
    _pin(db, user, "Far Walk", -33.9000, 151.2600)           # ~1.6 km
    _pin(db, user, "Near Pool", -33.8920, 151.2750)          # ~0.1 km
    _pin(db, user, "Too Far", -33.4000, 151.2000)            # ~55 km: excluded
    _pin(db, user, "Inactive", -33.8909, 151.2749, active=False)
    _pin(db, user, "Wrong Type", -33.8909, 151.2749, pin_type="offering")
    db.commit()

    data = _get(client)
    assert [a["name"] for a in data["attractions"]] == ["Near Pool", "Far Walk"]
    dists = [a["distance_km"] for a in data["attractions"]]
    assert dists == sorted(dists) and dists[0] < 0.5 and dists[1] < 20
    assert set(data["attractions"][0]) == {"name", "description", "lat", "lng", "distance_km"}


def test_no_attractions_still_returns_static_info(client):
    data = _get(client)
    assert data["attractions"] == []
    assert data["emergency"]["police_ambulance_fire"] == "000"
    assert data["transport"] and data["tips"]
