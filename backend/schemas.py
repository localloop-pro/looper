"""LOOPER API — Pydantic Schemas"""
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Any, Literal, Optional, List
from datetime import datetime


class OnboardUserRequest(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=100)
    mobile_number: str = Field(..., pattern=r"^(0\d{9}|\+61\d{9})$")  # AU format
    interest_category: Optional[str] = Field(None, max_length=100)
    user_type: Optional[str] = Field("local", max_length=20)  # local, tourist, business
    preferred_language: Optional[str] = Field("en", max_length=10)


class OnboardUserResponse(BaseModel):
    # Public-safe ack only — no user_id, join_code or first_name (looper#158).
    message: str


class CardOffer(BaseModel):
    """One public offer on a business's HybridCard (never a ranking input)."""
    kind: str  # deal, giftcard, job
    title: str
    summary: Optional[str] = None


class SearchResult(BaseModel):
    business_id: int
    name: str
    category: str
    address: Optional[str]
    lat: Optional[float]
    lng: Optional[float]
    review_count: int
    avg_rating: Optional[float]
    top_review: Optional[str]  # most recent helpful review excerpt
    distance_km: Optional[float]
    website: Optional[str] = None
    card_url: Optional[str] = None  # HybridCard public card link (never a ranking input)
    offers: List[CardOffer] = []  # active public offers on that card (additive)


class SearchPin(BaseModel):
    """A LocalLoop map post near the search point (news, offer, sale, ...).
    Informational: pins never rank businesses (BRIDGE-CONTRACT-v1 §7)."""
    pin_id: str
    category: str
    subcategory: Optional[str] = None
    title: str
    summary: Optional[str] = None
    locality: Optional[str] = None
    place_name: Optional[str] = None
    po_box: Optional[str] = None
    lat: float
    lng: float
    distance_km: Optional[float] = None
    business_name: Optional[str] = None
    public_url: Optional[str] = None
    expires_at: Optional[datetime] = None


class SearchResponse(BaseModel):
    query: str
    results: List[SearchResult]
    pins: List[SearchPin] = []  # LocalLoop map posts near the point (additive, looper feed)
    message: str  # contextual message from LOOPER
    total_results: int
    # Set (km) only when nothing matched inside radius_km and the one
    # widened pass ran (looper#73). Additive and optional; null otherwise.
    widened_to_km: Optional[float] = None


class SubmitReviewRequest(BaseModel):
    business_id: int
    user_id: int
    rating: int = Field(..., ge=1, le=5)
    review_text: str = Field(..., min_length=10, max_length=2000)
    # No verified_visit: it is set server-side (always False for direct posts).


class MapPinRequest(BaseModel):
    user_id: int
    pin_type: str = Field(..., max_length=30)  # offering, looking_for, event, alert
    title: str = Field(..., max_length=200)
    description: Optional[str] = Field(..., max_length=2000)
    # Same bounds as the read params (routes/params.py): the #160 bounding box
    # never matches a pin stored outside them (looper#162).
    lat: float = Field(..., ge=-90.0, le=90.0, allow_inf_nan=False)
    lng: float = Field(..., ge=-180.0, le=180.0, allow_inf_nan=False)
    category: Optional[str] = Field(..., max_length=100)
    # 0 means no expiry. The upper bound keeps timedelta/datetime from
    # overflowing into a 500 (looper#169).
    expires_in_days: Optional[int] = Field(30, ge=0, le=365)


class MapPinResponse(BaseModel):
    pin_id: int
    title: str
    pin_type: str
    lat: float
    lng: float
    created_at: datetime


class HybridCardDealPayload(BaseModel):
    """LooperIngestPayload — FROZEN shape per BRIDGE-CONTRACT-v1 §3b.
    Receiver adapts to the sender, never the reverse. Note: `eventId` is
    camelCase in an otherwise snake_case payload (sender's exact shape)."""
    model_config = ConfigDict(extra="ignore")  # tolerate future additive sender fields

    source: str  # "hybridcard"
    eventId: str
    hybrid_card_id: str
    deal_id: str
    business_name: str
    category: str
    pin_type: str  # offering | event
    sub_type: Optional[str] = None
    title: str
    short_description: Optional[str] = None
    discount_size: float = 0  # contract type is number (12.5 is valid) — stored, never ranked on (§7)
    lat: float
    lng: float
    hours: Optional[str] = None
    public_card_url: Optional[str] = None
    active: bool = True
    updated_at: Optional[str] = None
    rank_boost: bool = False  # contract marker; ignored by all logic


class HybridCardCardPayload(BaseModel):
    """Card-lifecycle payload (card.upserted / card.removed) — T2 spec in
    new-card localloop-waze-bridge/implementation-spec.md. eventId mirrors
    the deal payload; the T2 sender isn't built yet — flagged as open
    question R2 in .SEED/decisions/legacy-decisions-archive.md (Phase 0 / F1.1)."""
    model_config = ConfigDict(extra="ignore")

    event_kind: str = "card"
    eventId: str
    hybrid_card_id: str
    slug: Optional[str] = None
    business_name: str
    category: str  # already mapped via contract §5 by the sender
    sub_type: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    hours: Optional[Any] = None  # T2 spec says object; deal payload says string — tolerate both
    public_card_url: Optional[str] = None
    archetype: Optional[str] = None
    status: Optional[str] = None
    active: bool = True
    updated_at: Optional[str] = None
    rank_boost: bool = False


class LocalLoopPinPayload(BaseModel):
    """LocalLoop map → Looper pin feed (POST /api/ingest/localloop-pin).
    Same envelope rules as the HybridCard receivers: X-HC-* HMAC over the raw
    body, idempotent on eventId, updated_at orders retries, active=false
    means the pin left the map. Unknown fields are ignored so the map can
    grow the payload without a Looper release."""
    model_config = ConfigDict(extra="ignore")

    source: str = "localloop"
    eventId: str = Field(..., min_length=1, max_length=64)
    pin_id: str = Field(..., min_length=1, max_length=64)
    # Required when active (a post on the map); optional for pin.removed,
    # where the sender may only know the id of what left the map.
    category: Optional[str] = Field(None, min_length=1, max_length=40)
    subcategory: Optional[str] = Field(None, max_length=80)
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    summary: Optional[str] = Field(None, max_length=1000)
    locality: Optional[str] = Field(None, max_length=140)
    place_name: Optional[str] = Field(None, max_length=180)
    po_box: Optional[str] = Field(None, max_length=12)
    lat: Optional[float] = Field(None, ge=-90.0, le=90.0, allow_inf_nan=False)
    lng: Optional[float] = Field(None, ge=-180.0, le=180.0, allow_inf_nan=False)
    hybrid_card_id: Optional[str] = Field(None, max_length=100)
    business_name: Optional[str] = Field(None, max_length=200)
    public_url: Optional[str] = Field(None, max_length=500)
    expires_at: Optional[str] = None
    active: bool = True
    updated_at: Optional[str] = None

    @model_validator(mode="after")
    def _active_pin_is_complete(self):
        if self.active and None in (self.category, self.title, self.lat, self.lng):
            raise ValueError("an active pin needs category, title, lat and lng")
        return self


class HybridCardListingPayload(BaseModel):
    """HybridCard ListingPayload: a job, rental or gift card (looper#273).
    Field for field the sender's buildListingPayload(), plus three optional
    fields HybridCard proposes to add later. Unknown fields are ignored, and
    the ledger keeps only the fields named here, so personal data sent by
    mistake is never stored."""
    model_config = ConfigDict(extra="ignore")

    source: Literal["hybridcard"]
    event_kind: Literal["job", "rental", "giftcard"]
    eventId: str = Field(..., min_length=1, max_length=64)
    hybrid_card_id: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(..., max_length=100)  # the sender allows an empty category
    lat: Optional[float] = Field(None, ge=-90.0, le=90.0, allow_inf_nan=False)
    lng: Optional[float] = Field(None, ge=-180.0, le=180.0, allow_inf_nan=False)
    public_card_url: str = Field(..., max_length=500)
    active: bool
    updated_at: Optional[str] = None
    rank_boost: Literal[False] = False  # anti-bias: a listing asking for a boost is refused
    # Proposed additive fields (hybridcard-v2 .seed/card-map-bridge/SPEC.md); not sent today.
    listing_id: Optional[str] = Field(None, min_length=1, max_length=64)
    employment_type: Optional[str] = Field(None, max_length=40)
    rental_kind: Optional[str] = Field(None, max_length=40)
