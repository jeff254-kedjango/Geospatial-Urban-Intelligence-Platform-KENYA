// Object URLs (URL.createObjectURL) hold their Blob in memory until they are revoked. A component that keeps a LIST
// of them (upload previews) must revoke whatever is in the list WHEN IT UNMOUNTS — read at unmount time: an effect
// with an empty dependency list that closes over the state sees only the list of the first render (empty), and
// revokes nothing (found in EditPropertyModal, 2026-12-22, M13-H19).
import { useEffect, useRef } from 'react';

export function useRevokeOnUnmount(urls: readonly string[]): void {
  const latest = useRef(urls);
  latest.current = urls;
  useEffect(() => () => { latest.current.forEach((u) => URL.revokeObjectURL(u)); }, []);
}
