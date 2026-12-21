"""Response models of the public discovery contract ``pe-commerce-discovery/1`` (M11 / WP-C11).

These models ARE the allow-list: FastAPI serialises only the fields declared here, so a field added to a service dict
never reaches a client until it is declared — and tests/test_discovery_public_fields.py pins the declared set against
plan 15 §14.2 and the never-public names (OD-25 included). docs/commerce/public-discovery-contract.md is the text.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, computed_field

from PE.commerce.schemas.operations import PublicVariantOut, PublicOfferOut
from PE.ops.data_origin import origin_from_flag

Format = Literal["pe-commerce-discovery/1"]


class MediaOut(BaseModel):
    avatar_url: Optional[str] = None
    banner_url: Optional[str] = None


class LocationOut(BaseModel):
    """The shop's OWN published point (the owner set it); null coordinates when the shop has none."""
    status: Literal["mapped", "unmapped"]
    lat: Optional[float] = None
    lng: Optional[float] = None
    basis: Literal["shop_published_point"]


class BuildingOut(BaseModel):
    """Present only when the twin LINKED the shop to this canonical building identity."""
    wsp_id: str
    floor: Optional[str] = None
    unit: Optional[str] = None
    shop_number: Optional[str] = None
    entrance: Optional[str] = None
    wayfinding: Optional[str] = None


class NeighbourhoodRefOut(BaseModel):
    slug: str
    name: str


class RatingOut(BaseModel):
    """The existing verified-purchase rating (one review per settled order, by its buyer), per seller, over reviews
    with NO development-generated provenance. ``available: false`` (average and count null) when the provenance
    cannot be read — unavailable, never "no ratings"."""
    average: Optional[float] = None
    count: Optional[int] = None
    available: bool
    basis: Literal["verified_purchase"]
    scope: Literal["seller"]


class ProvenanceOut(BaseModel):
    """Synthetic provenance (2026-12-17): ``development_data`` true = recorded as development-generated in
    ``synthetic_provenance`` (the shop or its business; for a product also its listing); false = not recorded;
    null = the provenance could not be read — UNKNOWN, never "genuine". Production answers never carry true.
    ``origin`` (M13 AC-13H-17, additive): the same fact in the shared record-origin vocabulary (ops/data_origin.py) —
    ``synthetic`` / ``real`` / ``unknown``; derived from ``development_data`` alone, so the two can never disagree."""
    development_data: Optional[bool] = None
    basis: Literal["synthetic_provenance"]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def origin(self) -> Literal["real", "synthetic", "unknown"]:
        return origin_from_flag(self.development_data)  # type: ignore[return-value]


class ClaimsOut(BaseModel):
    """M14 (H14.3, 2026-12-20): the CLAIMS a card makes, kept distinct. ``point`` — the shop's own published point (a
    map marker there is a PLACEMENT: it says nothing about any building). ``building`` — ``twin_link_unconfirmed`` when
    the twin linked the shop's reference to ``building.wsp_id``; Commerce never confirms that identity (active,
    admitted, genuine origin is the Twin registry's verdict, pe-twin-discovery-eligibility/1), so
    ``verified_building_link`` is always false here — only a client / door that holds the registry's verdict for a
    genuine (non-development) identity may present a verified building link."""
    point: Literal["shop_published_point", "none"]
    building: Literal["twin_link_unconfirmed", "none"]
    verified_building_link: Literal[False]


class StreetPositionOut(BaseModel):
    along_m: float
    offset_m: float


class ShopCardOut(BaseModel):
    shop_id: str
    business_id: str
    trading_name: Optional[str] = None
    name: str
    shop_category: Optional[str] = None
    description: Optional[str] = None
    media: MediaOut
    location: LocationOut
    building: Optional[BuildingOut] = None
    neighbourhood: Optional[NeighbourhoodRefOut] = None
    rating: RatingOut
    provenance: ProvenanceOut
    claims: ClaimsOut


class HoursStatusOut(BaseModel):
    """The published opening status (services/branches.status_of): ``open_now`` is null when no hours are published."""
    state: Literal["open", "closed", "unknown"]
    open_now: Optional[bool] = None
    next_change_at: Optional[datetime] = None


class FulfilmentOut(BaseModel):
    collection_offered: Optional[bool] = None
    delivery_offered: Optional[bool] = None


class ShopDetailOut(ShopCardOut):
    hours: HoursStatusOut
    fulfilment: FulfilmentOut


class PriceRangeOut(BaseModel):
    min: int
    max: int


class CatalogueSummaryOut(BaseModel):
    """Of the PUBLIC catalogue only: what anybody can list at GET /shops/{shop_id}/items."""
    published_items: int
    product_categories: list[str]
    price_range_cents: Optional[PriceRangeOut] = None
    currency: Optional[str] = None


class ComparedShopOut(ShopDetailOut):
    catalogue: CatalogueSummaryOut


class StreetShopOut(ShopCardOut):
    street: StreetPositionOut


class ProductCardOut(BaseModel):
    id: str
    shop_id: str
    business_id: str
    title: str
    description: Optional[str] = None
    media_urls: list[str]
    item_kind: str
    product_category: Optional[str] = None
    currency: str
    pricing_mode: str
    price_cents: int
    effective_price_cents: int
    offer: Optional[PublicOfferOut] = None
    in_stock: bool
    has_variants: bool
    variants: list[PublicVariantOut]
    shop: ShopCardOut
    provenance: ProvenanceOut


# ----------------------------- responses -----------------------------

class ShopsPageOut(BaseModel):
    format: Format
    shops: list[ShopCardOut]
    next_cursor: Optional[str] = None
    neighbourhood_basis: Optional[str] = None


class ShopOut(BaseModel):
    format: Format
    shop: ShopDetailOut


class ProductsPageOut(BaseModel):
    format: Format
    products: list[ProductCardOut]
    next_cursor: Optional[str] = None
    neighbourhood_basis: Optional[str] = None


class BuildingShopsOut(BaseModel):
    """One asked building and EVERY eligible shop the twin linked to it — each its own card."""
    wsp_id: str
    shops: list[ShopCardOut]


class BuildingsOut(BaseModel):
    format: Format
    buildings: list[BuildingShopsOut]
    truncated: bool
    building_rule: Literal["linked_by_twin_reference_only"]


class StreetInfoOut(BaseModel):
    length_m: float
    width_m: float
    points: int
    basis: Literal["client_supplied_centreline"]


class StreetOut(BaseModel):
    format: Format
    shops: list[StreetShopOut]
    truncated: bool
    street: StreetInfoOut


class CompareOut(BaseModel):
    format: Format
    shops: list[ComparedShopOut]


class WardsOut(BaseModel):
    available: bool
    reason: str


class NeighbourhoodsOut(BaseModel):
    format: Format
    neighbourhoods: list[NeighbourhoodRefOut]
    neighbourhood_basis: str
    wards: WardsOut


class DevPlacementOut(BaseModel):
    """DEVELOPMENT ONLY: a simulated placement of a seeded shop — never a building link, never a marker."""
    shop_id: str
    name: str
    lat: float
    lng: float
    county_code: Optional[str] = None
    label: Literal["simulated_development_placement"]


class DevPlacementsOut(BaseModel):
    format: Format
    simulated: Literal[True]
    label: Literal["simulated_development_placement"]
    statement: str
    placements: list[DevPlacementOut]
    truncated: bool


class ContractOut(BaseModel):
    format: Format
    document: str
    scope: str
    routes: list[str]
    identities: dict[str, str]
    building_rule: str
    rating: dict[str, str]
    provenance: dict[str, str]
    claims: dict[str, str]
    neighbourhood_basis: str
    wards: WardsOut
    never_public: list[str]
    limits: dict[str, float]
