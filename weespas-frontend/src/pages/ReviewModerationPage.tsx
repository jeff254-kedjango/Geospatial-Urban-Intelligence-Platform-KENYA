// ReviewModerationPage (/trade/reviews/moderation) — the parties' side of AC-C13-2 (M13 / WP-C13): the reviewer, the
// shop (its seller account) and whoever reported see each moderation case they are part of — what was decided and
// why, never by whom — and the party a decision went against disputes it, once. A dispute's outcome, recorded by a
// different moderator, shows here with its reason. The first-response date is provisional (06 §7; Q-06 open) and
// nothing happens automatically when it passes. Self routes only (/me/review-moderation).
import React, { memo, useState } from 'react';
import { Link } from 'react-router';
import PageMeta from '../components/ui/PageMeta';
import RadarLoader from '../components/ui/RadarLoader';
import ReviewCard from '../components/moderation/ReviewCard';
import { formatWhen } from '../components/moderation/format';
import { useCommerceSession } from '../hooks/useCommerceSession';
import { useMyModeration, useOpenDispute } from '../hooks/useReviewModeration';
import { moderationErrorText, type MyCase } from '../api/reviewModeration';
import '../components/trade/storefront/storefront.css';
import '../components/moderation/moderation.css';

const ROLE_TEXT: Record<string, string> = {
  reviewer: 'You wrote this review',
  shop: 'A review of your shop',
  reporter: 'You reported this review',
};

const DisputeForm: React.FC<{ c: MyCase }> = ({ c }) => {
  const { session } = useCommerceSession();
  const dispute = useOpenDispute(session);
  const [statement, setStatement] = useState('');
  const ready = statement.trim().length > 0 && !dispute.isPending;
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (ready) dispute.mutate({ caseId: c.id, statement: statement.trim() });
  };
  return (
    <form className="mod-form" onSubmit={submit} noValidate data-testid="dispute-form">
      <label className="st-field">
        <span>Dispute this decision — tell the moderators why it is wrong (required)</span>
        <textarea value={statement} required aria-required="true" maxLength={1000}
                  onChange={(e) => setStatement(e.target.value)} data-testid="dispute-statement" />
      </label>
      <p className="mod-audit__meta">
        Another moderator — not the one who decided — will record the outcome. A decision can be disputed once.
      </p>
      {dispute.isError ? <p className="mod-msg mod-msg--error" role="alert">{moderationErrorText(dispute.error)}</p> : null}
      <div className="mod-form__actions">
        <button type="submit" className="st-btn st-btn--primary" disabled={!ready} data-testid="dispute-submit">
          {dispute.isPending ? 'Sending…' : 'Send dispute'}
        </button>
      </div>
    </form>
  );
};

const CaseCard = memo(function CaseCard({ c }: { c: MyCase }) {
  return (
    <li className="mod-card" data-testid="my-moderation-case" data-case-id={c.id} data-review-id={c.review.id}>
      <p className="mod-section__title">{c.my_roles.map((r) => ROLE_TEXT[r]).join(' · ')}</p>
      <ReviewCard review={c.review} visible={c.review_visible} underReview={c.state === 'open'} />
      {c.state === 'open' ? (
        <p className="mod-card__sub" data-testid="my-moderation-open">
          Reported {formatWhen(c.opened_at)}. It stays visible, marked “Under review”, until a moderator decides.
        </p>
      ) : (
        <dl className="mod-facts" data-testid="my-moderation-decision">
          <dt>Decision</dt>
          <dd data-testid="my-moderation-decision-value">{c.decision === 'hide' ? 'Hidden by a moderator' : 'Kept by a moderator'}</dd>
          <dt>Reason</dt><dd data-testid="my-moderation-decision-reason">{c.decision_reason}</dd>
          <dt>Decided</dt><dd>{c.decided_at ? formatWhen(c.decided_at) : ''}</dd>
        </dl>
      )}
      {c.dispute ? (
        <section className="mod-section" data-testid="my-moderation-dispute" data-state={c.dispute.state}>
          <h3 className="mod-section__title">Dispute by the {c.dispute.opened_role}</h3>
          <p className="mod-review__body">“{c.dispute.statement}”</p>
          {c.dispute.state === 'open' ? (
            <p className="mod-audit__meta" data-testid="my-moderation-dispute-open">
              Waiting for a moderator. First response expected by {formatWhen(c.dispute.respond_by)} — a provisional
              date; nothing happens automatically.
            </p>
          ) : (
            <dl className="mod-facts" data-testid="my-moderation-outcome">
              <dt>Outcome</dt>
              <dd data-testid="my-moderation-outcome-value">
                {c.dispute.outcome === 'overturned' ? 'Overturned' : 'Upheld'}
                {' — the review is '}{c.review_visible ? 'shown' : 'hidden'}
              </dd>
              <dt>Reason</dt><dd data-testid="my-moderation-outcome-reason">{c.dispute.outcome_reason}</dd>
              <dt>Recorded</dt><dd>{c.dispute.resolved_at ? formatWhen(c.dispute.resolved_at) : ''}</dd>
            </dl>
          )}
        </section>
      ) : null}
      {c.can_dispute ? <DisputeForm c={c} /> : null}
    </li>
  );
});

const ReviewModerationPage: React.FC = () => {
  const { session, isLoading: sessionLoading, error } = useCommerceSession();
  const q = useMyModeration(session);
  const items = q.data?.items ?? [];
  return (
    <main className="mod-page" data-testid="review-moderation-page">
      <PageMeta title="Review moderation" description="Reviews you wrote, reviews of your shop and reviews you reported, with every moderation decision and dispute." />
      <nav className="mod-tabs" aria-label="Trade">
        <Link to="/trade" className="st-btn st-btn--ghost">Back to Trade</Link>
      </nav>
      <h1 className="mod-page__title">Review moderation</h1>
      <p className="mod-page__lead">
        Reviews you wrote, reviews of your shop and reviews you reported. A reported review stays visible until a
        moderator decides; every decision comes with its reason, and the person it went against can dispute it.
      </p>
      {sessionLoading || q.isLoading ? <div className="mod-empty"><RadarLoader size="sm" decorative inline />Loading…</div>
        : error || q.isError ? <p className="mod-empty" role="alert">Couldn’t load your moderation cases.</p>
        : items.length === 0 ? <p className="mod-empty" data-testid="my-moderation-empty">Nothing here — no review of yours is in moderation.</p>
        : <ul className="mod-cases">{items.map((c) => <CaseCard key={c.id} c={c} />)}</ul>}
    </main>
  );
};

export default ReviewModerationPage;
