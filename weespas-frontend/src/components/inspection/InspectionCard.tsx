// One inspection of the building, as its OWNER reads it: the evidence state in the registry's words, the credential
// and the human verification it rests on (and whether that credential is in force NOW), the findings, every evidence
// file (opened on request — EvidenceFile.tsx — with the location flag beside each photo) and the full history.
// A professionally verified inspection can be contested with a reason. Nothing here is a statement about whether
// the building is fit for use.
import React, { useState } from 'react';
import { contestInspection, type Inspection } from '../../api/propertyInspection';
import EvidenceFile from './EvidenceFile';
import { CAPACITY, explainActionError, when, words } from './inspectionText';
import { useAction } from './useAction';

const InspectionCard: React.FC<{
  token: string; propertyId: string; inspection: Inspection; labels: Record<string, string>; onChanged: () => void;
}> = ({ token, propertyId, inspection: ins, labels, onChanged }) => {
  const [contesting, setContesting] = useState(false);
  const [reason, setReason] = useState('');
  const [error, setError] = useState<{ text: string; status: number } | null>(null);
  const [busy, run] = useAction();
  const files = ins.files ?? [];
  const history = ins.history ?? [];
  const cred = ins.credential;
  const contest = () => run(async () => {
    if (reason.trim().length < 3) { setError({ text: 'State why you contest this inspection (it is recorded).', status: 0 }); return; }
    setError(null);
    try {
      await contestInspection(token, propertyId, ins.inspection_uid, reason.trim());
      setContesting(false); setReason('');
      onChanged();
    } catch (err) { setError(explainActionError(err, 'The inspection was not contested.')); }
  });
  const id = (s: string) => `insp-${ins.inspection_uid}-${s}`;
  return (
    <li className="cond-submission insp-card" data-testid="inspection-item" data-state={ins.state} data-uid={ins.inspection_uid}>
      <div className="cond-submission__head">
        <span className={`cond-tag insp-tag--state-${ins.state}`} data-testid="inspection-state">{ins.state_label || words(ins.state)}</span>
        {ins.development_data && <span className="cond-tag cond-tag--dev" data-testid="inspection-development">{ins.development_label || 'Development data'}</span>}
        {ins.location_flags > 0 && <span className="cond-tag insp-tag--flag" data-testid="inspection-flagged">{ins.location_flags} location flag{ins.location_flags > 1 ? 's' : ''}</span>}
      </div>
      <p>{words(ins.method)} on {ins.inspected_on} · scope: <span data-testid="inspection-scope">{ins.scope}</span> · submitted {when(ins.submitted_at)}</p>
      <p className="cond-submission__statement" data-testid="inspection-findings">{ins.findings}</p>
      <p className="cond-hint" data-testid="inspection-credential">
        By a {words(cred.profession)} · {cred.body} · registration {cred.registration_number}. The credential was verified by a designated reviewer
        on {when(cred.verified_at)} ({cred.verification_method === 'manual_register_lookup' ? 'the register was looked up by hand' : 'the registration document was reviewed'} — a
        person's check, not an automatic register query).{' '}
        {cred.in_force_now ? <>It is in force now (re-verification due by {cred.reverify_by}).</> : <strong data-testid="inspection-credential-lapsed">It is NOT in force now.</strong>}
      </p>
      {ins.verified && (
        <p className="cond-hint" data-testid="inspection-verified-meaning">
          “Professionally verified” is the professional's own attestation of these observations within the stated scope — not a structural-safety certification.
        </p>
      )}

      <h4 id={id('files')}>Evidence ({files.length} file{files.length === 1 ? '' : 's'})</h4>
      <p className="cond-hint">Each file opens on request, is checked against the SHA-256 recorded when it was uploaded, and the read is recorded.</p>
      <ul className="insp-files" aria-labelledby={id('files')} data-testid="inspection-files">
        {files.map((f) => <EvidenceFile key={f.file_uid} token={token} propertyId={propertyId} file={f} />)}
      </ul>

      <h4 id={id('history')}>History ({history.length} recorded event{history.length === 1 ? '' : 's'})</h4>
      <ol className="cond-history__list" aria-labelledby={id('history')} data-testid="inspection-history">
        {history.map((e, i) => (
          <li key={`${e.at}-${i}`} className="cond-history__item" data-testid="inspection-history-event" data-state={e.state} data-capacity={e.actor_capacity}>
            <strong>{labels[e.state] ?? words(e.state)}</strong> — by {CAPACITY[e.actor_capacity] ?? words(e.actor_capacity)}, {when(e.at)}
            {e.location_flags > 0 ? ` · ${e.location_flags} location flag${e.location_flags > 1 ? 's' : ''} at that time` : ''}
            <br />Reason: {e.reason}
          </li>
        ))}
      </ol>

      {ins.state === 'professionally_verified' && !contesting && (
        <button type="button" className="btn btn-secondary cond-btn" data-testid="inspection-contest" onClick={() => { setContesting(true); setError(null); }}>
          Contest this inspection
        </button>
      )}
      {contesting && (
        <div className="insp-confirm" role="group" aria-labelledby={id('contest-title')} data-testid="inspection-contest-form">
          <p id={id('contest-title')}><strong>Contest this inspection?</strong> It is marked “Contested” until a reviewer looks at it again. The record is kept.</p>
          <div className="cond-field">
            <label htmlFor={id('contest-reason')}>Reason (recorded)</label>
            <input id={id('contest-reason')} type="text" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="inspection-contest-reason" />
          </div>
          {error && <p className="cond-alert cond-alert--error" role="alert" data-testid="inspection-contest-error" data-status={error.status}>{error.text}</p>}
          <div className="cond-actions">
            <button type="button" className="btn btn-ghost cond-btn" disabled={busy} onClick={() => setContesting(false)} data-testid="inspection-contest-cancel">Cancel</button>
            <button type="button" className="btn btn-primary cond-btn" disabled={busy} aria-busy={busy} onClick={contest} data-testid="inspection-contest-confirm">
              {busy ? 'Recording…' : 'Contest'}
            </button>
          </div>
        </div>
      )}
    </li>
  );
};

export default InspectionCard;
