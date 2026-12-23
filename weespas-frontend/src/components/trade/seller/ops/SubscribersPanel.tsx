// SubscribersPanel — the people who SUBSCRIBE to this shop and share their phone number with it (Owner direction of
// 2026-12-22). A person who subscribes is told, before the subscription takes effect, that the shop will see their
// number, and can withdraw it at any time by unsubscribing or blocking the shop.
//
//   * Only a member the service allows `customers.phone.read` (Owner, Manager; Staff: default deny) is offered the
//     list; for anybody else the tab says so and requests nothing. The service authorises every read again and
//     records who was served whose number.
//   * Subscribers whose number the shop may NOT see (they followed before the notice existed, withdrew it, or
//     blocked the shop) are not listed and not told apart — only counted.
//   * NOTHING IS KEPT: the list is never cached (hooks/useContactVisibility.ts), it is asked again every 20 seconds
//     while this screen is open and whenever the window regains focus — a subscriber who withdraws disappears
//     without a reload. A buyer who did not subscribe is not here: their partly hidden number is on the order.
import React from 'react';
import { useShopSubscribers } from '../../../../hooks/useContactVisibility';
import type { CommerceSession } from '../../../../api/commerce';
import type { PermissionsMineOut } from '../../../../api/governance';
import { OPS_PERMISSION } from '../../../../api/shopOperations';
import { formatWhen } from '../team/teamText';
import { LoadMore, NotAllowed, OpsRefusal } from '../../ops/OpsRefusal';
import { permits } from '../../ops/opsText';
import RadarLoader from '../../../ui/RadarLoader';
import '../../follow/follow.css';

interface Props {
  session: CommerceSession;
  shopId: string;
  mine: PermissionsMineOut;
}

const SubscribersPanel: React.FC<Props> = ({ session, shopId, mine }) => {
  const allowed = permits(mine, OPS_PERMISSION.phoneRead);
  const query = useShopSubscribers(session, shopId, allowed);

  if (!allowed) {
    return <NotAllowed mine={mine} what="reading the subscribers’ phone numbers" permission={OPS_PERMISSION.phoneRead} />;
  }

  const pages = query.data?.pages ?? [];
  const first = pages[0];
  const rows = pages.flatMap((p) => p.items);
  const notSharing = first ? Math.max(0, first.subscriber_count - first.sharing_count) : 0;

  return (
    <section className="team__panel" aria-labelledby="ops-subscribers-h" data-testid="subscribers-panel">
      <div className="team__panel-head">
        <h2 id="ops-subscribers-h">Subscribers who share their number</h2>
      </div>
      <p className="team__note" data-testid="subscribers-rule">
        These customers subscribed to this shop and agreed that it may see their phone number. They can withdraw
        it at any time by unsubscribing or blocking the shop — then they leave this list. Use a number only to
        serve that customer. Every time this list is opened, the service records who opened it.
      </p>

      {query.isLoading && <p className="team__state" role="status"><RadarLoader size="sm" decorative inline />Loading the subscribers…</p>}
      {query.isError && <OpsRefusal error={query.error} lead="Couldn’t load the subscribers." />}

      {first && (
        <p className="team__state" role="status" data-testid="subscribers-counts"
           data-subscribers={first.subscriber_count} data-sharing={first.sharing_count}>
          {first.subscriber_count} subscriber{first.subscriber_count === 1 ? '' : 's'}
          {' · '}{first.sharing_count} share{first.sharing_count === 1 ? 's' : ''} a phone number
          {notSharing > 0 && <span data-testid="subscribers-not-sharing">{' · '}{notSharing} do{notSharing === 1 ? 'es' : ''} not</span>}
        </p>
      )}
      {first && !first.source_available && (
        <p className="team__refusal" role="alert" data-testid="subscribers-source-unavailable">
          Phone numbers cannot be shown right now. Nothing is stored here to show instead — please try again shortly.
        </p>
      )}
      {first && first.source_available && rows.length === 0 && (
        <p className="team__state" role="status" data-testid="subscribers-empty">
          No subscriber shares a phone number with this shop yet.
        </p>
      )}

      {rows.length > 0 && (
        <div className="team__table-wrap">
          <table className="team__table" data-testid="subscribers-table">
            <caption className="team__sr">Subscribers of this shop who share their phone number, newest first</caption>
            <thead>
              <tr><th scope="col">Subscriber</th><th scope="col">Phone number</th><th scope="col">Subscribed</th><th scope="col">Agreed</th></tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr key={s.subscription_id} data-testid="subscriber-row">
                  <td data-testid="subscriber-name">{s.name}</td>
                  <td className="pv-subs__phone" data-testid="subscriber-phone">
                    <a href={`tel:${s.phone.replace(/[^+\d]/g, '')}`}>{s.phone}</a>
                  </td>
                  <td>{s.subscribed_at ? formatWhen(s.subscribed_at) : '—'}</td>
                  <td>{s.notice_accepted_at ? formatWhen(s.notice_accepted_at) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <LoadMore query={query} what="subscribers" />
    </section>
  );
};

export default SubscribersPanel;
