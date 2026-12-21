// Review moderation queue — the platform moderator's side of AC-C13-2 (M13 / WP-C13), on the Staff dashboard.
//
//   Awaiting decision   reported reviews; each is still shown on the storefront, marked "under review"
//   Disputes            decisions the reviewer or the shop disputed, awaiting an outcome
//   Decided             the latest decisions
//
// A decision is hide or keep WITH A REQUIRED REASON; the server appends it to the business's audit log and the
// answer carries that audit trail, shown under the case. A dispute's outcome is recorded by a DIFFERENT moderator
// (the server refuses the one who decided; the screen says so first). OD-38 / Q-06 are open: this is their safe
// default — no automatic action, nothing deleted. The card mounts only on the role-gated Staff page; the Commerce
// routes are staff-gated (require_staff) whatever the screen does.
import React, { memo, useCallback, useEffect, useId, useState } from 'react';
import { useCommerceSession } from '../../hooks/useCommerceSession';
import {
  useDecideCase, useModerationCase, useModerationQueue, useResolveDispute,
} from '../../hooks/useReviewModeration';
import {
  REPORT_REASONS, moderationErrorText,
  type AuditEntry, type CaseView, type Decision, type ModerationCase, type ModerationCaseDetail, type Outcome,
} from '../../api/reviewModeration';
import RadarLoader from '../ui/RadarLoader';
import ReviewCard from './ReviewCard';
import { formatWhen } from './format';
import '../trade/storefront/storefront.css';
import './moderation.css';

const VIEWS: { value: CaseView; label: string }[] = [
  { value: 'open', label: 'Awaiting decision' },
  { value: 'disputed', label: 'Disputes' },
  { value: 'decided', label: 'Decided' },
];
const reasonLabel = (r: string) => REPORT_REASONS.find((x) => x.value === r)?.label ?? r;

const CaseItem = memo(function CaseItem({ c, current, onSelect }: { c: ModerationCase; current: boolean; onSelect: (id: string) => void }) {
  return (
    <li>
      <button type="button" className="mod-item" aria-current={current ? 'true' : undefined} onClick={() => onSelect(c.id)}
              data-testid="modq-item" data-case-id={c.id} data-review-id={c.review.id}>
        <span className="mod-item__shop">{c.review.shop_name ?? 'Shop'}</span>
        <span className="mod-item__meta">
          {'★'.repeat(c.review.rating)} · {c.report_count} report{c.report_count === 1 ? '' : 's'} · {formatWhen(c.opened_at)}
        </span>
      </button>
    </li>
  );
});

const AuditTrail: React.FC<{ entries: AuditEntry[] }> = ({ entries }) => (
  <section className="mod-section" aria-label="Audit log">
    <h4 className="mod-section__title">Audit log</h4>
    {entries.length === 0 ? (
      <p className="mod-empty" data-testid="modq-audit-empty">Nothing recorded yet.</p>
    ) : (
      <ol className="mod-audit" data-testid="modq-audit">
        {entries.map((e) => (
          <li key={e.id} data-testid="modq-audit-row" data-event={e.event}>
            <span className="mod-audit__event">
              {e.event === 'review_moderation_decided'
                ? `Decision: ${String(e.detail.decision)}`
                : e.event === 'review_dispute_resolved' ? `Dispute outcome: ${String(e.detail.outcome)}` : e.event}
            </span>
            <span data-testid="modq-audit-reason"> — {String(e.detail.reason ?? '')}</span>
            <span className="mod-audit__meta">
              {formatWhen(e.created_at)} · by {e.actor} ({e.actor_kind}) · review {e.detail.review_visible ? 'shown' : 'hidden'}
            </span>
          </li>
        ))}
      </ol>
    )}
  </section>
);

function ChoiceGroup<T extends string>({ legend, name, value, options, onChange, testid }: {
  legend: string; name: string; value: T | null; options: { value: T; label: string }[];
  onChange: (v: T) => void; testid: string;
}) {
  return (
    <fieldset className="mod-choices">
      <legend>{legend}</legend>
      {options.map((o) => (
        <label key={o.value} className={`mod-choice${value === o.value ? ' mod-choice--on' : ''}`}>
          <input type="radio" name={name} value={o.value} checked={value === o.value} onChange={() => onChange(o.value)}
                 data-testid={`${testid}-${o.value}`} />
          {o.label}
        </label>
      ))}
    </fieldset>
  );
}

const DecisionForm: React.FC<{ detail: ModerationCaseDetail; onDone: (caseId: string) => void }> = ({ detail, onDone }) => {
  const { session } = useCommerceSession();
  const decide = useDecideCase(session);
  const [decision, setDecision] = useState<Decision | null>(null);
  const [reason, setReason] = useState('');
  const id = useId();
  const ready = !!decision && reason.trim().length > 0 && !decide.isPending;
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready || !decision) return;
    decide.mutate({ caseId: detail.id, decision, reason: reason.trim() }, { onSuccess: (d) => onDone(d.id) });
  };
  return (
    <form className="mod-form" onSubmit={submit} noValidate data-testid="modq-decision-form">
      <ChoiceGroup legend="Decision" name={`decision-${id}`} value={decision} onChange={setDecision} testid="modq-decision"
                   options={[{ value: 'keep', label: 'Keep it shown' }, { value: 'hide', label: 'Hide it' }]} />
      <label className="st-field">
        <span>Reason (required — it is written to the audit log and shown to the reviewer and the shop)</span>
        <textarea value={reason} required aria-required="true" maxLength={1000} onChange={(e) => setReason(e.target.value)}
                  data-testid="modq-decision-reason" />
      </label>
      {decide.isError ? <p className="mod-msg mod-msg--error" role="alert">{moderationErrorText(decide.error)}</p> : null}
      <div className="mod-form__actions">
        <button type="submit" className="st-btn st-btn--primary" disabled={!ready} data-testid="modq-decision-submit">
          {decide.isPending ? 'Recording…' : 'Record decision'}
        </button>
      </div>
    </form>
  );
};

const OutcomeForm: React.FC<{ detail: ModerationCaseDetail; onDone: (caseId: string) => void }> = ({ detail, onDone }) => {
  const { session } = useCommerceSession();
  const resolve = useResolveDispute(session);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [reason, setReason] = useState('');
  const id = useId();
  const dispute = detail.dispute;
  const ready = !!outcome && reason.trim().length > 0 && !resolve.isPending;
  if (detail.decided_by_me) {
    return (
      <p className="mod-empty" data-testid="modq-outcome-not-mine">
        You made this decision, so another moderator records the outcome of its dispute.
      </p>
    );
  }
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!ready || !outcome || !dispute) return;
    resolve.mutate({ disputeId: dispute.id, outcome, reason: reason.trim() }, { onSuccess: (d) => onDone(d.id) });
  };
  return (
    <form className="mod-form" onSubmit={submit} noValidate data-testid="modq-outcome-form">
      <ChoiceGroup legend="Outcome" name={`outcome-${id}`} value={outcome} onChange={setOutcome} testid="modq-outcome"
                   options={[{ value: 'upheld', label: 'Uphold the decision' }, { value: 'overturned', label: 'Overturn it' }]} />
      <label className="st-field">
        <span>Reason (required — written to the audit log, shown to both parties)</span>
        <textarea value={reason} required aria-required="true" maxLength={1000} onChange={(e) => setReason(e.target.value)}
                  data-testid="modq-outcome-reason" />
      </label>
      {resolve.isError ? <p className="mod-msg mod-msg--error" role="alert">{moderationErrorText(resolve.error)}</p> : null}
      <div className="mod-form__actions">
        <button type="submit" className="st-btn st-btn--primary" disabled={!ready} data-testid="modq-outcome-submit">
          {resolve.isPending ? 'Recording…' : 'Record outcome'}
        </button>
      </div>
    </form>
  );
};

const CaseDetail: React.FC<{ caseId: string; onDone: (caseId: string) => void }> = ({ caseId, onDone }) => {
  const { session } = useCommerceSession();
  const q = useModerationCase(session, caseId);
  if (q.isLoading) return <div className="mod-empty"><RadarLoader size="sm" decorative inline />Loading the case…</div>;
  if (q.isError || !q.data) return <p className="mod-empty">Couldn’t load this case.</p>;
  const d = q.data;
  return (
    <div className="mod-detail" data-testid="modq-detail" data-case-id={d.id} data-state={d.state}>
      <ReviewCard review={d.review} visible={d.review_visible} underReview={d.state === 'open'} />
      <section className="mod-section" aria-label="Reports">
        <h4 className="mod-section__title">Reports ({d.report_count})</h4>
        <ul className="mod-reports">
          {d.reports.map((r, i) => (
            <li key={i} data-testid="modq-report">
              <strong>{reasonLabel(r.reason)}</strong>{r.note ? ` — “${r.note}”` : ''}
              <span className="mod-audit__meta">{formatWhen(r.created_at)}</span>
            </li>
          ))}
        </ul>
      </section>
      {d.state === 'open' ? <DecisionForm key={d.id} detail={d} onDone={onDone} /> : (
        <dl className="mod-facts" data-testid="modq-decision">
          <dt>Decision</dt><dd data-testid="modq-decision-value">{d.decision === 'hide' ? 'Hidden' : 'Kept'}</dd>
          <dt>Reason</dt><dd>{d.decision_reason}</dd>
          <dt>Decided</dt><dd>{d.decided_at ? formatWhen(d.decided_at) : ''}</dd>
        </dl>
      )}
      {d.dispute ? (
        <section className="mod-section" aria-label="Dispute" data-testid="modq-dispute" data-state={d.dispute.state}>
          <h4 className="mod-section__title">Dispute by the {d.dispute.opened_role}</h4>
          <p className="mod-review__body">“{d.dispute.statement}”</p>
          <p className="mod-audit__meta">
            Opened {formatWhen(d.dispute.opened_at)} · first response by {formatWhen(d.dispute.respond_by)} ({d.dispute.respond_by_basis})
          </p>
          {d.dispute.state === 'open' ? <OutcomeForm key={d.dispute.id} detail={d} onDone={onDone} /> : (
            <dl className="mod-facts">
              <dt>Outcome</dt><dd data-testid="modq-outcome-value">{d.dispute.outcome}</dd>
              <dt>Reason</dt><dd>{d.dispute.outcome_reason}</dd>
            </dl>
          )}
        </section>
      ) : null}
      <AuditTrail entries={d.audit} />
    </div>
  );
};

const ReviewModerationQueue: React.FC = () => {
  const { session } = useCommerceSession();
  const [view, setView] = useState<CaseView>('open');
  const [selected, setSelected] = useState<string | null>(null);
  const q = useModerationQueue(session, view);
  const items = q.data?.items ?? [];

  // keep a selection that is still listed (judged on a fresh answer only); otherwise the first case of the view
  useEffect(() => {
    if (!q.data || q.isFetching) return;
    if (!selected || !q.data.items.some((c) => c.id === selected)) setSelected(q.data.items[0]?.id ?? null);
  }, [q.data, q.isFetching, selected]);
  // after a decision or an outcome the case leaves its view: follow it to "Decided", where its audit log stays open
  const onDone = useCallback((caseId: string) => { setView('decided'); setSelected(caseId); }, []);

  return (
    <section className="mod-card" data-testid="review-moderation-queue" aria-labelledby="modq-title">
      <h3 id="modq-title" className="mod-card__title">Review moderation</h3>
      <p className="mod-card__sub">
        Reported reviews stay visible, marked “Under review”, until you decide. Every decision needs a reason; it is
        written to the shop’s audit log. Nothing is ever deleted — a hidden review can be restored on dispute.
      </p>
      <div className="mod-tabs" role="tablist" aria-label="Moderation views">
        {VIEWS.map((v) => (
          <button key={v.value} type="button" role="tab" className="mod-tab" aria-selected={view === v.value}
                  onClick={() => { setView(v.value); setSelected(null); }} data-testid={`modq-view-${v.value}`}>
            {v.label}
          </button>
        ))}
      </div>
      {q.isError ? <p className="mod-empty">Couldn’t load the moderation queue right now.</p>
        : q.isLoading ? <div className="mod-empty"><RadarLoader size="sm" decorative inline />Loading…</div>
        : items.length === 0 ? <p className="mod-empty" data-testid="modq-empty">Nothing here.</p>
        : (
          <div className="mod-layout">
            <ul className="mod-list" aria-label={VIEWS.find((v) => v.value === view)?.label}>
              {items.map((c) => <CaseItem key={c.id} c={c} current={c.id === selected} onSelect={setSelected} />)}
            </ul>
            {selected ? <CaseDetail caseId={selected} onDone={onDone} /> : null}
          </div>
        )}
    </section>
  );
};

export default ReviewModerationQueue;
