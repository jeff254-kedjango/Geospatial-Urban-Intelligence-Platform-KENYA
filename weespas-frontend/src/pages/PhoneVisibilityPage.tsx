// PhoneVisibilityPage (/account/phone-visibility) — "Who can see my number" (Owner direction of 2026-12-22).
//
// ONE place that says exactly which shops can see the signed-in person's phone number NOW, and lets them withdraw
// each: unsubscribe, or block the shop. It also holds the subscriptions that predate the rule (nothing is visible
// until the person decides) and the shops the person blocked (unblocking does NOT make the number visible again —
// that needs a new subscription and its notice).
//
// The lists are the server's: Commerce's record of the subscriptions and their accepted notices, reconciled on every
// read with Weespas, where the number lives. Nothing here is optimistic — a row moves only after the server answered.
import React, { useState } from 'react';
import { Link } from 'react-router';
import { contactVisibilityErrorText, type VisibilityShop } from '../api/contactVisibility';
import type { CommerceSession } from '../api/commerce';
import {
  useBlockShop, useBlockedShops, useMyPhoneVisibility, useSetShopFollow, useUnblockShop,
} from '../hooks/useContactVisibility';
import { useShopProfile } from '../hooks/useShopProfile';
import TeamShell from '../components/trade/seller/team/TeamShell';
import { formatWhen } from '../components/trade/seller/team/teamText';
import { shopBasketPath } from '../components/trade/ops/opsPaths';
import { DevBadge, SfDialog } from '../components/shopfloor/ui';
import Icon from '../components/ui/Icon';
import RadarLoader from '../components/ui/RadarLoader';
import '../components/shopfloor/shopfloor.css';
import '../components/trade/follow/follow.css';

export const PHONE_VISIBILITY_PATH = '/account/phone-visibility';

const Nav: React.FC = () => (
  <nav className="team-nav" aria-label="Account">
    <Link to="/profile" className="seller-btn seller-btn--ghost">My profile</Link>
    <Link to="/trade" className="seller-btn seller-btn--ghost">Back to Trade</Link>
  </nav>
);

const ShopName: React.FC<{ shop: VisibilityShop }> = ({ shop }) => (
  <p className="pv-item__name">
    <Link to={shopBasketPath(shop.shop_id)} data-testid="pv-shop-link">{shop.name}</Link>
    <DevBadge development={shop.development_data} />
  </p>
);

/** A blocked shop: its published name comes from its public profile (the block itself holds an id only). */
const BlockedRow: React.FC<{ session: CommerceSession; shopId: string; since: string | null; busy: boolean; onUnblock: () => void }> = ({
  session, shopId, since, busy, onUnblock,
}) => {
  const profile = useShopProfile(session, shopId, true);
  const name = profile.data?.name ?? (profile.isLoading ? 'Loading…' : 'A shop');
  return (
    <li className="pv-item" data-testid="pv-blocked" data-shop-id={shopId}>
      <div>
        <p className="pv-item__name">{name}</p>
        <p className="pv-item__meta">Blocked{since ? ` ${formatWhen(since)}` : ''} · cannot see your number, message you or be subscribed to</p>
      </div>
      <div className="pv-item__actions">
        <button type="button" className="sf-btn" disabled={busy} onClick={onUnblock} data-testid="pv-unblock"
                aria-label={`Unblock ${name}`}>Unblock</button>
      </div>
    </li>
  );
};

const Content: React.FC<{ session: CommerceSession }> = ({ session }) => {
  const mine = useMyPhoneVisibility(session);
  const blocked = useBlockedShops();
  const follow = useSetShopFollow(session);
  const block = useBlockShop(session);
  const unblock = useUnblockShop();
  const [confirmBlock, setConfirmBlock] = useState<VisibilityShop | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const busy = follow.isPending || block.isPending || unblock.isPending;

  const unsubscribe = (shop: VisibilityShop) => {
    setMessage(null);
    follow.mutate({ shopId: shop.shop_id, follow: false }, {
      onSuccess: () => setMessage({ ok: true, text: `You unsubscribed from ${shop.name}. It can no longer see your phone number.` }),
      onError: (err) => setMessage({ ok: false, text: contactVisibilityErrorText(err) }),
    });
  };
  const keep = (shop: VisibilityShop) => {
    if (!mine.data) return;
    setMessage(null);
    follow.mutate({ shopId: shop.shop_id, follow: true, noticeVersion: mine.data.notice.version, source: 'existing' }, {
      onSuccess: () => setMessage({ ok: true, text: `You keep following ${shop.name}. It can now see your phone number.` }),
      onError: (err) => setMessage({ ok: false, text: contactVisibilityErrorText(err) }),
    });
  };
  const doBlock = (shop: VisibilityShop) => {
    setConfirmBlock(null);
    setMessage(null);
    block.mutate({ shopId: shop.shop_id }, {
      onSuccess: () => setMessage({ ok: true, text: `You blocked ${shop.name}. It can no longer see your phone number or contact you.` }),
      onError: (err) => setMessage({ ok: false, text: contactVisibilityErrorText(err) }),
    });
  };
  const doUnblock = (shopId: string) => {
    setMessage(null);
    unblock.mutate({ shopId }, {
      onSuccess: () => setMessage({ ok: true, text: 'Unblocked. The shop still cannot see your phone number unless you subscribe to it again.' }),
      onError: (err) => setMessage({ ok: false, text: contactVisibilityErrorText(err) }),
    });
  };

  if (mine.isLoading) return <p className="pv-state" role="status"><RadarLoader size="sm" decorative inline />Checking who can see your number…</p>;
  if (mine.isError || !mine.data) {
    return <p className="pv-error" role="alert" data-testid="pv-load-error">We could not check who can see your number. Please try again.</p>;
  }
  const { visible, pending, undecided, notice, verified } = mine.data;
  const blocks = blocked.data ?? [];

  return (
    <div className="pv-page" data-testid="phone-visibility-page">
      <p className="pv-page__lead" data-testid="pv-lead">
        A shop you <strong>subscribe to</strong> can see your full phone number, together with your name. A shop you only
        buy from sees your name and a partly hidden number on the order. You can withdraw a shop’s view of your number at
        any time: unsubscribe from it, or block it.
      </p>
      {!verified && (
        <p className="pv-error" role="alert" data-testid="pv-unverified">
          We could not confirm this list just now. It shows what was recorded last; please reload in a moment.
        </p>
      )}
      <div aria-live="polite">
        {message && <p className={message.ok ? 'pv-ok' : 'pv-error'} role={message.ok ? 'status' : 'alert'} data-testid="pv-message">{message.text}</p>}
      </div>

      <section className="pv-section" aria-labelledby="pv-visible-h" data-testid="pv-visible-section">
        <h2 id="pv-visible-h" className="pv-section__title">Can see your phone number now ({visible.length})</h2>
        {visible.length === 0 ? (
          <p className="pv-state" data-testid="pv-visible-empty">No shop can see your full phone number.</p>
        ) : (
          <ul className="pv-list">
            {visible.map((shop) => (
              <li key={shop.shop_id} className="pv-item" data-testid="pv-visible" data-shop-id={shop.shop_id}>
                <div>
                  <ShopName shop={shop} />
                  <p className="pv-item__meta">
                    Subscribed{shop.subscribed_at ? ` ${formatWhen(shop.subscribed_at)}` : ''}
                    {shop.notice_accepted_at ? ` · you agreed ${formatWhen(shop.notice_accepted_at)}` : ''}
                  </p>
                </div>
                <div className="pv-item__actions">
                  <button type="button" className="sf-btn" disabled={busy} onClick={() => unsubscribe(shop)} data-testid="pv-unsubscribe"
                          aria-label={`Unsubscribe from ${shop.name}`}>Unsubscribe</button>
                  <button type="button" className="sf-btn sf-btn--danger" disabled={busy} onClick={() => setConfirmBlock(shop)} data-testid="pv-block"
                          aria-label={`Block ${shop.name}`}>Block</button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {undecided.length > 0 && (
        <section className="pv-section" aria-labelledby="pv-undecided-h" data-testid="pv-undecided-section">
          <h2 id="pv-undecided-h" className="pv-section__title">{notice.existing.title} ({undecided.length})</h2>
          {notice.existing.body.map((line) => <p key={line} className="pv-section__note">{line}</p>)}
          <ul className="pv-list">
            {undecided.map((shop) => (
              <li key={shop.shop_id} className="pv-item" data-testid="pv-undecided" data-shop-id={shop.shop_id}>
                <div>
                  <ShopName shop={shop} />
                  <p className="pv-item__meta">Followed{shop.subscribed_at ? ` ${formatWhen(shop.subscribed_at)}` : ''} · cannot see your number</p>
                </div>
                <div className="pv-item__actions">
                  <button type="button" className="sf-btn sf-btn--primary" disabled={busy} onClick={() => keep(shop)} data-testid="pv-keep"
                          aria-label={`${notice.existing.keep_label}: ${shop.name}`}>{notice.existing.keep_label}</button>
                  <button type="button" className="sf-btn" disabled={busy} onClick={() => unsubscribe(shop)} data-testid="pv-unfollow"
                          aria-label={`${notice.existing.unfollow_label} ${shop.name}`}>{notice.existing.unfollow_label}</button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {pending.length > 0 && (
        <section className="pv-section" aria-labelledby="pv-pending-h" data-testid="pv-pending-section">
          <h2 id="pv-pending-h" className="pv-section__title">Being confirmed ({pending.length})</h2>
          <p className="pv-section__note">You agreed to share your number with these shops. They cannot see it until it is confirmed and you have been notified.</p>
          <ul className="pv-list">
            {pending.map((shop) => (
              <li key={shop.shop_id} className="pv-item" data-testid="pv-pending" data-shop-id={shop.shop_id}>
                <div><ShopName shop={shop} /><p className="pv-item__meta">Cannot see your number yet</p></div>
                <div className="pv-item__actions">
                  <button type="button" className="sf-btn" disabled={busy} onClick={() => unsubscribe(shop)} data-testid="pv-unsubscribe"
                          aria-label={`Unsubscribe from ${shop.name}`}>Unsubscribe</button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {blocks.length > 0 && (
        <section className="pv-section" aria-labelledby="pv-blocked-h" data-testid="pv-blocked-section">
          <h2 id="pv-blocked-h" className="pv-section__title">Shops you blocked ({blocks.length})</h2>
          <ul className="pv-list">
            {blocks.map((b) => (
              <BlockedRow key={b.shop_id} session={session} shopId={b.shop_id} since={b.since} busy={busy} onUnblock={() => doUnblock(b.shop_id)} />
            ))}
          </ul>
        </section>
      )}

      <section className="pv-section" aria-labelledby="pv-orders-h">
        <h2 id="pv-orders-h" className="pv-section__title">Shops you bought from</h2>
        <p className="pv-section__note" data-testid="pv-orders-note">
          A shop you placed an order with sees your name and a partly hidden phone number on that order — never the full
          number. <Link to="/trade/orders">My orders</Link>
        </p>
      </section>

      {confirmBlock && (
        <SfDialog testId="pv-block-dialog" title={`Block ${confirmBlock.name}?`} onCancel={() => setConfirmBlock(null)} badge={<Icon name="lock" size={24} />}>
          <p className="sf-dialog__text">
            {confirmBlock.name} will no longer see your phone number, and cannot message or prompt you. You will be
            unsubscribed. You can unblock it here later; it will not see your number again unless you subscribe again.
          </p>
          <div className="sf-dialog__actions">
            <button type="button" className="sf-btn" onClick={() => setConfirmBlock(null)} data-testid="pv-block-cancel">Cancel</button>
            <button type="button" className="sf-btn sf-btn--danger" onClick={() => doBlock(confirmBlock)} data-testid="pv-block-confirm">Block shop</button>
          </div>
        </SfDialog>
      )}
    </div>
  );
};

const PhoneVisibilityPage: React.FC = () => (
  <TeamShell title="Who can see my number" eyebrow="Privacy" nav={<Nav />} gateNext="account/phone-visibility"
             gateText="Sign in to see which shops can see your phone number.">
    {(session) => <Content session={session} />}
  </TeamShell>
);

export default PhoneVisibilityPage;
