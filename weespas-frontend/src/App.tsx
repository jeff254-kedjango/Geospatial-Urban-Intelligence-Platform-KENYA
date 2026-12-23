// src/App.tsx
import React, { useState, useEffect, useMemo, useCallback, lazy, Suspense } from 'react';
import { reportSessionGeo } from './api/analytics';
import { BrowserRouter as Router, Routes, Route, Navigate, useLocation, useMatch, useNavigate } from 'react-router';
import Navbar from './components/layout/Navbar';
import Hero from './components/layout/Hero';
import SearchPanel from './components/layout/SearchPanel';
import PropertyGallery from './components/layout/PropertyGallery';
import Footer from './components/layout/Footer';
import AppFooter from './components/layout/AppFooter';
import MemoBar from './components/memos/MemoBar';
import { MemoHostProvider } from './components/memos/memoHost';
import { useAfterIdle } from './hooks/useAfterIdle';
import MobileBottomNav from './components/layout/MobileBottomNav';
import ScrollToTop from './components/layout/ScrollToTop';
import PropertyList from './components/listings/PropertyList';
import SortControls from './components/ui/SortControls';
import ViewToggle, { ViewMode } from './components/ui/ViewToggle';
import SaveSearchButton from './components/ui/SaveSearchButton';
import ContentModeToggle, { ContentMode } from './components/ui/ContentModeToggle';
import ShortsShelf from './components/shorts/ShortsShelf';
import RouteErrorBoundary from './components/ui/RouteErrorBoundary';
import PageTransition from './components/ui/PageTransition';
import PageMeta from './components/ui/PageMeta';
import { RadarLoaderBlock } from './components/ui/RadarLoader';

// Lazy-loaded pages (route-level code splitting)
const FavoritesPage = lazy(() => import('./pages/FavoritesPage'));
const LoginPage = lazy(() => import('./pages/LoginPage'));
const RegisterPage = lazy(() => import('./pages/RegisterPage'));
const ProfilePage = lazy(() => import('./pages/ProfilePage'));
const StatsPage = lazy(() => import('./pages/StatsPage'));
const PropertyConditionPage = lazy(() => import('./pages/PropertyConditionPage'));   // M12: building condition & BIM (owner)
const PropertyInspectionPage = lazy(() => import('./pages/PropertyInspectionPage')); // M13: assign a professional, read inspections (owner)
const AdminPage = lazy(() => import('./pages/AdminPage'));
const StaffPage = lazy(() => import('./pages/StaffPage'));
const CustomerCarePage = lazy(() => import('./pages/CustomerCarePage'));
const AgentsPage = lazy(() => import('./pages/AgentsPage'));
const AgentProfilePage = lazy(() => import('./pages/AgentProfilePage'));
const TradePage = lazy(() => import('./pages/TradePage'));
const SellerConsolePage = lazy(() => import('./pages/SellerConsolePage'));
// Staff and roles of a business (M8 / WP-C8) — inside the seller console.
const TeamPage = lazy(() => import('./pages/TeamPage'));
const BusinessTeamPage = lazy(() => import('./pages/BusinessTeamPage'));
const ShopTeamPage = lazy(() => import('./pages/ShopTeamPage'));
// Core shop operations (M9 / WP-C9): one branch's operations and a business's suppliers inside the seller
// console; the customer's basket per shop and their own shop orders.
const ShopOperationsPage = lazy(() => import('./pages/ShopOperationsPage'));
const ShopFloorConsolePage = lazy(() => import('./pages/ShopFloorConsolePage'));
const SuppliersPage = lazy(() => import('./pages/SuppliersPage'));
const ShopByIdRedirect = lazy(() => import('./pages/ShopPage').then((m) => ({ default: m.ShopByIdRedirect })));
// M11 / WP-C11: discovery of PE's own shops and products (Commerce's public discovery contract)
const DiscoverPage = lazy(() => import('./pages/DiscoverPage'));
const MyShopOrdersPage = lazy(() => import('./pages/MyShopOrdersPage'));
// Contact visibility (2026-12-22): "Who can see my number", and the one-time prompt for older subscriptions.
const PhoneVisibilityPage = lazy(() => import('./pages/PhoneVisibilityPage'));
const PrivacyNoticePage = lazy(() => import('./pages/PrivacyNoticePage'));
const PhoneVisibilityPrompt = lazy(() => import('./components/trade/follow/PhoneVisibilityPrompt'));
// M13 / WP-C13 (AC-C13-2): the parties' review-moderation cases and disputes
const ReviewModerationPage = lazy(() => import('./pages/ReviewModerationPage'));
const MarketsPage = lazy(() => import('./pages/MarketsPage'));
const MarketDetailPage = lazy(() => import('./pages/MarketDetailPage'));
// Not needed to paint any page, so not in the first bundle (2026-12-20 performance pass): the map view of the listings
// and the details panel (both bring Leaflet), the vertical video feed and the advanced-search dialog load on first use.
const PropertyMap = lazy(() => import('./components/map/PropertyMap'));
const PropertyDetails = lazy(() => import('./components/property/PropertyDetails'));
const VerticalVideoFeed = lazy(() => import('./components/shorts/VerticalVideoFeed'));
const AdvancedSearchModal = lazy(() => import('./components/ui/AdvancedSearchModal'));
// The floating chat window (thread, calls, attachments) is mounted on every page but shows nothing until there is a
// prompt or a conversation: it loads beside the page instead of in front of it.
const ShopFloorChatWindow = lazy(() => import('./components/shopfloor/ShopFloorChatWindow'));
// The app-wide floating cart (2026-12-20): every open shop basket, bottom-left on every page. Lazy and for signed-in
// people only, so an anonymous visit loads none of it and a signed-in page's first load is not delayed by it.
const FloatingCart = lazy(() => import('./components/trade/basket/FloatingCart'));
/** Mounts (and so loads) the floating cart only once the page is idle — never on a page's first-paint path. */
const DeferredFloatingCart: React.FC = () => (useAfterIdle(3000) ? <Suspense fallback={null}><FloatingCart /></Suspense> : null);
// §8 storefront page — /shop/:key handles both the canonical shareable URL (/shop/@<handle>) and
// the legacy fallback (/shop/<sellerId>). The "@" prefix inside the SAME param slot disambiguates
// the two families — no route ordering ambiguity, no shadow matches.
const ShopPage = lazy(() => import('./pages/ShopPage'));
import { AuthProvider, useAuth } from './context/AuthContext';
import { I18nProvider } from './i18n/I18nProvider';
import { LocationConsentDialog } from './components/location/LocationConsentDialog';
import {
  RESULT_EVENT as LOCATION_RESULT, consentedPosition, isGranted, manualPlace, requestLocationConsent, type Place,
} from './location/consent';
import { ToastProvider, useToast } from './context/ToastContext';
import { RevealProvider, useReveal } from './context/RevealContext';
import ThemeProvider from './theme/ThemeProvider';
import { ShopFloorProvider } from './components/shopfloor/ShopFloorContext';
import ToastContainer from './components/ui/Toast';
import SoftGate from './components/billing/SoftGate';
import SessionGate from './components/auth/SessionGate';
import { usePropertySearch } from './hooks/usePropertySearch';
import { useNearbySearch } from './hooks/useNearbySearch';
import { useShortsFeed } from './hooks/useShortsFeed';
import { usePropertyDetails } from './hooks/usePropertyDetails';
import { useFavorites } from './hooks/useFavorites';
import { useDismissals } from './hooks/useDismissals';
import { useFilterParams } from './hooks/useFilterParams';
import { Property, PropertyFilterParams } from './types/propertyApi';
import { openDirections } from './utils/safeUrl';
import './App.css';
import { userMessage } from './api/errors';
import { RouteAnnouncer, SkipLink } from './components/layout/SkipLink';

const RouteLoader = () => <RadarLoaderBlock minHeight="page" label="Loading page" />;

const AppContent: React.FC = () => {
  const { toast } = useToast();
  const { token } = useAuth();
  const { requestReveal } = useReveal();
  const { favoriteCount } = useFavorites();
  const { isDismissed, dismiss } = useDismissals();
  const { filters, setFilters, searchApplied, setSearchApplied, handleFilterChange } = useFilterParams();
  const [selectedPropertyId, setSelectedPropertyId] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<ViewMode>('list');
  const [contentMode, setContentMode] = useState<ContentMode>('image');
  // When a user clicks a short in the horizontal shelf, we open the vertical
  // feed and start playback at that exact short. Null means "open at the top".
  const [videoFeedInitialId, setVideoFeedInitialId] = useState<string | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const { pathname } = useLocation();
  // Owner, 2026-12-20: the site footer is uniform — the same footer on every customer page, the storefront
  // (/shop/…), trade and markets included. Only the business workspace (/trade/sell…, a tool with its own
  // shell) keeps the slim footer, in the same shell colour.
  const workspaceSurface = /^\/trade\/sell(\/|$)/.test(pathname);
  const tradeCustomerSurface = !workspaceSurface && /^\/(trade|shop|markets)(\/|$)/.test(pathname);
  // The home feed (listings + short videos) is asked for only where it is shown: `/` and the `/properties/:id`
  // deep link over it. Before 2026-12-20 every page — a storefront included — fetched both on load.
  const onHome = pathname === '/' || /^\/properties\/[^/]+$/.test(pathname);

  // M17-B (2026-12-23): the silent on-load read of the device location ("report once per session for analytics, if the
  // browser permission was already granted") is REMOVED — 24 §3.1: never on page load; only after "Allow location"
  // (location/consent.ts). A location for nearby results is asked for by the person's own action below.

  // Deep-link support: a verification notification (and any shared/bookmarked link) points at
  // `/properties/:id` (optionally `?confirm=1`). The property view is a panel over the home
  // page driven by `selectedPropertyId` — NOT a routed page — so we mirror the URL :id into
  // that same state. One source of truth, one code path: a deep-link then behaves exactly like
  // a card click (full-record resolve, ?confirm=1 auto-open all happen downstream unchanged).
  const navigate = useNavigate();
  const deepLinkMatch = useMatch('/properties/:id'); // query string is ignored by route matching
  const deepLinkId = deepLinkMatch?.params.id ?? null;
  useEffect(() => {
    if (deepLinkId) setSelectedPropertyId(deepLinkId);
  }, [deepLinkId]);

  // Closing the panel clears the selection; if we arrived via a deep-link URL, return to `/`
  // so the address bar matches what's on screen. A card-click open (URL still `/`,
  // deepLinkMatch null) closes exactly as before — no navigation.
  const closeDetails = () => {
    setSelectedPropertyId(null);
    if (deepLinkMatch) navigate('/');
  };

  const {
    pages: allPages,
    properties: allProperties,
    isLoading: allLoading,
    isError: allError,
    error: allErrorMessage,
    fetchNextPage,
    hasNextPage,
    isFetchingNextPage
  } = usePropertySearch(
    searchApplied ? filters : { skip: 0, limit: 12, sort_by: filters.sort_by, sort_order: filters.sort_order },
    token,
    onHome,
  );

  const SHELF_PAGE_SIZE = 6; // shorts per inline shelf
  const {
    items: shortsItems,
    fetchNextPage: fetchNextShortsPage,
    hasNextPage: hasNextShortsPage,
    isLoading: shortsLoading,
    isError: shortsError,
  } = useShortsFeed(token, SHELF_PAGE_SIZE, onHome);

  const {
    properties: nearbyProperties,
    isLoading: nearbyLoading,
    isError: nearbyError,
    error: nearbyErrorMessage,
    setQuery: setNearbyQuery
  } = useNearbySearch(filters);

  const selectedPropertyQuery = usePropertyDetails(selectedPropertyId);
  const hasGeo = filters.latitude !== undefined && filters.longitude !== undefined;
  const useNearby = searchApplied && hasGeo;
  const rawDisplayProperties: Property[] = useNearby ? nearbyProperties : allProperties;
  const displayProperties: Property[] = rawDisplayProperties.filter((p) => !isDismissed(p.id));
  const listLoading = useNearby ? nearbyLoading : allLoading;
  const listError = useNearby ? nearbyErrorMessage : allErrorMessage;

  // Default home feed: render per-page, with a Shorts shelf injected before
  // every page after the first. Filtered (nearby) mode keeps the flat list.
  const useInterleavedFeed = !useNearby;
  const filteredPages = useMemo(
    () => (useInterleavedFeed
      ? allPages.map((page) => page.items.filter((p) => !isDismissed(p.id)))
      : []),
    [allPages, isDismissed, useInterleavedFeed],
  );
  const visibleShorts = useMemo(
    () => (isDismissed ? shortsItems.filter((s) => !isDismissed(s.id)) : shortsItems),
    [shortsItems, isDismissed],
  );

  const activeProperty = selectedPropertyQuery.data ?? displayProperties.find((property) => property.id === selectedPropertyId) ?? displayProperties[0] ?? null;

  const handleSearch = () => {
    setSearchApplied(true);
    setNearbyQuery({ ...filters, skip: 0, limit: 20 });
    toast.info('Search results updated');
    setTimeout(() => {
      document.getElementById('listings')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, 100);
  };

  // "Use my location" (M17-B): under a current "Allow" the device position, rounded to ~1 km; a manual area's centre;
  // otherwise the consent dialog — whose answer arrives as a location/consent RESULT_EVENT (below).
  const applyPlace = useCallback((place: Place) => {
    const updatedFilters = { ...filters, latitude: place.lat, longitude: place.lng };
    setFilters(updatedFilters);
    setSearchApplied(true);
    setNearbyQuery({ ...updatedFilters, skip: 0, limit: 20 });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters]);
  const handleUseLocation = () => {
    const manual = manualPlace();
    if (manual) { applyPlace(manual); return; }
    if (!isGranted('discovery')) { requestLocationConsent('discovery'); return; }
    void consentedPosition().then((place) => {
      if (!place) { toast.error('Unable to access your location'); requestLocationConsent('discovery'); return; }
      applyPlace(place);
      void reportSessionGeo(place.lat, place.lng).catch(() => undefined);
    });
  };
  useEffect(() => {
    const onPlace = (e: Event) => applyPlace((e as CustomEvent<Place>).detail);
    window.addEventListener(LOCATION_RESULT, onPlace);
    return () => window.removeEventListener(LOCATION_RESULT, onPlace);
  }, [applyPlace]);

  const handleSortChange = (sort_by: PropertyFilterParams['sort_by'], sort_order: PropertyFilterParams['sort_order']) => {
    const updated = { ...filters, sort_by, sort_order };
    setFilters(updated);
    if (searchApplied) {
      setNearbyQuery({ ...updated, skip: 0, limit: 20 });
    }
  };

  const loadMore = () => {
    if (hasNextPage) {
      fetchNextPage();
      // Parallel: pull the corresponding shorts slice so the shelf and the new
      // property cards appear together (no second network round-trip cost).
      if (hasNextShortsPage) fetchNextShortsPage();
    }
  };

  // Stable handlers: the memoised cards (PropertyCard) re-render only when their own listing changes.
  const handleDismiss = useCallback((property: Property) => {
    dismiss(property.id);
    toast.success("Listing hidden — you won't see this again");
  }, [dismiss, toast]);
  const handleSelect = useCallback((property: Property) => setSelectedPropertyId(property.id), []);

  // The home view. Rendered by BOTH `/` and the `/properties/:id` deep-link route so the
  // property details panel (driven by `selectedPropertyId`) appears OVER the normal home page,
  // matching how a card click opens it — no separate routed page to keep in sync.
  const homeElement = (
            <RouteErrorBoundary>
            <>
              <PageMeta title="Home" description="Find verified spaces, trade with local shops, and move seamlessly across Kenya with Weespas — your spatial platform for listings, commerce, and mobility." />
              <Hero />
              <section className="landing-grid">
                <PropertyGallery
                  selectedPropertyId={activeProperty?.id ?? null}
                  onSelect={(property) => setSelectedPropertyId(property.id)}
                  detailsOpen={selectedPropertyId !== null}
                  userLocation={
                    filters.latitude !== undefined && filters.longitude !== undefined
                      ? { latitude: filters.latitude, longitude: filters.longitude }
                      : undefined
                  }
                />
              </section>
              <div id="listings" className="preview-section">
                <div className="preview-header">
                  <div>
                    <p className="eyebrow">Marketplace Preview</p>
                    <h2>Latest properties near you</h2>
                  </div>
                  {/* Filter relocated here from the landing-grid sidebar: a compact filter-icon
                      trigger that opens a localized popover, replacing the old "N listings
                      available" count (that count already appears in the preview-controls row). */}
                  <SearchPanel
                    filters={filters}
                    onChange={handleFilterChange}
                    onSearch={handleSearch}
                    onUseLocation={handleUseLocation}
                    onAdvancedSearch={() => setAdvancedOpen(true)}
                  />
                </div>
                <div className="preview-controls">
                  <SortControls
                    sortBy={filters.sort_by ?? 'created_at'}
                    sortOrder={filters.sort_order ?? 'desc'}
                    onChange={handleSortChange}
                    resultCount={displayProperties.length}
                  />
                  <ContentModeToggle
                    mode={contentMode}
                    onChange={(next) => { setVideoFeedInitialId(null); setContentMode(next); }}
                  />
                  <ViewToggle mode={viewMode} onChange={setViewMode} />
                  <SaveSearchButton filters={filters as unknown as Record<string, unknown>} searchApplied={searchApplied} />
                </div>
                {viewMode === 'list' ? (
                  <>
                    {useInterleavedFeed ? (
                      <div className="interleaved-feed">
                        {filteredPages.map((pageItems, pageIdx) => {
                          if (pageItems.length === 0) return null;
                          // Video first (Owner, 2026-12-20): every page of cards — the first included — is
                          // preceded by its slice of short videos; "Load more" brings the next slice with the
                          // next page of cards.
                          const shelfStart = pageIdx * SHELF_PAGE_SIZE;
                          const shelfShorts = visibleShorts.slice(shelfStart, shelfStart + SHELF_PAGE_SIZE);
                          return (
                            <React.Fragment key={`page-${pageIdx}`}>
                              <ShortsShelf
                                shorts={shelfShorts}
                                isLoading={shortsLoading && shelfShorts.length === 0}
                                isError={shortsError}
                                onSelect={(id) => { setVideoFeedInitialId(id); setContentMode('video'); }}
                                onDismiss={(id) => { dismiss(id); toast.success("Listing hidden — you won't see this again"); }}
                                onSeeAll={() => { setVideoFeedInitialId(null); setContentMode('video'); }}
                                heading={pageIdx === 0 ? 'Watch homes near you' : 'More homes on video'}
                              />
                              <PropertyList
                                properties={pageItems}
                                onSelect={handleSelect}
                                onDismiss={handleDismiss}
                                loading={false}
                                error={null}
                              />
                            </React.Fragment>
                          );
                        })}
                        {/* First-load / error states — only when there are no pages yet. The video shelf holds its
                            place above the card skeletons while both load, so the cards do not jump down. */}
                        {filteredPages.length === 0 && listLoading && shortsLoading && (
                          <ShortsShelf shorts={[]} isLoading isError={false} onSelect={() => undefined} onSeeAll={() => undefined} />
                        )}
                        {filteredPages.length === 0 && (
                          <PropertyList
                            properties={[]}
                            onSelect={handleSelect}
                            onDismiss={handleDismiss}
                            loading={listLoading}
                            error={listError ? userMessage(listError) : null}
                          />
                        )}
                      </div>
                    ) : (
                      <PropertyList
                        properties={displayProperties}
                        onSelect={handleSelect}
                        onDismiss={handleDismiss}
                        loading={listLoading}
                        error={listError ? userMessage(listError) : null}
                      />
                    )}
                    {hasNextPage && (
                      <div className="load-more-wrap">
                        <button type="button" className="secondary-button" onClick={loadMore} disabled={isFetchingNextPage}>
                          {isFetchingNextPage ? 'Loading more...' : 'Load more'}
                        </button>
                      </div>
                    )}
                  </>
                ) : (
                  <Suspense fallback={<RouteLoader />}>
                    <PropertyMap
                      properties={displayProperties}
                      onSelect={(property: Property) => setSelectedPropertyId(property.id)}
                      loading={listLoading}
                      center={filters.latitude && filters.longitude ? [filters.latitude, filters.longitude] : undefined}
                      onGetDirections={async (property: Property) => {
                        const coords = await requestReveal(property.id);
                        if (coords) openDirections(coords);
                      }}
                    />
                  </Suspense>
                )}
              </div>
            </>
            </RouteErrorBoundary>
  );

  return (
    <div className="app">
      <SkipLink />
      <RouteAnnouncer />
      <Navbar />
      <PageTransition>
      <Routes>
        <Route path="/" element={homeElement} />
        {/* Deep-link (verification notification / shared link): render home, then the
            URL→state effect opens the details panel for :id over it. */}
        <Route path="/properties/:id" element={homeElement} />
        <Route path="/favorites" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><FavoritesPage /></Suspense></RouteErrorBoundary>} />
        <Route path="/login" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><LoginPage /></Suspense></RouteErrorBoundary>} />
        <Route path="/register" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><RegisterPage /></Suspense></RouteErrorBoundary>} />
        {/* Signed-in-only pages wait for the stored session to be confirmed by the server
            (SessionGate) before their own guards run — see components/auth/SessionGate.tsx. */}
        <Route path="/profile" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ProfilePage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/stats" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><StatsPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/properties/:propertyId/condition" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><PropertyConditionPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/properties/:propertyId/inspections" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><PropertyInspectionPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/admin" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><AdminPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/staff" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><StaffPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/customer-care" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><CustomerCarePage /></Suspense></RouteErrorBoundary>} />
        <Route path="/agents" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><AgentsPage onOpenProperty={setSelectedPropertyId} /></Suspense></RouteErrorBoundary>} />
        <Route path="/agents/:agentId" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><AgentProfilePage /></Suspense></RouteErrorBoundary>} />
        {/* Commerce buyer feed (FE-1). The :sellerId variant deep-links a storefront panel open. */}
        <Route path="/trade" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><TradePage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sell" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><SellerConsolePage /></Suspense></SessionGate></RouteErrorBoundary>} />
        {/* Staff and roles (M8 / WP-C8): the member's own roles + invitations; the Owner's management of
            one business; one shop's approvals + the caller's permissions. These routes authorise nothing:
            each page asks the commerce backend and shows its refusal to a person with no role there. */}
        <Route path="/trade/sell/team" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><TeamPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sell/team/businesses/:businessId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><BusinessTeamPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sell/team/shops/:shopId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ShopTeamPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        {/* Core shop operations (M9 / WP-C9). Like the team routes these authorise nothing: the seller pages ask
            the commerce backend for the caller's permissions in that shop / business and show its refusal; the
            customer pages use only the public item shapes and the caller's own basket and orders. */}
        <Route path="/trade/sell/shops/:shopId/floor" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ShopFloorConsolePage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sell/shops/:shopId/:tab?" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ShopOperationsPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sell/businesses/:businessId/suppliers" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><SuppliersPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        {/* The former basket page: resolves to the shop's ONE storefront (/shop/…?branch=<shop id>). */}
        <Route path="/trade/shops/:shopId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ShopByIdRedirect /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/discover" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><DiscoverPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/privacy" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><PrivacyNoticePage /></Suspense></RouteErrorBoundary>} />
        <Route path="/account/phone-visibility" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><PhoneVisibilityPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/orders" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><MyShopOrdersPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/reviews/moderation" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><ReviewModerationPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/orders/:orderId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><MyShopOrdersPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/trade/sellers/:sellerId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><TradePage /></Suspense></SessionGate></RouteErrorBoundary>} />
        {/* WeesStock investor market (§F4) — discovery/analytics only, consent-gated. */}
        <Route path="/markets" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><MarketsPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        <Route path="/markets/:sellerId" element={<RouteErrorBoundary><SessionGate fallback={<RouteLoader />}><Suspense fallback={<RouteLoader />}><MarketDetailPage /></Suspense></SessionGate></RouteErrorBoundary>} />
        {/* §8 shop URL — ONE route, one component. The :key param carries either "@<handle>"
            (canonical shareable URL) or a bare sellerId (legacy fallback). ShopPage inspects the
            "@" prefix to pick the entry, and if a sellerId resolves to a shop with a handle it
            Navigates replace to /shop/@<handle> (frontend-only canonical redirect). */}
        <Route path="/shop/:key" element={<RouteErrorBoundary><Suspense fallback={<RouteLoader />}><ShopPage /></Suspense></RouteErrorBoundary>} />
        {/* Unknown URL (typo, stale/deleted link) → home, never a blank page. */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </PageTransition>
      {contentMode === 'video' && (
        <Suspense fallback={null}>
          <VerticalVideoFeed
            token={token}
            onSelect={(id) => setSelectedPropertyId(id)}
            onDismiss={(id) => { dismiss(id); toast.success("Listing hidden — you won't see this again"); }}
            isDismissed={isDismissed}
            onExit={() => { setContentMode('image'); setVideoFeedInitialId(null); }}
            initialShortId={videoFeedInitialId}
          />
        </Suspense>
      )}
      {/* PropertyDetails is rendered AFTER VerticalVideoFeed so that — when both are
          mounted (user clicked Details from inside the video feed) — the details panel
          stacks above the feed. Both use --z-modal, so DOM order is the tiebreaker. */}
      {selectedPropertyId && activeProperty?.id === selectedPropertyId && (
        <Suspense fallback={null}>
          <PropertyDetails
            property={activeProperty}
            onClose={closeDetails}
          />
        </Suspense>
      )}
      {advancedOpen && (
        <Suspense fallback={null}>
          <AdvancedSearchModal
            isOpen
            onClose={() => setAdvancedOpen(false)}
            filters={filters}
            onApply={(advFilters) => {
              handleFilterChange(advFilters);
              handleSearch();
            }}
          />
        </Suspense>
      )}
      {/* One site footer everywhere (Owner, 2026-12-20); the business workspace keeps its slim footer. */}
      {workspaceSurface ? <AppFooter /> : <Footer />}
      <MemoBar placement="everywhere" />
      {/* Contact visibility (2026-12-22): on the customer's Trade surfaces, a signed-in person who followed shops
          before the rule is asked once per session to decide (nothing is visible until they do). Not on the business
          workspace, and not on the page that already lists the same choices. */}
      {token && tradeCustomerSurface && <Suspense fallback={null}><PhoneVisibilityPrompt /></Suspense>}
      {token && <DeferredFloatingCart />}
      <MobileBottomNav
        favoriteCount={favoriteCount}
        viewMode={viewMode}
        onMapToggle={() => {
          setViewMode((prev) => (prev === 'map' ? 'list' : 'map'));
          setTimeout(() => {
            document.getElementById('listings')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }, 100);
        }}
      />
    </div>
  );
};

// M17-A2: the language provider reads the signed-in token (the account's chosen language follows the person).
const I18nFromAuth: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { token } = useAuth();
  return <I18nProvider token={token}>{children}</I18nProvider>;
};

const App: React.FC = () => {
  return (
    <ThemeProvider>
      <Router>
        <ScrollToTop />
        <AuthProvider>
          <I18nFromAuth>
          <ToastProvider>
            <RevealProvider>
              <ShopFloorProvider>
                <MemoHostProvider>
                  <AppContent />
                </MemoHostProvider>
                <Suspense fallback={null}><ShopFloorChatWindow /></Suspense>
              </ShopFloorProvider>
              <ToastContainer />
              <SoftGate />
            </RevealProvider>
            <LocationConsentDialog />
          </ToastProvider>
          </I18nFromAuth>
        </AuthProvider>
      </Router>
    </ThemeProvider>
  );
};

export default App;
