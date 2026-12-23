// "Assign a professional" — the owner names ONE professional by the credential reference that professional gave
// them, states the scope and when the assignment ends (always time-boxed), reviews what will be recorded — with the
// credential's public summary when the building registry has one — and confirms. Nothing is recorded before the
// confirmation; nothing can be searched or listed (there is no directory of professionals).
import React, { useState } from 'react';
import {
  CREDENTIAL_REFERENCE, getCredentialSummary, postAssignment,
  type AssignmentResult, type CredentialSummary,
} from '../../api/propertyInspection';
import { NO_DIRECTORY_NOTE, dayFromNow, endOfDayIso, explainActionError, when, words } from './inspectionText';
import { useAction } from './useAction';

export const MIN_SCOPE = 3;
export const MAX_SCOPE = 500;

type Problem = { text: string; status: number; code: string | null; server: boolean };

const CredentialSummaryBox: React.FC<{ summary: CredentialSummary | null }> = ({ summary }) => {
  const c = summary?.available ? summary.credential : undefined;
  if (!c) {
    return (
      <div className="cond-alert cond-alert--info" data-testid="assign-credential-summary" data-available="false">
        <p><strong>The building registry returned no summary for this reference.</strong></p>
        <p>Check the reference with the professional. If you assign, the answer says whether the credential is verified and
          in force — an assignment on a credential that is not in force lets nobody submit an inspection.</p>
      </div>
    );
  }
  const dev = c.development_data ?? summary?.development_data;
  return (
    <div className="cond-alert cond-alert--info" data-testid="assign-credential-summary" data-available="true" data-in-force={c.in_force ? 'true' : 'false'}>
      <p><strong>{words(c.profession) || 'Professional'}</strong>{c.body ? <> · {c.body}</> : null}{c.registration_number ? <> · registration {c.registration_number}</> : null}</p>
      <p data-testid="assign-credential-state">
        {c.in_force
          ? <>Verified by a designated reviewer and in force{c.reverify_by ? <> (re-verification due by {c.reverify_by})</> : null}{c.expires_on ? <> · expires {c.expires_on}</> : null}.</>
          : <><strong>Not in force.</strong> This credential is not verified, or it lapsed. An assignment on it lets nobody submit an inspection.</>}
      </p>
      {dev && <p><span className="cond-tag cond-tag--dev" data-testid="assign-credential-development">{summary?.development_label || 'Development data'}</span> Not a real professional registration.</p>}
    </div>
  );
};

const AssignForm: React.FC<{
  token: string; propertyId: string; maxDays: number; onAssigned: (result: AssignmentResult) => void;
}> = ({ token, propertyId, maxDays, onAssigned }) => {
  const [reference, setReference] = useState('');
  const [scope, setScope] = useState('');
  const [until, setUntil] = useState(dayFromNow(14));
  const [problem, setProblem] = useState<Problem | null>(null);
  const [review, setReview] = useState<{ summary: CredentialSummary | null } | null>(null);
  const [busy, run] = useAction();
  const ref = reference.trim().toLowerCase();
  const minDay = dayFromNow(1);
  const maxDay = dayFromNow(Math.max(1, maxDays - 1));

  const formProblem = (): string | null => {
    if (!CREDENTIAL_REFERENCE.test(ref)) return 'Enter the credential reference exactly as the professional gave it (36 characters, with hyphens).';
    const s = scope.trim();
    if (s.length < MIN_SCOPE) return 'State the scope of the inspection — what the professional is asked to look at.';
    if (!until) return 'An assignment always ends: choose the date it is valid until.';
    if (until < minDay) return 'The end of the assignment must be after today.';
    if (until > maxDay) return 'An assignment lasts at most one year; it can be renewed.';
    return null;
  };

  const toReview = (e: React.FormEvent) => {
    e.preventDefault();
    const bad = formProblem();
    if (bad) { setProblem({ text: bad, status: 0, code: null, server: false }); return; }
    setProblem(null);
    run(async () => {
      try {
        setReview({ summary: await getCredentialSummary(token, propertyId, ref) });
      } catch (err) {
        const ex = explainActionError(err, 'The reference could not be checked.');
        // a refusal (403), a rate limit or an outage stops here; anything else: no summary, and the owner is told so
        if ([401, 403, 429, 0, 503, 504].includes(ex.status)) setProblem({ ...ex, server: true });
        else setReview({ summary: null });
      }
    });
  };

  const confirm = () => run(async () => {
    const validUntil = endOfDayIso(until);
    if (!validUntil) return;
    setProblem(null);
    try {
      const result = await postAssignment(token, propertyId, { action: 'assign', credential_uid: ref, scope: scope.trim(), valid_until: validUntil });
      setReview(null); setReference(''); setScope('');
      onAssigned(result);
    } catch (err) {
      setProblem({ ...explainActionError(err, 'The assignment was not recorded.'), server: true });
    }
  });

  return (
    <section className="cond-section" aria-labelledby="insp-assign-title" data-testid="assign-section">
      <h2 id="insp-assign-title">Assign a professional</h2>
      <p className="cond-hint" data-testid="assign-no-directory">{NO_DIRECTORY_NOTE}</p>
      {!review ? (
        <form className="cond-form" onSubmit={toReview} noValidate data-testid="assign-form">
          <div className="cond-field">
            <label htmlFor="insp-assign-ref">Credential reference</label>
            <input id="insp-assign-ref" data-testid="assign-reference" type="text" inputMode="text" autoComplete="off" spellCheck={false}
                   maxLength={64} value={reference} onChange={(e) => setReference(e.target.value)} aria-describedby="insp-assign-ref-help" />
            <p className="cond-field__help" id="insp-assign-ref-help">36 characters, for example 1b2c3d4e-0000-4000-8000-123456789abc.</p>
          </div>
          <div className="cond-field">
            <label htmlFor="insp-assign-scope">Scope of the inspection</label>
            <textarea id="insp-assign-scope" data-testid="assign-scope" rows={2} maxLength={MAX_SCOPE} value={scope}
                      onChange={(e) => setScope(e.target.value)} aria-describedby="insp-assign-scope-help" />
            <p className="cond-field__help" id="insp-assign-scope-help">For example “external walls and roof”. {scope.length} / {MAX_SCOPE} characters.</p>
          </div>
          <div className="cond-field">
            <label htmlFor="insp-assign-until">Valid until (end of that day)</label>
            <input id="insp-assign-until" data-testid="assign-until" type="date" required min={minDay} max={maxDay} value={until}
                   onChange={(e) => setUntil(e.target.value)} aria-describedby="insp-assign-until-help" />
            <p className="cond-field__help" id="insp-assign-until-help">Required. After this date the professional can no longer submit; you can renew or withdraw at any time.</p>
          </div>
          {problem && (
            <p className="cond-alert cond-alert--error" role="alert" data-testid="assign-error" data-source={problem.server ? 'server' : 'form'}
               data-status={problem.status} data-code={problem.code ?? undefined}>{problem.text}</p>
          )}
          <button type="submit" className="btn btn-primary cond-btn" data-testid="assign-review" disabled={busy} aria-busy={busy}>
            {busy ? 'Checking the reference…' : 'Review assignment'}
          </button>
        </form>
      ) : (
        <div className="insp-confirm" role="group" aria-labelledby="insp-assign-confirm-title" data-testid="assign-confirm">
          <p id="insp-assign-confirm-title"><strong>Assign this professional to the building?</strong></p>
          <CredentialSummaryBox summary={review.summary} />
          <dl className="cond-kv__list">
            <div className="cond-kv__row"><dt>Credential reference</dt><dd><code data-testid="assign-confirm-reference">{ref}</code></dd></div>
            <div className="cond-kv__row"><dt>Scope</dt><dd data-testid="assign-confirm-scope">{scope.trim()}</dd></div>
            <div className="cond-kv__row"><dt>Valid until</dt><dd data-testid="assign-confirm-until">{when(endOfDayIso(until))}</dd></div>
          </dl>
          <p className="cond-hint">The professional will be able to read the inspections of this building and submit new ones until then. The assignment is recorded with your account.</p>
          {problem && (
            <p className="cond-alert cond-alert--error" role="alert" data-testid="assign-error" data-source="server"
               data-status={problem.status} data-code={problem.code ?? undefined}>{problem.text}</p>
          )}
          <div className="cond-actions">
            <button type="button" className="btn btn-ghost cond-btn" data-testid="assign-change" disabled={busy}
                    onClick={() => { setReview(null); setProblem(null); }}>Change</button>
            <button type="button" className="btn btn-primary cond-btn" data-testid="assign-confirm-button" disabled={busy} aria-busy={busy} onClick={confirm}>
              {busy ? 'Assigning…' : 'Assign'}
            </button>
          </div>
        </div>
      )}
    </section>
  );
};

export default AssignForm;
