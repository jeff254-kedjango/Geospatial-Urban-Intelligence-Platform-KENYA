// Property documents a visitor may open — client of weespas/routers/property_documents.py (reader side only).
//
//   GET /properties/{id}/documents            the documents THIS caller may open (public ones of an active listing,
//                                             plus "interested users only" ones for an eligible interested user)
//   GET /properties/{id}/documents/{doc}/file the file (served as an attachment, from private storage)
//
// The owner chooses who sees each document (PRIV-PROP-02) and the server applies that choice — this client decides
// nothing: what it is not given, it does not show. A refusal and a missing document are the same 404 by design.
import { API_BASE_URL, fetchJson } from './config';

export type DocumentKind = 'floor_plan' | 'building_plan' | 'other';

export interface PropertyDocument {
  id: string;
  kind: DocumentKind;
  title: string | null;
  mime_type: string;
  file_size: number;
  /** Why this caller may open it (absent in the listing OWNER's view, which carries `visibility` instead). */
  access?: 'public' | 'interested';
  /** The owner's view also names deleted documents, flagged — they have no file (the download is a 404). */
  deleted?: boolean;
}

/** The image types the service stores (it checks the file's signature on upload); a PDF is offered as a file. */
export const DOCUMENT_IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp'] as const;
export const isImageDocument = (doc: Pick<PropertyDocument, 'mime_type'>): boolean =>
  (DOCUMENT_IMAGE_TYPES as readonly string[]).includes(doc.mime_type);

const bearer = (token: string | null | undefined): HeadersInit | undefined => (token ? { Authorization: `Bearer ${token}` } : undefined);
const enc = encodeURIComponent;

export function listPropertyDocuments(propertyId: string, token?: string | null): Promise<PropertyDocument[]> {
  return fetchJson<PropertyDocument[]>(`${API_BASE_URL}/properties/${enc(propertyId)}/documents`, { headers: bearer(token) });
}

/** The file, as a Blob typed by what the SERVER declared — and only if that is the type the list announced. */
export async function fetchPropertyDocumentFile(propertyId: string, doc: PropertyDocument, token?: string | null): Promise<Blob> {
  const response = await fetch(`${API_BASE_URL}/properties/${enc(propertyId)}/documents/${enc(doc.id)}/file`, {
    credentials: 'include', headers: bearer(token),
  });
  if (!response.ok) throw new Error(`Document not available (${response.status})`);
  const declared = (response.headers.get('content-type') ?? '').split(';')[0].trim().toLowerCase();
  if (declared !== doc.mime_type) throw new Error('Document type mismatch');
  return response.blob();
}
