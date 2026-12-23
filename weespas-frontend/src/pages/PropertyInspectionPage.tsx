// PropertyInspectionPage (/properties/:propertyId/inspections) — M13 "Inspections & professionals": the property
// OWNER assigns a credentialed professional to the building a listing is linked to (time-boxed), renews or withdraws
// the assignment, and reads the inspections with their evidence files and history.
//
// The page authorises nothing. The backend decides who owns the listing (403 otherwise) and whether the listing is
// linked to a building; the building registry decides who is assigned, whether a credential is verified and in
// force, and records every read. Always on screen and never softened:
//   * the disclaimer — an inspection is not a structural-safety certification;
//   * "Development data", when the building identity is a development identity;
//   * for every assignment its state now (in force / expired / withdrawn) and whether its credential is in force;
//   * for every inspection its evidence state in the registry's words, never a judgement about the building.
import React, { useState } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router';
import { useAuth } from '../context/AuthContext';
import { hasRole } from '../utils/roles';
import PageMeta from '../components/ui/PageMeta';
import RadarLoader from '../components/ui/RadarLoader';
import Icon from '../components/ui/Icon';
import type { ConditionApiError } from '../api/propertyCondition';
import type { AssignmentResult, InspectionsLinked } from '../api/propertyInspection';
import { usePropertyInspections, useRefreshInspections } from '../hooks/usePropertyInspection';
import AssignForm from '../components/inspection/AssignForm';
import AssignmentsList from '../components/inspection/AssignmentsList';
import InspectionCard from '../components/inspection/InspectionCard';
import { FALLBACK_DISCLAIMER, WORDING_NOTE, when } from '../components/inspection/inspectionText';
import '../components/condition/condition.css';
import '../components/inspection/inspection.css';

type PageUser = NonNullable<ReturnType<typeof useAuth>['user']>;

/** The same roles the backend lets reach these routes at all (require_agent); ownership is the server's call. */
const mayOpen = (user: PageUser) => hasRole(user, 'agent') || hasRole(user, 'staff') || hasRole(user, 'admin');

const PropertyInspectionPage: React.FC = () => {
  const { user, token, isAuthenticated } = useAuth();
  const { propertyId } = useParams<{ propertyId: string }>();
  if (!isAuthenticated || !user || !token || !mayOpen(user)) {
    return <Navigate to="/profile" replace />;
  }
  if (!propertyId) return <Navigate to="/stats" replace />;
  return <InspectionScreen key={`${user.id}:${propertyId}`} token={token} propertyId={propertyId} />;
};

const Refusal: React.FC<{ error: ConditionApiError; onRetry: () => void; retrying: boolean }> = ({ error, onRetry, retrying }) => {
  if (error.status === 403 || error.status === 404) {
    return (
      <div className="cond-alert cond-alert--error" role="alert" data-testid="inspections-refusal" data-status={error.status}>
        <p><strong>{error.status === 403 ? 'You cannot open the inspection records of this listing.' : 'Listing not found.'}</strong></p>
        <p>{error.status === 403 ? 'Only the owner of a listing can assign a professional to its building or read its inspections.' : error.message}</p>
      </div>
    );
  }
  const unavailable = error.status === 503 || error.status === 504 || error.status === 0;
  return (
    <div className="cond-alert cond-alert--error" role="alert" data-testid={unavailable ? 'inspections-unavailable' : 'inspections-error'}
         data-status={error.status} data-code={error.code ?? undefined}>
      <p>
        <strong>
          {error.status === 401 ? 'Your session ended.'
            : error.code === 'twin-not-configured' ? 'Inspection records are not set up on this deployment yet.'
            : unavailable ? 'Inspection records cannot be reached right now.'
            : 'The inspection records could not be loaded.'}
        </strong>
      </p>
      <p>{error.message}</p>
      <p>Nothing is shown rather than something out of date.</p>
      <button type="button" className="btn btn-secondary cond-btn" data-testid="inspections-retry" onClick={onRetry} disabled={retrying} aria-busy={retrying}>
        {retrying ? 'Trying again…' : 'Try again'}
      </button>
    </div>
  );
};

const Outcome: React.FC<{ result: AssignmentResult }> = ({ result }) => {
  const a = result.assignment;
  const what = result.requested_action === 'withdraw' ? 'The assignment was withdrawn. The professional can no longer submit inspections of this building or read its records.'
    : result.requested_action === 'renew' ? `A new time box was recorded: the assignment is valid until ${when(a.valid_until)}.`
    : `The professional is assigned until ${when(a.valid_until)}.`;
  return (
    <div className={`cond-alert ${result.requested_action !== 'withdraw' && !a.credential_in_force ? 'cond-alert--error' : 'cond-alert--ok'}`} role="status"
         data-testid="assignment-result" data-action={result.requested_action} data-credential-in-force={a.credential_in_force ? 'true' : 'false'}>
      <p>{what}</p>
      {result.requested_action !== 'withdraw' && (
        <p data-testid="assignment-result-credential">
          {a.credential_in_force
            ? 'The credential is verified by a designated reviewer and in force.'
            : 'The credential is NOT in force (not verified, or lapsed): the assignment is recorded, but nobody can submit an inspection on it until the credential is verified. Withdraw it if this was not the professional you meant.'}
        </p>
      )}
      {result.development_data && <p>{result.development_label ?? 'Development data'}: this is not a record about a real building or a real professional.</p>}
    </div>
  );
};

const Linked: React.FC<{ data: InspectionsLinked; token: string; propertyId: string }> = ({ data, token, propertyId }) => {
  const refresh = useRefreshInspections(propertyId);
  const [result, setResult] = useState<AssignmentResult | null>(null);
  const changed = (r: AssignmentResult) => { setResult(r); void refresh(); };
  const inspections = data.inspections ?? [];
  return (
    <>
      {result && <Outcome result={result} />}
      <AssignForm token={token} propertyId={propertyId} maxDays={data.max_assignment_days} onAssigned={changed} />
      <AssignmentsList token={token} propertyId={propertyId} assignments={data.assignments ?? []} maxDays={data.max_assignment_days} onChanged={changed} />
      <section className="cond-section" aria-labelledby="insp-list-title" data-testid="inspections-section">
        <h2 id="insp-list-title">Inspections ({inspections.length})</h2>
        <p className="cond-hint" data-testid="inspections-audited">
          This view was recorded at the building registry. Photos taken more than {data.gps_tolerance_m} m from the building are flagged.
        </p>
        {inspections.length === 0 ? (
          <p className="cond-empty" data-testid="inspections-empty">
            No inspection is recorded for this building. That is the absence of a record — not evidence of good condition.
          </p>
        ) : (
          <ul className="cond-submissions" data-testid="inspection-list">
            {inspections.map((i) => (
              <InspectionCard key={i.inspection_uid} token={token} propertyId={propertyId} inspection={i}
                              labels={data.evidence_states ?? {}} onChanged={() => { void refresh(); }} />
            ))}
          </ul>
        )}
      </section>
    </>
  );
};

const InspectionScreen: React.FC<{ token: string; propertyId: string }> = ({ token, propertyId }) => {
  const location = useLocation();
  const query = usePropertyInspections(token, propertyId);
  const title = (location.state as { title?: unknown } | null)?.title;
  const data = query.data;
  const linked = data && data.linked ? data : null;

  return (
    <div className="cond-page insp-page">
      <PageMeta title="Inspections & professionals" description="Assign an inspecting professional to the building of a listing and read its inspections." />
      <div className="cond-container">
        <nav className="insp-links" aria-label="Property owner area">
          <Link to="/stats" className="cond-back" data-testid="inspections-back">
            <Icon name="chevronLeft" size={14} />
            Back to dashboard
          </Link>
          <Link to={`/properties/${encodeURIComponent(propertyId)}/condition`} state={{ title }} className="cond-back" data-testid="inspections-to-condition">
            Building condition &amp; BIM
          </Link>
        </nav>

        <header className="cond-header">
          <h1>Inspections &amp; professionals</h1>
          <p className="cond-header__context" data-testid="inspections-property">
            {typeof title === 'string' && title ? <><strong>{title}</strong> · </> : null}
            Listing {propertyId}
            {linked?.wsp_id ? <> · Building {linked.wsp_id}</> : null}
          </p>

          {linked?.development_data && (
            <div className="cond-dev" data-testid="development-data">
              <span className="cond-dev__badge" data-testid="development-data-badge">
                {linked.development_label || 'Development data'}
              </span>
              {linked.development_note && <p data-testid="development-data-note">{linked.development_note}</p>}
            </div>
          )}

          <p className="cond-disclaimer" role="note" data-testid="inspections-disclaimer">
            {linked?.disclaimer || FALLBACK_DISCLAIMER}
          </p>
          <p className="cond-notice" data-testid="inspections-wording">{WORDING_NOTE}</p>
          {linked?.verification_note && <p className="cond-hint" data-testid="inspections-verification-note">{linked.verification_note}</p>}
        </header>

        {query.isLoading && (
          <p role="status" data-testid="inspections-loading">
            <RadarLoader size="sm" decorative inline />Loading the inspection records…
          </p>
        )}

        {query.isError && (
          <Refusal error={query.error} onRetry={() => { void query.refetch(); }} retrying={query.isFetching} />
        )}

        {!query.isError && data && !data.linked && (
          <div className="cond-alert cond-alert--info" data-testid="inspections-not-linked" data-link-status={data.link_status}>
            <p><strong>This listing is not linked to a building yet.</strong></p>
            <p>{data.not_linked.message}</p>
            <p>A professional is assigned to a building, so nobody can be assigned until the link exists.</p>
            {data.configured === false && (
              <p data-testid="inspections-not-configured">Inspection records are not set up on this deployment yet.</p>
            )}
          </div>
        )}

        {!query.isError && linked && <Linked data={linked} token={token} propertyId={propertyId} />}
      </div>
    </div>
  );
};

export default PropertyInspectionPage;
