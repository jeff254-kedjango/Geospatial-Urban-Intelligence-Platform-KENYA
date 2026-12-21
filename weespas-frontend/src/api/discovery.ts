// Commerce's public discovery contract `pe-commerce-discovery/1` (M11 / WP-C11) — PE's own shops and products.
// docs/commerce/public-discovery-contract.md is the contract; commerce/schemas/discovery.py its allow-list. Reads only:
// a card leads to the existing shop page (/trade/shops/:shopId — catalogue, basket, order), nothing here orders.
//
// SYNTHETIC PROVENANCE (2026-12-17): every shop card and product card carries `provenance.development_data` (true /
// false / null = unknown). It is kept as received (an absent or malformed indicator is UNKNOWN, never genuine) and
// every surface of /trade/discover labels it (provenanceLabel).
//
// RECORD ORIGIN (M13 AC-13H-17): the same fact as `real` / `synthetic` / `unknown` (`provenance.origin`, derived from the
// flag; a stated origin that contradicts the flag makes the record UNKNOWN — nothing turns synthetic into real). A card
// is placed in a building only when its origin is the building identity's own (buildingVerdictFor): a development shop
// never in a real building, a genuine shop never in a development one, a shop of unknown origin in none.
//
// BUILDINGS: this client talks to Commerce directly, and Commerce only says which shops the twin LINKED to a `wsp_id`.
// Whether that identity may carry shops NOW is asked of Weespas (verifyBuildingIdentities → GET
// /trade/discovery/identities: the server-side check at the Twin registry, the two taps). A card says "in a building
// of the 3D city" ONLY for a verdict `eligible`; anything else — refused, unverifiable, the question failing — is
// withheld (fail closed).
import { apiBase, commerceFetch, type CommerceSession } from './commerce';
import { API_BASE_URL } from './config';

export const DISCOVERY_FORMAT = 'pe-commerce-discovery/1';

// `available: false` (no average, no count): Commerce could not read the provenance that excludes development-generated
// reviews — ratings are unavailable, never "none".
export type RecordOrigin = 'real' | 'synthetic' | 'unknown';
export interface Provenance { development_data: boolean | null; origin?: RecordOrigin }
export const DEVELOPMENT_LABEL = 'Development data';
export const originOfFlag = (flag: boolean | null | undefined): RecordOrigin => (flag === true ? 'synthetic' : flag === false ? 'real' : 'unknown');
/** The record origin of a card / product (from its normalised development flag). */
export const originOf = (p: Provenance | null | undefined): RecordOrigin => originOfFlag(p?.development_data);
export const PROVENANCE_UNKNOWN_LABEL = 'Provenance unavailable';
/** The label of a record that is not positively genuine; null for one positively not development data. */
export function provenanceLabel(p: Provenance | null | undefined): string | null {
  if (p?.development_data === false) return null;
  return p?.development_data === true ? DEVELOPMENT_LABEL : PROVENANCE_UNKNOWN_LABEL;
}
const provenanceOf = (raw: unknown): Provenance => {
  const r = raw as { development_data?: unknown; origin?: unknown } | null | undefined;
  const flag = r?.development_data === true ? true : r?.development_data === false ? false : null;
  // a stated origin that contradicts the flag: UNKNOWN — never genuine, and never silently "repaired"
  const development = r?.origin !== undefined && r?.origin !== originOfFlag(flag) ? null : flag;
  return { development_data: development, origin: originOfFlag(development) };
};

export interface DiscoveryRating { average: number | null; count: number | null; available: boolean; basis: 'verified_purchase'; scope: 'seller' }
export interface DiscoveryCard {
  shop_id: string;
  business_id: string;
  trading_name: string | null;
  name: string;
  shop_category: string | null;
  description: string | null;
  media: { avatar_url: string | null; banner_url: string | null };
  location: { status: 'mapped' | 'unmapped'; lat: number | null; lng: number | null; basis: string };
  building: { wsp_id: string; floor: string | null; unit: string | null; shop_number: string | null; entrance: string | null; wayfinding: string | null } | null;
  neighbourhood: { slug: string; name: string } | null;
  rating: DiscoveryRating;
  provenance: Provenance;
  /** M14: what Commerce claims — never a verified building link (`verified_building_link` is always false). */
  claims?: { point: 'shop_published_point' | 'none'; building: 'twin_link_unconfirmed' | 'none'; verified_building_link: false };
}
export interface DiscoveryProduct {
  id: string; shop_id: string; business_id: string; title: string; description: string | null; media_urls: string[];
  product_category: string | null; currency: string; pricing_mode: string; price_cents: number; effective_price_cents: number;
  in_stock: boolean; has_variants: boolean; shop: DiscoveryCard; provenance: Provenance;
}
export interface ShopDetail extends DiscoveryCard {
  hours: { state: string; open_now: boolean | null; next_change_at: string | null };
  fulfilment: { collection_offered: boolean | null; delivery_offered: boolean | null };
}
export interface ComparedShop extends ShopDetail {
  catalogue: { published_items: number; product_categories: string[]; price_range_cents: { min: number; max: number } | null; currency: string | null };
}
export interface ShopFilters { shop_category?: string; product_category?: string; neighbourhood?: string; q?: string }
export interface Neighbourhoods { neighbourhoods: { slug: string; name: string }[]; neighbourhood_basis: string; wards: { available: boolean; reason: string } }

export class DiscoveryError extends Error {
  constructor(readonly status: number, readonly code: string | null) {
    super(code ? `Discovery refused: ${code}` : `Discovery answered ${status}`);
    this.name = 'DiscoveryError';
  }
}

async function get<T>(session: CommerceSession, path: string, params: [string, string][] = []): Promise<T> {
  const q = new URLSearchParams(params).toString();
  const res = await commerceFetch(`${apiBase(session.commerce_url)}/discovery${path}${q ? `?${q}` : ''}`,
    { headers: { Authorization: `Bearer ${session.token}` } }, 'omit');
  const body = await res.json().catch(() => null) as { format?: string; detail?: { code?: string } } | null;
  if (!res.ok) throw new DiscoveryError(res.status, body?.detail?.code ?? null);
  if (!body || body.format !== DISCOVERY_FORMAT) throw new DiscoveryError(res.status, 'unexpected-document');
  return body as unknown as T;
}

const filters = (f: ShopFilters): [string, string][] =>
  (Object.entries(f) as [string, string | undefined][]).filter((e): e is [string, string] => !!e[1]);

// the indicator is normalised once, here: what the page reads is always true / false / null
const withCard = <T extends DiscoveryCard>(c: T): T => ({ ...c, provenance: provenanceOf(c.provenance) });
const withProduct = (p: DiscoveryProduct): DiscoveryProduct => {
  const shop = withCard(p.shop);
  // a product is development data when it says so, or when its shop is; unknown stays unknown
  return { ...p, shop, provenance: shop.provenance.development_data === true ? { development_data: true, origin: 'synthetic' } : provenanceOf(p.provenance) };
};
const paged = (cursor?: string): [string, string][] => [['limit', String(PAGE)], ...(cursor ? [['cursor', cursor] as [string, string]] : [])];
export const PAGE = 20;
export const PRODUCT_COMPARE_MAX = 4;

export const discoveryApi = {
  neighbourhoods: (s: CommerceSession) => get<Neighbourhoods>(s, '/neighbourhoods'),
  shops: async (s: CommerceSession, f: ShopFilters, cursor?: string) => {
    const r = await get<{ shops: DiscoveryCard[]; next_cursor: string | null }>(s, '/shops', [...filters(f), ...paged(cursor)]);
    return { shops: r.shops.map(withCard), next_cursor: r.next_cursor ?? null };
  },
  products: async (s: CommerceSession, f: ShopFilters, cursor?: string) => {
    const r = await get<{ products: DiscoveryProduct[]; next_cursor: string | null }>(s, '/products', [...filters(f), ...paged(cursor)]);
    return { products: r.products.map(withProduct), next_cursor: r.next_cursor ?? null };
  },
  compare: async (s: CommerceSession, shopIds: string[]) => {
    const r = await get<{ shops: ComparedShop[] }>(s, `/compare/${encodeURIComponent(shopIds[0])}`, shopIds.slice(1).map((id) => ['with', id] as [string, string]));
    return { shops: r.shops.map(withCard) };
  },
  /** One shop's profile: its card, published opening status and fulfilment options. */
  shop: async (s: CommerceSession, shopId: string) => withCard((await get<{ shop: ShopDetail }>(s, `/shops/${encodeURIComponent(shopId)}`)).shop),
  /** One shop's public catalogue, page by page. */
  catalogue: async (s: CommerceSession, shopId: string, cursor?: string) => {
    const r = await get<{ products: DiscoveryProduct[]; next_cursor: string | null }>(s, '/products', [['shop_id', shopId], ...paged(cursor)]);
    return { products: r.products.map(withProduct), next_cursor: r.next_cursor ?? null };
  },
  /** Up to four products side by side: exactly the chosen ones still on offer, in the chosen order. */
  productCompare: async (s: CommerceSession, ids: string[]) => {
    const chosen = [...new Set(ids)].slice(0, PRODUCT_COMPARE_MAX);
    const r = await get<{ products: DiscoveryProduct[] }>(s, '/products', [['limit', '50'], ...chosen.map((id) => ['id', id] as [string, string])]);
    // only what was chosen (an answer never adds a product), in the chosen order
    return { products: r.products.map(withProduct).filter((p) => chosen.includes(p.id)).sort((a, b) => chosen.indexOf(a.id) - chosen.indexOf(b.id)) };
  },
  /** Every shop the twin linked to these building identities — each its own card. (Shown only for identities
   *  verifyBuildingIdentities confirmed.) */
  buildings: async (s: CommerceSession, wspIds: string[]) => {
    const r = await get<{ buildings: { wsp_id: string; shops: DiscoveryCard[] }[] }>(s, '/buildings', wspIds.map((w) => ['wsp_id', w] as [string, string]));
    return { buildings: r.buildings.map((b) => ({ wsp_id: b.wsp_id, shops: b.shops.map(withCard).filter((c) => c.building?.wsp_id === b.wsp_id) })) };
  },
};

// ----------------------------- the building identity question (Weespas → the Twin registry) -----------------------------
export type IdentityState = 'eligible' | 'ineligible' | 'unverified';
export interface BuildingVerdict { state: IdentityState; development: boolean; reason: string }
const CANONICAL_BUILDING = /^wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}$/;
export const IDENTITY_BATCH = 50;

/** May these building identities carry shops now? Asked of Weespas with the Weespas session token. NEVER throws and
 *  never answers "eligible" unless Weespas said exactly that with a boolean development flag: a failed, refused,
 *  malformed or missing answer is `unverified`; a non-canonical identifier is `ineligible` without being asked. */
export async function verifyBuildingIdentities(weespasToken: string | null, wspIds: string[], fetcher: typeof fetch = fetch): Promise<Map<string, BuildingVerdict>> {
  const out = new Map<string, BuildingVerdict>();
  const ids = [...new Set(wspIds)];
  for (const w of ids) out.set(w, CANONICAL_BUILDING.test(w) ? { state: 'unverified', development: false, reason: 'not-asked' } : { state: 'ineligible', development: false, reason: 'not-canonical' });
  const ask = ids.filter((w) => CANONICAL_BUILDING.test(w));
  if (!weespasToken || ask.length === 0) return out;
  for (let i = 0; i < ask.length; i += IDENTITY_BATCH) {
    const batch = ask.slice(i, i + IDENTITY_BATCH);
    try {
      const q = new URLSearchParams(batch.map((w) => ['wsp_id', w] as [string, string])).toString();
      const res = await fetcher(`${API_BASE_URL}/trade/discovery/identities?${q}`, { headers: { Authorization: `Bearer ${weespasToken}` } });
      const body = res.ok ? await res.json().catch(() => null) as { format?: string; identities?: unknown } | null : null;
      if (!body || body.format !== 'pe-twin-identity-verdicts/1' || !Array.isArray(body.identities)) {
        for (const w of batch) out.set(w, { state: 'unverified', development: false, reason: res.ok ? 'malformed' : `http-${res.status}` });
        continue;
      }
      for (const raw of body.identities as { wsp_id?: unknown; state?: unknown; reason?: unknown; development_data?: unknown; origin?: unknown }[]) {
        if (typeof raw?.wsp_id !== 'string' || !batch.includes(raw.wsp_id)) continue;          // only what was asked
        const reason = typeof raw.reason === 'string' ? raw.reason : 'unknown';
        // M13 AC-13H-17: a stated identity origin must be the one the development flag implies
        const inconsistent = typeof raw.development_data === 'boolean' && raw.origin !== undefined && raw.origin !== originOfFlag(raw.development_data);
        if (raw.state === 'eligible' && typeof raw.development_data === 'boolean' && !inconsistent) out.set(raw.wsp_id, { state: 'eligible', development: raw.development_data, reason });
        else if (inconsistent) out.set(raw.wsp_id, { state: 'ineligible', development: false, reason: 'eligibility-inconsistent' });
        else out.set(raw.wsp_id, { state: raw.state === 'ineligible' ? 'ineligible' : 'unverified', development: false, reason });
      }
    } catch {
      for (const w of batch) out.set(w, { state: 'unverified', development: false, reason: 'weespas-unreachable' });
    }
  }
  return out;
}

export const ORIGIN_MISMATCH = 'origin-mismatch';
/** The verdict that applies to THIS card's building (M13 AC-13H-17): an eligible identity whose record origin is not the
 *  card's own is `ineligible` / `origin-mismatch` for this card — the card is never placed in that building. */
export function buildingVerdictFor(card: Pick<DiscoveryCard, 'building' | 'provenance'>, verdicts: ReadonlyMap<string, BuildingVerdict>): BuildingVerdict | undefined {
  if (!card.building) return undefined;
  const v = verdicts.get(card.building.wsp_id);
  if (!v || v.state !== 'eligible') return v;
  return originOf(card.provenance) === originOfFlag(v.development) ? v : { state: 'ineligible', development: false, reason: ORIGIN_MISMATCH };
}

/** M14 (H14.3, 2026-12-20) — what a card CLAIMS about a building, kept apart from where its point is:
 *  `verified`    Weespas confirmed a GENUINE identity at the Twin registry — a verified building link;
 *  `development` the identity is a DEVELOPMENT identity — "Development data", a development link, never verified;
 *  `ineligible` / `unverified` / `checking` — no building is said (an origin mismatch, M13 AC-13H-17, is `ineligible`);
 *  `none` — the card names no building (its own point, if any, is a placement only). */
export type BuildingClaim = 'verified' | 'development' | 'ineligible' | 'unverified' | 'checking' | 'none';
export function buildingClaim(c: DiscoveryCard, verdicts: ReadonlyMap<string, BuildingVerdict>): BuildingClaim {
  if (!c.building) return 'none';
  const v = buildingVerdictFor(c, verdicts);
  if (!v) return 'checking';
  if (v.state === 'eligible') return v.development ? 'development' : 'verified';
  return v.state;
}

export function ratingText(r: DiscoveryRating): string {
  if (r.available !== true) return 'Ratings unavailable';
  if (!r.count || r.average === null) return 'No verified ratings yet';
  return `${r.average.toFixed(1)} ★ · ${r.count} verified purchase${r.count === 1 ? '' : 's'}`;
}
