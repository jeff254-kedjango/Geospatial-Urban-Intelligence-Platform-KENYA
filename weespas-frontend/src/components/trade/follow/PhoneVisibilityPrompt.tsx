// The ONE-TIME prompt for subscriptions that predate the rule (Owner direction of 2026-12-22). Someone who followed
// shops before subscribing meant "the shop sees my number" never saw the notice — so those shops see NOTHING until
// the person decides, shop by shop: "Keep following — they can see my number" or "Unfollow". Until then the prompt
// comes back once per browser session ("Decide later"); the same list is always on "Who can see my number".
//
// Mounted on the Trade surfaces only (App.tsx): it asks Commerce for the caller's list once, and renders nothing
// unless there is something to decide. A modal with the shop floor's dialog semantics (focus in, Tab stays, Escape
// = decide later; nothing is changed by closing it).
import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router';
import { contactVisibilityErrorText, type VisibilityShop } from '../../../api/contactVisibility';
import { useCommerceSession } from '../../../hooks/useCommerceSession';
import { useMyPhoneVisibility, useSetShopFollow } from '../../../hooks/useContactVisibility';
import { DevBadge, SfDialog } from '../../shopfloor/ui';
import Icon from '../../ui/Icon';
import '../../shopfloor/shopfloor.css';
import './follow.css';

const LATER_KEY = 'pe:phone-visibility-prompt:later';

const later = (): boolean => {
  try { return sessionStorage.getItem(LATER_KEY) === '1'; } catch { return false; }
};

const PhoneVisibilityPrompt: React.FC = () => {
  const { session } = useCommerceSession();
  const [dismissed, setDismissed] = useState(later);
  const mine = useMyPhoneVisibility(session, !dismissed);
  const follow = useSetShopFollow(session);
  const [error, setError] = useState<string | null>(null);
  const [decided, setDecided] = useState(0);
  const undecided = mine.data?.undecided ?? [];

  // every shop decided in this sitting: the prompt closes by itself
  useEffect(() => {
    if (decided > 0 && mine.data && undecided.length === 0) setDismissed(true);
  }, [decided, mine.data, undecided.length]);

  if (dismissed || !session || !mine.data || undecided.length === 0) return null;
  const notice = mine.data.notice;

  const decideLater = () => {
    try { sessionStorage.setItem(LATER_KEY, '1'); } catch { /* private mode: the prompt returns on the next load */ }
    setDismissed(true);
  };
  const decide = (shop: VisibilityShop, keep: boolean) => {
    setError(null);
    follow.mutate(
      keep ? { shopId: shop.shop_id, follow: true, noticeVersion: notice.version, source: 'existing' } : { shopId: shop.shop_id, follow: false },
      { onSuccess: () => setDecided((n) => n + 1), onError: (err) => setError(contactVisibilityErrorText(err)) },
    );
  };

  return createPortal(
    <div className="pv-layer" data-testid="phone-visibility-prompt-layer">
      <SfDialog testId="phone-visibility-prompt" title={notice.existing.title} onCancel={decideLater} badge={<Icon name="phone" size={24} />}>
        {notice.existing.body.map((line) => <p key={line} className="sf-dialog__text">{line}</p>)}
        <ul className="pv-prompt__list" aria-label="Shops you follow">
          {undecided.map((shop) => (
            <li key={shop.shop_id} className="pv-prompt__item" data-testid="pv-prompt-shop" data-shop-id={shop.shop_id}>
              <p className="pv-prompt__name">{shop.name}<DevBadge development={shop.development_data} /></p>
              <div className="pv-prompt__actions">
                <button type="button" className="sf-btn sf-btn--small" disabled={follow.isPending} onClick={() => decide(shop, false)}
                        data-testid="pv-prompt-unfollow" aria-label={`${notice.existing.unfollow_label} ${shop.name}`}>
                  {notice.existing.unfollow_label}
                </button>
                <button type="button" className="sf-btn sf-btn--small sf-btn--primary" disabled={follow.isPending} onClick={() => decide(shop, true)}
                        data-testid="pv-prompt-keep" aria-label={`${notice.existing.keep_label}: ${shop.name}`}>
                  {notice.existing.keep_label}
                </button>
              </div>
            </li>
          ))}
        </ul>
        {error ? <p className="sf-dialog__error" role="alert" data-testid="pv-prompt-error">{error}</p> : null}
        <p className="sf-dialog__text">
          Until you choose, none of these shops can see your number. You can also decide under{' '}
          <Link to={notice.manage_path} onClick={decideLater} data-testid="pv-prompt-manage">Who can see my number</Link>.
        </p>
        <div className="sf-dialog__actions">
          <button type="button" className="sf-btn" onClick={decideLater} data-testid="pv-prompt-later">Decide later</button>
        </div>
      </SfDialog>
    </div>,
    document.body,
  );
};

export default PhoneVisibilityPrompt;
