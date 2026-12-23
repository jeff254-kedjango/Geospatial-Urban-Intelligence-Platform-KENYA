// The owner's assignments for the building: who may inspect now (in force, until when, on which scope, and whether
// the credential it rests on is verified and in force) and what ended (expired, withdrawn) — each state in words.
// Renew = a NEW time box for the same professional; withdraw = ends access at once, with the owner's reason.
import React, { useState } from 'react';
import { postAssignment, type Assignment, type AssignmentResult } from '../../api/propertyInspection';
import { assignmentState, dayFromNow, endOfDayIso, explainActionError, when, words, type AssignmentState } from './inspectionText';
import { useAction } from './useAction';

const STATE_LABEL: Record<AssignmentState, string> = { in_force: 'In force', expired: 'Expired', withdrawn: 'Withdrawn' };

const Item: React.FC<{
  token: string; propertyId: string; a: Assignment; maxDays: number; onChanged: (r: AssignmentResult) => void;
}> = ({ token, propertyId, a, maxDays, onChanged }) => {
  const state = assignmentState(a);
  const [mode, setMode] = useState<'idle' | 'renew' | 'withdraw'>('idle');
  const [until, setUntil] = useState(dayFromNow(14));
  const [scope, setScope] = useState(a.scope);
  const [reason, setReason] = useState('');
  const [error, setError] = useState<{ text: string; status: number } | null>(null);
  const [busy, run] = useAction();
  const minDay = dayFromNow(1);
  const maxDay = dayFromNow(Math.max(1, maxDays - 1));
  const id = (s: string) => `insp-asg-${a.assignment_uid}-${s}`;

  const renew = () => run(async () => {
    const validUntil = endOfDayIso(until);
    if (!validUntil || until < minDay || until > maxDay || scope.trim().length < 3) {
      setError({ text: 'State the scope and a date after today, at most one year ahead.', status: 0 });
      return;
    }
    setError(null);
    try {
      onChanged(await postAssignment(token, propertyId, { action: 'renew', credential_uid: a.credential_uid, scope: scope.trim(), valid_until: validUntil }));
      setMode('idle');
    } catch (err) { setError(explainActionError(err, 'The renewal was not recorded.')); }
  });
  const withdraw = () => run(async () => {
    if (reason.trim().length < 3) { setError({ text: 'State why you withdraw the assignment (it is recorded).', status: 0 }); return; }
    setError(null);
    try {
      onChanged(await postAssignment(token, propertyId, { action: 'withdraw', credential_uid: a.credential_uid, reason: reason.trim() }));
      setMode('idle');
    } catch (err) { setError(explainActionError(err, 'The withdrawal was not recorded.')); }
  });

  return (
    <li className="cond-submission" data-testid="assignment-item" data-state={state} data-credential={a.credential_uid}
        data-credential-in-force={a.credential_in_force ? 'true' : 'false'}>
      <div className="cond-submission__head">
        <span className={`cond-tag insp-tag--${state}`} data-testid="assignment-state">{STATE_LABEL[state]}</span>
        <span>
          {state === 'in_force' ? <>until {when(a.valid_until)}</>
            : state === 'withdrawn' ? <>withdrawn{a.withdrawn_at ? <> on {when(a.withdrawn_at)}</> : null}</>
            : <>ended {when(a.valid_until)}</>}
        </span>
      </div>
      {a.credential && (a.credential.body || a.credential.registration_number) && (
        <p data-testid="assignment-professional">{words(a.credential.profession)}{a.credential.body ? ` · ${a.credential.body}` : ''}{a.credential.registration_number ? ` · registration ${a.credential.registration_number}` : ''}</p>
      )}
      <p>Scope: <span data-testid="assignment-scope">{a.scope}</span></p>
      {state === 'withdrawn' && a.withdrawal_reason && <p data-testid="assignment-withdrawal-reason">Reason for withdrawing: {a.withdrawal_reason}</p>}
      <p className="cond-hint">Credential reference <code data-testid="assignment-reference">{a.credential_uid}</code></p>
      {state === 'in_force' && (
        <p className={a.credential_in_force ? 'cond-hint' : 'cond-alert cond-alert--error'} data-testid="assignment-credential-state">
          {a.credential_in_force
            ? 'The credential is verified by a designated reviewer and in force.'
            : 'The credential is NOT in force (not verified, or lapsed): this assignment lets nobody submit an inspection until it is.'}
        </p>
      )}
      {state !== 'in_force' && <p className="cond-hint" data-testid="assignment-ended-note">This professional can no longer submit inspections of this building or read its records.</p>}

      {mode === 'idle' && (
        <div className="cond-actions">
          <button type="button" className="btn btn-secondary cond-btn" data-testid="assignment-renew" onClick={() => { setMode('renew'); setError(null); }}>
            {state === 'in_force' ? 'Renew' : 'Assign again'}
          </button>
          {state === 'in_force' && (
            <button type="button" className="btn btn-secondary cond-btn cond-btn--danger" data-testid="assignment-withdraw" onClick={() => { setMode('withdraw'); setError(null); }}>
              Withdraw
            </button>
          )}
        </div>
      )}
      {mode === 'renew' && (
        <div className="insp-confirm" role="group" aria-labelledby={id('renew-title')} data-testid="assignment-renew-form">
          <p id={id('renew-title')}><strong>{state === 'in_force' ? 'Renew this assignment' : 'Assign this professional again'}</strong> — a new time box is recorded; the earlier record is kept.</p>
          <div className="cond-field">
            <label htmlFor={id('scope')}>Scope of the inspection</label>
            <textarea id={id('scope')} rows={2} maxLength={500} value={scope} onChange={(e) => setScope(e.target.value)} data-testid="assignment-renew-scope" />
          </div>
          <div className="cond-field">
            <label htmlFor={id('until')}>Valid until (end of that day)</label>
            <input id={id('until')} type="date" required min={minDay} max={maxDay} value={until} onChange={(e) => setUntil(e.target.value)} data-testid="assignment-renew-until" />
          </div>
          {error && <p className="cond-alert cond-alert--error" role="alert" data-testid="assignment-error" data-status={error.status}>{error.text}</p>}
          <div className="cond-actions">
            <button type="button" className="btn btn-ghost cond-btn" disabled={busy} onClick={() => setMode('idle')} data-testid="assignment-renew-cancel">Cancel</button>
            <button type="button" className="btn btn-primary cond-btn" disabled={busy} aria-busy={busy} onClick={renew} data-testid="assignment-renew-confirm">
              {busy ? 'Recording…' : 'Record the new time box'}
            </button>
          </div>
        </div>
      )}
      {mode === 'withdraw' && (
        <div className="cond-withdraw" role="group" aria-labelledby={id('withdraw-title')} data-testid="assignment-withdraw-form">
          <p id={id('withdraw-title')}><strong>Withdraw this assignment?</strong> The professional loses access at once. Inspections already submitted stay on record.</p>
          <div className="cond-field">
            <label htmlFor={id('reason')}>Reason (recorded)</label>
            <input id={id('reason')} type="text" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="assignment-withdraw-reason" />
          </div>
          {error && <p className="cond-alert cond-alert--error" role="alert" data-testid="assignment-error" data-status={error.status}>{error.text}</p>}
          <div className="cond-actions">
            <button type="button" className="btn btn-ghost cond-btn" disabled={busy} onClick={() => setMode('idle')} data-testid="assignment-withdraw-cancel">Keep the assignment</button>
            <button type="button" className="btn btn-primary cond-btn cond-btn--danger" disabled={busy} aria-busy={busy} onClick={withdraw} data-testid="assignment-withdraw-confirm">
              {busy ? 'Withdrawing…' : 'Yes, withdraw'}
            </button>
          </div>
        </div>
      )}
    </li>
  );
};

const AssignmentsList: React.FC<{
  token: string; propertyId: string; assignments: Assignment[]; maxDays: number; onChanged: (r: AssignmentResult) => void;
}> = ({ token, propertyId, assignments, maxDays, onChanged }) => {
  const active = assignments.filter((a) => assignmentState(a) === 'in_force');
  const ended = assignments.filter((a) => assignmentState(a) !== 'in_force');
  const list = (items: Assignment[]) => (
    <ul className="cond-submissions">
      {items.map((a) => <Item key={a.assignment_uid} token={token} propertyId={propertyId} a={a} maxDays={maxDays} onChanged={onChanged} />)}
    </ul>
  );
  return (
    <section className="cond-section" aria-labelledby="insp-asg-title" data-testid="assignments-section">
      <h2 id="insp-asg-title">Assignments</h2>
      <h3 id="insp-asg-active">In force ({active.length})</h3>
      {active.length > 0 ? <div data-testid="assignments-active">{list(active)}</div>
        : <p className="cond-empty" data-testid="assignments-none-active">No professional is assigned to this building now. Nobody but you can read or add inspection records.</p>}
      <h3 id="insp-asg-ended">Ended ({ended.length})</h3>
      {ended.length > 0 ? <div data-testid="assignments-ended">{list(ended)}</div>
        : <p className="cond-empty" data-testid="assignments-none-ended">No ended assignment is listed.</p>}
    </section>
  );
};

export default AssignmentsList;
