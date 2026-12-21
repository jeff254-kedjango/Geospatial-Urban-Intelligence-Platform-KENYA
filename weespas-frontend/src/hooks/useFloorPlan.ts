// useFloorPlan — the floor plan of a listing, for the card's "Floor plan" label.
//
// Nothing is asked until `enabled` (the visitor pointed at, focused or tapped the label): a page of cards costs no
// document request. Then ONE list call says whether this visitor may open a floor plan; if it is an image the file is
// fetched too. Both answers are cached, so pointing at the same card again costs nothing.
import { useQuery } from '@tanstack/react-query';
import { useAuth } from '../context/AuthContext';
import {
  fetchPropertyDocumentFile, isImageDocument, listPropertyDocuments, type PropertyDocument,
} from '../api/propertyDocuments';

export interface FloorPlan {
  doc: PropertyDocument;
  /** The file — present for an image plan and for a PDF alike. */
  file: Blob;
  isImage: boolean;
}

export type FloorPlanState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'none' }
  | { status: 'error' }
  | { status: 'ready'; plan: FloorPlan };

const STALE_MS = 5 * 60_000;

export function useFloorPlan(propertyId: string, enabled: boolean): FloorPlanState {
  const { token } = useAuth();
  const query = useQuery<FloorPlan | null, Error>({
    queryKey: ['floor-plan', propertyId, token ?? null],
    queryFn: async () => {
      const docs = await listPropertyDocuments(propertyId, token);
      // (the owner's own list also names deleted plans, flagged: they have no file and are never offered)
      const plans = docs.filter((d) => d.kind === 'floor_plan' && d.deleted !== true);
      const doc = plans.find(isImageDocument) ?? plans[0];
      if (!doc) return null;
      const file = await fetchPropertyDocumentFile(propertyId, doc, token);
      return { doc, file, isImage: isImageDocument(doc) };
    },
    enabled,
    staleTime: STALE_MS,
    gcTime: 2 * STALE_MS,
    refetchOnWindowFocus: false,
    retry: false,
  });
  if (!enabled && !query.data && !query.isError) return { status: 'idle' };
  if (query.isError) return { status: 'error' };
  if (query.data === undefined) return { status: 'loading' };
  if (query.data === null) return { status: 'none' };
  return { status: 'ready', plan: query.data };
}
