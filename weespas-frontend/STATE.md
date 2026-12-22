# Weespas Frontend — Current State (authoritative)

_Last reconciled: 2026-06-22._

Single source of truth for the frontend as it exists today. `PROJECT_AUDIT.md`
(dated 2026-04-11) and `Audit_Report.md` (2026-05-04) are **historical** — they
predate whole feature areas now in `src/` and are kept for context only.

## What it is
A React 18 + TypeScript + Vite single-page app (~17.5k LOC) consuming the
Weespas backend API. Data via TanStack React Query; routing via React Router;
maps via Leaflet; charts via Recharts. Native `fetch` (no axios).

## Routes (`src/App.tsx`) — lazy-loaded with Suspense + per-route error boundary
`/` (home: Hero + search + property list/gallery + shorts) · `/favorites` ·
`/login` · `/register` · `/profile` · `/stats` (agent/staff/admin dashboard) ·
`/admin` (admin panel) · `/staff` · `/customer-care` · `/agents` ·
`/agents/:agentId`.

## Feature areas (`src/components/`)
- **layout/** — Navbar (the floating desktop dock: search, icon dock with the current
  item as a labelled pill, Services → MegaMenu, theme, Trade, account; on a phone a slim
  top bar), MobileBottomNav (the phone's floating bottom dock; its centre button opens
  MobileMenuSheet — the phone "mega menu", a full-screen sheet of service tiles, never a
  dropdown), Footer (the one site footer on every customer page, the storefront included,
  in the navbar's colour; AppFooter only in the business workspace), Hero, SearchPanel,
  Splash, ScrollToTop, PropertyGallery. (Navigation refresh 2026-12-20.)
- **trade/** — the ONE storefront `/shop/:key` (`Storefront.tsx`): hero, About + Visit
  cards — `storefront/BranchPicker.tsx` (a disclosure INSIDE the Visit card — normal flow, never an
  overlay, so nothing later on the page can cover it; listing the business's branches with the
  distance from the visitor, computed on the device, open / closed from each branch's own
  hours, and "View on map" → `map/BranchMap.tsx` with directions) and
  `storefront/StorefrontHours.tsx` (status in words, the week with today lit, upcoming
  changed days, ways of receiving an order) — then the catalogue and the order panel.
- **listings/** — PropertyCard / PropertyList (the home grid; two cards per row on phones) and
  FloorPlanChip: the "Floor plan" label on every card — a hover pop-up with a pointer, a
  bottom sheet on touch — reading `GET /properties/{id}/documents` (+ `/file`) only when used.
- **property/** — PropertyDetails (+ById), gallery/lightbox.
- **shorts/** — vertical video feed / Reels (ShortsShelf, VerticalVideoFeed,
  ShortItem, ShortCard).
- **analytics/** — agent/admin dashboards (engagement, category-interest,
  price-range, conversion-funnel, heatmap, summary strip).
- **map/** — PropertyMap + PropertyLocationMap + BranchMap (Leaflet; content handed to
  Leaflet only as text elements — popupContent.ts, htmlSinks.test.ts).
- **ui/** — badges, modals (Add/Edit property, advanced search, confirm-delete),
  pagination, sort/view toggles, unified search panel, image gallery, etc.

## Auth model
- JWT stored in `localStorage` (`weespas_token`; profile cached as
  `weespas_user`) — see `src/context/AuthContext.tsx`.
- Bearer token attached per-call via `authHeaders()` (`src/api/auth.ts`);
  shared `fetchJson()` in `src/api/config.ts` sends `credentials: 'include'`
  (for the analytics session cookie) and redirects to `/login` on 401.

## Configuration
- `VITE_API_BASE_URL` (in `.env`, git-ignored; template in `.env.example`) —
  base URL of the backend API; consumed in `src/api/config.ts`. No secrets in
  the frontend env.
- `VITE_MEDIA_ORIGINS` (optional, same files) — comma-separated exact origins,
  beyond the page and API origins, that images may be loaded from. Unset =
  none. One value, two uses (both via `src/utils/mediaPolicy.ts`): the
  page-side check (`trustedMediaUrl` in `src/utils/media.ts`, used by
  `components/ui/TrustedImage.tsx` — the app's only `<img>`), and the
  `img-src` Content-Security-Policy that `vite.config.ts` writes into
  `index.html` and the Vite servers send as a header. Keep it equal to
  `MEDIA_ORIGINS` in the weespas and commerce backends (SECURITY.md §13).
- **Builds have no default API.** The dev server falls back to
  `http://127.0.0.1:8000/api/v1`; `vite build` does not — it fails unless
  `VITE_API_BASE_URL` is set (`.env.production`, template
  `../deploy/weespas-frontend.env.prod.example`) and refuses a loopback value unless
  `WEESPAS_ALLOW_LOOPBACK_BUILD=1` (`src/utils/buildImagePolicy.ts`).
  `scripts/image-csp.mjs` prints the built policy, renders it as a host header
  snippet, and verifies a host config / a live URL against the build.

## Run / build / test
```bash
cd weespas-frontend
npm install
cp .env.example .env        # adjust VITE_API_BASE_URL if needed
npm run dev                 # http://localhost:5173
npm run build               # tsc + vite production build — needs .env.production
                            # (VITE_API_BASE_URL; no default, loopback refused). Local test
                            # artifact: WEESPAS_ALLOW_LOOPBACK_BUILD=1 npm run build
npm run csp:verify          # check the built image policy (see deploy/weespas-frontend.conf)
npm run test:run            # vitest (jsdom + React Testing Library)
```

## Tests
Starter Vitest suite (see `vite.config.ts` `test` block + `src/setupTests.ts`):
- `src/utils/format.test.ts` — price/distance/bed-bath formatters.
- `src/utils/roles.test.ts` — role helpers.
- `src/components/ui/ListingTypeBadge.test.tsx` — RTL render smoke test.

Starter-level by design — extend with hook tests (React Query) and
page-level interaction tests next.

## Hygiene note
A `.gitignore` now excludes `node_modules/`, `dist/`, and `.env` (none were
ignored before). The on-disk `dist/` is a build artifact and is not tracked.

## Home page order (2026-12-20)
Hero → featured gallery → "Latest properties near you": each page of results is preceded by its
slice of the short-video shelf (video first; the shelf is absent when the feed has no videos),
then the listing cards.

## What a page loads (2026-12-20 performance pass)
- The home feed (`/properties`, `/properties/shorts`) is requested only on `/` and
  `/properties/:id` — not on every route.
- Loaded on first use, not in the first bundle: the listings map and the details panel (Leaflet),
  the vertical video feed, the advanced-search dialog, the storefront's branch map.
- Motion follows `styles/interactions.css`: only transform / opacity are animated, nothing loops at
  rest, hover effects sit behind `(hover: hover)`, every animation has a reduced-motion rule. No
  backdrop blur on the phone's fixed bars or on dialog scrims.
- Long lists (storefront products, listing cards) use `content-visibility: auto` and memoised
  cards; the navbar reacts to scrolling at most once per frame and re-renders only on a change.
- Measured with `e2e/perf-audit.e2e.cjs` (real browser, production build, disposable stack).

## Storefront rules (round 5, 2026-12-20 — `e2e/storefront-defects.e2e.cjs`)
- Entrance animations of containers (the route wrapper `.page-transition`, the storefront's
  `.st-info` cards) animate **opacity only**: a running transform makes the element the containing
  block of `position: fixed` descendants (basket bar, order sheet, scrims). Transforms are fine on
  leaf items that hold no fixed / overlay content.
- No stacking work-arounds: content that must not be covered is in the flow (branch list) or
  portalled to `<body>` (dialogs, floor-plan pop-up).
- `/shop/:key` without a Commerce session: the skeleton while the sign-in is being restored or the
  token minted (`ShopPage` → `sessionPending`), the sign-in invitation for a visitor who is not
  signed in — never "couldn't load".
- Public hours: a server fault is retried once, an answer never; the branch picker does not re-ask a
  failed query; the Visit card says "The opening hours could not be loaded" with "Try again".
- The navbar keeps the signed-in shape (invisible placeholders) while a stored sign-in is restored.
- Placeholders mirror what they stand for (the hours skeleton is the hours card with invisible text;
  the Follow button's place is held) so nothing moves when data arrives.
- Category chips wrap (no sideways row with a hidden scrollbar); they and the grid appear once the category names
  have answered. Nothing below the hero is laid out before the profile (About + Visit) and the hours (tabs,
  catalogue) have answered.
- The default branch is the seller's oldest shop (`storefront/orderedShops.ts`): Commerce lists shops unordered.
- Web font: `display=optional` (index.html) — the text never re-flows when the font arrives.
- **Typography (Owner, 2026-12-22):** the LOGO has its own face — the "weespas" wordmark is Plus Jakarta Sans
  (`--font-logo`, used ONLY by the navbar / footer / sign-in / register / profile wordmarks); headings and body are
  Nunito (`--font-heading`, `--font-body`), so no title or header reads as the logo. The 2026-12-19 refresh had put
  every text in Plus Jakarta Sans; reverted. Pinned by `src/styles/typography.test.ts`.
- **Quick Buys (Owner, 2026-12-22):** compact cards of the WeesStock Markets tile scale (8 px grid gap, 4 px around the
  picture, 12 px title, 14 px price, 28 px button). On a phone / tablet the section is a CAROUSEL of six cards a page —
  two columns × three rows on a phone, three × two on a tablet, 4:3 pictures so a page fits one screen — with the
  previous / next arrows on EITHER SIDE of the cards (never below them) and a sideways swipe (`ProductShelf.tsx`).
  Desktop rail: three columns, the pager under the grid. Browser evidence: `e2e/trade-mobile.e2e.cjs`.
- `html { scrollbar-gutter: stable }` (Navbar.css): the centred fixed bar does not slide when the scrollbar appears.
- Navbar between 769 px and a wide screen: the search box gives way (min 140 px), so the account avatar stays inside
  the viewport (820 px reported reaching 864 px).
