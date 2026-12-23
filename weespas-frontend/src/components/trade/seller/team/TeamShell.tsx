// TeamShell — the frame every staff-and-roles page shares: the console's sign-in gate, the commerce session
// (loading / failed), the page heading and the way back to the console. Children render only once there is
// a commerce session to ask the backend with.
import React from 'react';
import { Link } from 'react-router';
import { useAuth } from '../../../../context/AuthContext';
import { useCommerceSession } from '../../../../hooks/useCommerceSession';
import PageMeta from '../../../ui/PageMeta';
import type { CommerceSession } from '../../../../api/commerce';
import { TEAM_PATH } from './teamPaths';
import '../sellerForm.css';
import '../../../../pages/SellerConsolePage.css';
import './team.css';
import RadarLoader from '../../../ui/RadarLoader';
import LoadError from '../../../ui/LoadError';

interface TeamShellProps {
  title: string;
  eyebrow?: string;
  /** Show the link back to "My roles" (every page but that one). */
  backToRoles?: boolean;
  /** What the sign-in gate says (default: the staff-and-roles sentence). */
  gateText?: string;
  /** Replaces the header links (default: "My roles" / "Seller console"). */
  nav?: React.ReactNode;
  /** Where the sign-in link returns to (the `next` of /login; default: the seller console). */
  gateNext?: string;
  /** What could not be done when the page's session cannot be opened ("Couldn’t …"). The shell is used by the
   *  seller's team pages AND by the customer's own orders page — a customer was told "Couldn’t start a seller
   *  session" (UX sweep F-23), so that page says what it is. Default: the seller's wording. */
  sessionAction?: string;
  /** A shop-administration screen (run the shop, its people, suppliers): the action hierarchy of
   *  sellerForm.css (`.seller-console--admin`) applies. Customer-facing pages leave it off. */
  admin?: boolean;
  children: (session: CommerceSession) => React.ReactNode;
}

const TeamShell: React.FC<TeamShellProps> = ({
  title, eyebrow = 'Staff and roles', backToRoles, gateText = 'Sign in to see your roles and invitations.', nav,
  gateNext = 'trade/sell', sessionAction = 'start a seller session', admin = false, children,
}) => {
  const rootClass = admin ? 'seller-console seller-console--admin' : 'seller-console';
  const { isAuthenticated } = useAuth();
  const { session, isLoading, error } = useCommerceSession();

  if (!isAuthenticated) {
    return (
      <div className="seller-console seller-console--gate">
        <PageMeta title={title} description="Staff and roles of a business on Weespas." />
        <h1>{title}</h1>
        <p>{gateText}</p>
        <Link to={`/login?next=${gateNext}`} className="seller-btn seller-btn--primary">Sign in</Link>
      </div>
    );
  }

  return (
    <div className={rootClass}>
      <PageMeta title={title} description="Staff and roles of a business on Weespas." />
      <header className="seller-console__header">
        <div>
          <p className="eyebrow">{eyebrow}</p>
          <h1>{title}</h1>
        </div>
        {nav ?? (
          <nav className="team-nav" aria-label="Seller console">
            {backToRoles && <Link to={TEAM_PATH} className="seller-btn seller-btn--ghost">My roles</Link>}
            <Link to="/trade/sell" className="seller-btn seller-btn--ghost">Seller console</Link>
          </nav>
        )}
      </header>

      {isLoading && <p className="seller-console__state" role="status"><RadarLoader size="sm" decorative inline />Connecting…</p>}
      {error && (
        <LoadError what="this page" action={sessionAction} error={error} testId="team-session-error" />
      )}
      {session && <div className="team">{children(session)}</div>}
    </div>
  );
};

export default TeamShell;
