// One request at a time per control. The guard is a ref, not state: two clicks in the same tick send ONE request,
// and `busy` disables the control until the answer (or the failure) is in.
import { useCallback, useEffect, useRef, useState } from 'react';

export function useAction(): [boolean, (work: () => Promise<unknown>) => void] {
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const run = useCallback((work: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    void work().finally(() => { inFlight.current = false; if (alive.current) setBusy(false); });
  }, []);
  return [busy, run];
}
