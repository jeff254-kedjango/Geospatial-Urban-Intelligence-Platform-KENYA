// Storefront — THE shop page (§8): the one place a customer visits a shop, sees its whole catalogue, fills a
// basket and places the order. Mounted by ShopPage under /shop/:key (canonical /shop/@<handle>, or a bare
// sellerId); the former separate basket page (/trade/shops/:shopId) now redirects here.
//
//   1. Hero — the Owner's advert space (images and / or videos, cross-faded; StorefrontHero) with the shop's
//      identity laid over it: logo, name, category, rating, followers, open-now, Follow and Chat.
//   2. About + Visit — the shop's description, and a "Visit" card: the branch picker (a dropdown listing every
//      branch with its distance from the viewer, open / closed now and "View on map"; BranchPicker) and the
//      opening hours as a living card (StorefrontHours). The basket is per shop (branch).
//   3. Shop — the published items of the chosen shop with search, category chips, inline add / steppers, and
//      the "Your order" panel holding the whole checkout (ShopOrdering). Reviews sit in the second tab.
//
// §8.4 still holds: the storefront is a catalogue — no likes, comments or shares on this surface.
//
// Entry: exactly ONE of `sellerId` or `handle`. Both resolve to the SAME PublicStorefront DTO via distinct
// hooks; the other hook is disabled. The shop profile (banner, hero media, category, followers) is read once
// the storefront has named its shops.
import React, { Suspense, lazy, memo, useCallback, useState } from 'react';
import { Link } from 'react-router';
import { useShopProfile } from '../../hooks/useShopProfile';
import { useFollowWithNotice } from './follow/useFollowWithNotice';
import './follow/follow.css';
import useSuccessFeedback from '../../hooks/useSuccessFeedback';
import { useStorefront, useStorefrontByHandle } from '../../hooks/useStorefront';
import { useSellerReviews } from '../../hooks/useSellerReviews';
import { useReportReview } from '../../hooks/useReviewModeration';
import type { ReportReason } from '../../api/reviewModeration';
import { useShopHeartbeat } from '../../hooks/useShopHeartbeat';
import { useShopFloorPresence } from '../../hooks/useShopFloorPresence';
import { usePublicHours } from '../../hooks/useShopOperations';
import ShopFloorLauncher from '../shopfloor/ShopFloorLauncher';
import { CATEGORY_META, CATEGORY_NEUTRAL_VAR } from '../../utils/categories';
import ShopAvatar from './ShopAvatar';
import StorefrontHero from './storefront/StorefrontHero';
import { heroSlidesOf } from './storefront/heroSlides';
import ShopOrdering from './storefront/ShopOrdering';
import StorefrontHours, { HoursSkeleton } from './storefront/StorefrontHours';
import BranchPicker, { type BranchSummary } from './storefront/BranchPicker';
import { orderedShops } from './storefront/orderedShops';
import { OpsRefusal } from './ops/OpsRefusal';
import type { CommerceSession, PublicStorefront, ReviewOut, ShopProfile } from '../../api/commerce';
import type { OpeningStatus } from '../../api/shopOperations';
import RadarLoader from '../ui/RadarLoader';
import Icon from '../ui/Icon';
import './Storefront.css';
import './storefront/storefront.css';
import '../moderation/moderation.css';

type Tab = 'shop' | 'reviews';

// M13 / WP-C13 (AC-C13-2): the report dialog is code-split — a storefront visit loads it only when someone reports.
const ReviewReportDialog = lazy(() => import('../moderation/ReviewReportDialog'));

// Discriminated input — TypeScript refuses a call that passes both or neither.
type StorefrontKey =
  | { sellerId: string; handle?: never }
  | { sellerId?: never; handle: string };

export interface StorefrontProps {
  session: CommerceSession | null;
  /** Which URL family the caller has — sellerId (legacy /shop/<sellerId>) or handle (canonical /shop/@<handle>). */
  entry: StorefrontKey;
  /** The shop (branch) to show, from the URL (`?branch=`); unknown or absent → the first shop. */
  branchId?: string | null;
  /** Asked when the customer picks another branch (the page keeps it in the URL). */
  onBranchChange?: (shopId: string) => void;
  /** Forwarded into the shop heartbeat so the seller's Viewing Card can say what is being looked at. */
  viewingListingId?: string | null;
  /** True while there is no Commerce session YET — the Weespas sign-in is being restored or the Commerce token is
   *  being minted. The page shows its skeleton, never "couldn't load" or the sign-in invitation, until it settles. */
  sessionPending?: boolean;
}

const OpenPill: React.FC<{ status: OpeningStatus | undefined }> = ({ status }) => {
  if (!status) return null;
  const label = status.state === 'open' ? 'Open now' : status.state === 'closed' ? 'Closed now' : 'Hours not set';
  return <span className={`st-pill st-pill--${status.state}`} data-testid="storefront-open">{label}</span>;
};

/** The branches the picker lists: the storefront's shops, plus the page's shop when the list does not carry it
 *  (a branch with nothing on sale yet — no point is known for it, so it has no distance and no map). */
function branchesOf(storefront: PublicStorefront, shopId: string | null, shopName: string): BranchSummary[] {
  const listed = orderedShops(storefront).map(({ shop }) => ({ id: shop.id, name: shop.name, lat: shop.lat, lng: shop.lng }));
  if (shopId && !listed.some((b) => b.id === shopId)) listed.unshift({ id: shopId, name: shopName, lat: Number.NaN, lng: Number.NaN });
  return listed;
}

// ─────────── identity (laid over the hero) ───────────
const Identity: React.FC<{
  storefront: PublicStorefront;
  shopName: string;
  profile: ShopProfile | undefined;
  status: OpeningStatus | undefined;
  canFollow: boolean;
  onToggleFollow: () => void;
  followPending: boolean;
  followConfirmed: boolean;
  followError: string | null;
  chat: React.ReactNode;
}> = ({ storefront, shopName, profile, status, canFollow, onToggleFollow, followPending, followConfirmed, followError, chat }) => {
  const meta = profile?.category ? CATEGORY_META[profile.category] : undefined;
  const followerCount = profile?.follower_count ?? 0;
  const following = profile?.following === true;
  const ratingLabel = storefront.rating != null
    ? `${storefront.rating.toFixed(1)} · ${storefront.review_count} review${storefront.review_count === 1 ? '' : 's'}`
    : 'No ratings yet';
  return (
    <header className="st-identity" data-testid="storefront-header">
      <ShopAvatar url={profile?.avatar_url ?? null} name={shopName} className="st-identity__avatar" />
      <div className="st-identity__text">
        <div className="st-identity__tags">
          {meta && (
            <span className="st-pill st-pill--category" style={{ ['--st-cat' as string]: `var(${meta.colorVar})` }} data-testid="storefront-category">
              {meta.label}
            </span>
          )}
          <OpenPill status={status} />
        </div>
        <h1 className="st-identity__name" data-testid="storefront-name">{shopName}</h1>
        <p className="st-identity__meta">
          <span data-testid="storefront-rating"><span aria-hidden="true">★ </span>{ratingLabel}</span>
          <span aria-hidden="true"> · </span>
          <span data-testid="storefront-followers">{followerCount} follower{followerCount === 1 ? '' : 's'}</span>
        </p>
        {/* Contact visibility (2026-12-22): what following means for the viewer's phone number, said where the button is. */}
        {canFollow && profile && following ? (
          <p className="pv-hint pv-hint--on-hero st-identity__phone" role="status" data-testid="storefront-phone-visibility"
             data-state={profile.phone_visibility ?? 'none'}>
            {profile.phone_visibility === 'visible' && 'This shop can see your phone number. '}
            {profile.phone_visibility === 'pending-notification' && 'This shop cannot see your phone number yet — it is being confirmed. '}
            {profile.phone_visibility === 'needs-notice' && 'This shop cannot see your phone number: you followed it before that was possible. '}
            <Link to="/account/phone-visibility" data-testid="storefront-phone-visibility-manage">Who can see my number</Link>
          </p>
        ) : null}
        {followError ? <p className="pv-hint pv-hint--on-hero" role="alert" data-testid="storefront-follow-error">{followError}</p> : null}
      </div>
      <div className={`st-identity__actions${canFollow ? ' st-identity__actions--reserve' : ''}`}>
        {/* Follow only with a profile and a session: an anonymous viewer gets no dead button. */}
        {canFollow && !profile ? (
          // the profile (follow state) is still on its way: the button's place is held, so Chat does not jump
          <span className="st-follow st-follow--reserve" aria-hidden="true" data-testid="storefront-follow-reserve">Follow</span>
        ) : null}
        {canFollow && profile ? (
          <button
            type="button"
            className={`st-follow${following ? ' st-follow--on' : ''}`}
            onClick={onToggleFollow}
            disabled={followPending}
            aria-pressed={following}
            aria-busy={followPending || undefined}
            data-feedback={followConfirmed ? 'success' : undefined}
            data-testid="storefront-follow"
          >
            {following ? 'Following' : 'Follow'}
          </button>
        ) : null}
        {chat}
      </div>
    </header>
  );
};

// ─────────── reviews ───────────
const ReviewsTab: React.FC<{ session: CommerceSession | null; sellerId: string }> = ({ session, sellerId }) => {
  const q = useSellerReviews(session, sellerId);
  const report = useReportReview(session, sellerId);
  const [reporting, setReporting] = useState<string | null>(null);
  const onReport = useCallback((id: string) => setReporting(id), []);
  const close = useCallback(() => setReporting(null), []);
  const { mutateAsync } = report;
  const submit = useCallback(
    (reason: ReportReason, note: string) => mutateAsync({ reviewId: reporting as string, reason, note }),
    [mutateAsync, reporting],
  );
  if (q.isLoading) {
    return <div className="st-state" data-testid="storefront-reviews-loading"><RadarLoader size="sm" decorative inline />Loading reviews…</div>;
  }
  if (q.isError) return <div className="st-state" data-testid="storefront-reviews-error"><p>Couldn't load reviews.</p></div>;
  if (q.items.length === 0) return <div className="st-state" data-testid="storefront-reviews-empty"><p>No reviews yet.</p></div>;
  return (
    <div className="st-reviews" data-testid="storefront-reviews">
      <ul className="st-reviews__list">
        {q.items.map((r) => <ReviewRow key={r.id} review={r} onReport={session ? onReport : undefined} />)}
      </ul>
      {q.hasNextPage ? (
        <button type="button" className="st-btn st-btn--ghost" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()} data-testid="storefront-reviews-more">
          {q.isFetchingNextPage ? 'Loading…' : 'Load more'}
        </button>
      ) : null}
      {reporting ? (
        <Suspense fallback={null}>
          <ReviewReportDialog onSubmit={submit} onClose={close} />
        </Suspense>
      ) : null}
    </div>
  );
};

const ReviewRow = memo(function ReviewRow({ review, onReport }: { review: ReviewOut; onReport?: (id: string) => void }) {
  const stars = '★★★★★'.slice(0, review.rating) + '☆☆☆☆☆'.slice(0, 5 - review.rating);
  return (
    <li className="st-review" data-testid="storefront-review" data-review-id={review.id}>
      <div className="st-review__head">
        <span className="st-review__stars" aria-label={`${review.rating} out of 5`}>{stars}</span>
        <span className="st-review__date">{new Date(review.created_at).toLocaleDateString()}</span>
      </div>
      {/* AC-C13-1: verified and unverified reviews are always told apart (unverified ones are not created today —
          OD-38 open; a review the API does not mark verified is labelled as such, never shown as verified) */}
      <span className={`st-review__basis${review.verified ? ' st-review__basis--verified' : ''}`} data-testid="review-basis">
        {review.verified ? '✓ Verified purchase' : 'Not a verified purchase'}
      </span>
      {review.body ? <p className="st-review__body">{review.body}</p> : null}
      {/* AC-C13-2: a reported review stays shown, marked, until a moderator decides (OD-38 safe default) */}
      {review.under_review || onReport ? (
        <div className="st-review__moderation">
          {review.under_review ? (
            <span className="mod-chip mod-chip--review" data-testid="review-under-review">Under review</span>
          ) : <span />}
          {onReport ? (
            <button type="button" className="st-btn st-btn--ghost st-review__report" onClick={() => onReport(review.id)}
                    aria-label="Report this review" data-testid="review-report">
              Report
            </button>
          ) : null}
        </div>
      ) : null}
    </li>
  );
});

const Loading: React.FC = () => (
  <section className="storefront" aria-busy="true" data-testid="storefront-loading">
    <div className="st-skeleton st-skeleton--hero" />
    <div className="st-skeleton-row">
      {[0, 1, 2, 3].map((i) => <div key={i} className="st-skeleton st-skeleton--card" />)}
    </div>
  </section>
);

/** The Visit card's hours when the service did not answer: said plainly, with a way to ask again (one request per
 *  press — the hook retries a fault once and never loops). */
const HoursError: React.FC<{ onRetry: () => void; retrying: boolean }> = ({ onRetry, retrying }) => (
  <div className="st-hours st-hours--error" role="alert" data-testid="shop-hours-error">
    <p className="st-hours__error"><Icon name="clock" size={16} /> The opening hours could not be loaded.</p>
    <button type="button" className="st-btn st-btn--ghost st-hours__retry" onClick={onRetry} disabled={retrying} aria-busy={retrying || undefined}>
      {retrying ? 'Trying…' : 'Try again'}
    </button>
  </div>
);

const Storefront: React.FC<StorefrontProps> = ({ session, entry, branchId = null, onBranchChange, viewingListingId = null, sessionPending = false }) => {
  const bySellerId = useStorefront(session, entry.sellerId ?? null);
  const byHandle = useStorefrontByHandle(session, entry.handle ?? null);
  const query = entry.sellerId != null ? bySellerId : byHandle;
  const shops = orderedShops(query.data);
  // The storefront answer lists only shops that have something on sale; a shop named in the URL (the old basket
  // address, a notification, a branch chip) is still THE shop of this page while its catalogue is empty — its
  // hours, ordering and shop floor are its own. The profile read below confirms it exists.
  // It is accepted only once its own profile says it belongs to THIS seller — a crafted `?branch=` can never put
  // another seller's shop under this storefront's name and rating.
  const listed = shops.find((s) => s.shop.id === branchId);
  const unlisted = !!query.data && !!branchId && !listed;
  const branchProfile = useShopProfile(session, unlisted && branchId ? branchId : '', unlisted);
  const ownBranch = unlisted && branchProfile.data?.seller_id === query.data?.seller_id;
  const current = listed ?? (unlisted && (ownBranch || branchProfile.isLoading) ? undefined : shops[0]);
  const shopId = current?.shop.id ?? (ownBranch ? branchId : null);

  const profile = useShopProfile(session, shopId ?? '', !!shopId);
  const hours = usePublicHours(session, shopId ?? '', !!shopId);
  const canFollow = !!session && !!shopId;
  const followFeedback = useSuccessFeedback();
  // Follow opens the phone-number notice first; only its confirmation subscribes (follow/useFollowWithNotice.tsx).
  const follow = useFollowWithNotice({
    session, shopId: shopId ?? '', following: profile.data?.following === true,
    shopName: profile.data?.name ?? 'this shop', onDone: followFeedback.confirm,
  });
  const onToggleFollow = () => { if (canFollow) follow.press(); };

  // The seller's Viewing Card sees a live visitor while this page is open; a signed-in customer is on the
  // shop's digital floor (WP-C12) for as long as it stays open.
  useShopHeartbeat({ session, shopId, commerceUrl: session?.commerce_url ?? null, viewingListingId });
  useShopFloorPresence(session ? shopId : null);

  const [tab, setTab] = useState<Tab>('shop');

  // No session: still being restored (skeleton), or a visitor who is not signed in (the invitation). The storefront
  // read needs a Commerce session, so without one it never ran — that is not a failure to load.
  if (!session) {
    if (sessionPending) return <Loading />;
    return (
      <section className="storefront" data-testid="storefront-signin-gate">
        <div className="st-state st-state--boxed">
          <p>Sign in to see this shop’s items and order from it.</p>
          <Link to="/login?next=trade" className="st-btn st-btn--primary">Sign in</Link>
        </div>
      </section>
    );
  }

  if (query.isError) {
    return (
      <section className="storefront" data-testid="storefront-error">
        <div className="st-state st-state--boxed"><p>We couldn't load this shop.</p></div>
      </section>
    );
  }

  if (!query.data) return <Loading />;

  const storefront = query.data;
  const shopName = current?.shop.name ?? profile.data?.name ?? storefront.display_name;
  const meta = profile.data?.category ? CATEGORY_META[profile.data.category] : undefined;
  const slides = heroSlidesOf(profile.data, profile.data?.banner_url);
  // the profile and the hours have answered (or failed): the parts whose size they decide can be laid out
  const settled = !profile.isLoading && !hours.isLoading;

  return (
    <section className="storefront" data-testid="storefront">
      <StorefrontHero slides={slides} tint={`var(${meta?.colorVar ?? CATEGORY_NEUTRAL_VAR})`}>
        <Identity
          storefront={storefront}
          shopName={shopName}
          profile={profile.data}
          status={hours.data?.status}
          canFollow={canFollow}
          onToggleFollow={onToggleFollow}
          followPending={follow.pending}
          followConfirmed={followFeedback.active}
          followError={follow.error}
          chat={session ? <ShopFloorLauncher shopId={shopId} className="st-identity__chat" /> : null}
        />
      </StorefrontHero>
      {follow.dialog}

      {/* Nothing below the hero is laid out until what decides its size has answered (round 5, 2026-12-20): the About
          and Visit cards wait for the profile (the bio's length), the tabs and the catalogue for the profile and the
          hours. Each part then appears once, where it stays — no button is pushed down by a card that grew. */}
      {profile.isLoading ? (
        <div className="st-about" aria-hidden="true" data-testid="storefront-about-loading">
          <section className="st-info st-about__card st-about__card--loading">
            <span className="st-ph st-ph--line" /><span className="st-ph st-ph--line" />
          </section>
        </div>
      ) : (
      <div className="st-about">
        {profile.data?.description && (
          <section className="st-info st-about__card" aria-labelledby="st-about-h">
            <h2 id="st-about-h" className="st-info__eyebrow"><Icon name="info" size={14} /> About</h2>
            <p className="st-about__text" data-testid="storefront-description">{profile.data.description}</p>
            {profile.data.contact && <p className="st-about__contact"><Icon name="phone" size={14} /> {profile.data.contact}</p>}
          </section>
        )}
        <section className="st-info st-visit" aria-labelledby="st-visit-h">
          <h2 id="st-visit-h" className="st-info__eyebrow"><Icon name="mapPin" size={14} /> Visit</h2>
          {shopId && (
            <BranchPicker session={session} branches={branchesOf(storefront, shopId, shopName)} currentId={shopId}
                          onSelect={(id) => onBranchChange?.(id)} />
          )}
          {hours.data && <StorefrontHours hours={hours.data} />}
          {hours.isError && !hours.data && <HoursError onRetry={() => { void hours.refetch(); }} retrying={hours.isFetching} />}
          {hours.isLoading && <HoursSkeleton />}
        </section>
      </div>
      )}

      {!settled ? (
        <p className="st-sr" role="status" data-testid="storefront-settling">Loading the shop…</p>
      ) : (
      <>
      <div className="st-bar">
        <div className="st-tabs" role="tablist" aria-label="Storefront sections">
          <button type="button" role="tab" id="storefront-tab-shop" aria-selected={tab === 'shop'} aria-controls="storefront-panel-shop"
                  className="st-tab" onClick={() => setTab('shop')} data-testid="storefront-tab-shop">
            Shop
          </button>
          <button type="button" role="tab" id="storefront-tab-reviews" aria-selected={tab === 'reviews'} aria-controls="storefront-panel-reviews"
                  className="st-tab" onClick={() => setTab('reviews')} data-testid="storefront-tab-reviews">
            Reviews{storefront.review_count ? <span className="st-tab__count">{storefront.review_count}</span> : null}
          </button>
        </div>
      </div>

      {tab === 'shop' ? (
        <div role="tabpanel" id="storefront-panel-shop" aria-labelledby="storefront-tab-shop">
          {!session && <div className="st-state st-state--boxed" data-testid="storefront-signin">Sign in to see this shop’s items and order from it.</div>}
          {session && shopId && hours.isLoading && <p className="st-state" role="status"><RadarLoader size="sm" decorative inline />Loading the shop…</p>}
          {session && shopId && hours.isError && <OpsRefusal error={hours.error} lead="This shop’s items cannot be shown." />}
          {session && shopId && hours.data && <ShopOrdering key={shopId} session={session} shopId={shopId} hours={hours.data} />}
          {session && !shopId && <div className="st-state st-state--boxed" data-testid="storefront-catalogue-empty">This business has no shop open to customers.</div>}
        </div>
      ) : (
        <div role="tabpanel" id="storefront-panel-reviews" aria-labelledby="storefront-tab-reviews">
          <ReviewsTab session={session} sellerId={storefront.seller_id} />
        </div>
      )}
      </>
      )}
    </section>
  );
};

export default Storefront;
