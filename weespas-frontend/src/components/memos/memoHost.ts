// Where the app-wide ("everywhere") memos are shown. By default they float under the navigation (MemoBar, mounted in
// App). A page that shows memos INLINE — the business workspace — claims them while it is mounted, and the floating bar
// stands down: a floating memo must never cover the page's own controls (found by the storefront acceptance browser
// journey, 2026-12-19: it covered the workspace memo's own close button and its call-to-action).
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';

interface MemoHost {
  /** Pages that currently show the app-wide memos inline. */
  inlineClaims: number;
  claim: () => () => void;
}

const MemoHostContext = createContext<MemoHost>({ inlineClaims: 0, claim: () => () => undefined });

export function MemoHostProvider({ children }: { children: React.ReactNode }) {
  const [inlineClaims, setClaims] = useState(0);
  const claim = useCallback(() => {
    setClaims((n) => n + 1);
    return () => setClaims((n) => Math.max(0, n - 1));
  }, []);
  const value = useMemo(() => ({ inlineClaims, claim }), [inlineClaims, claim]);
  return React.createElement(MemoHostContext.Provider, { value }, children);
}

/** Called by a page that renders the app-wide memos itself, for as long as it is mounted. */
export function useClaimEverywhereMemos(): void {
  const { claim } = useContext(MemoHostContext);
  useEffect(() => claim(), [claim]);
}

/** True when some mounted page shows the app-wide memos inline (the floating bar then renders nothing). */
export function useEverywhereMemosClaimed(): boolean {
  return useContext(MemoHostContext).inlineClaims > 0;
}
