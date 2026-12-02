// Where the requester's comparison opens (scoring E4 step 15): the assistant panel provides it; a card shows "Compare
// results" when its operation is the root of a request whose comparison is ready and waits for a mark
// (`GET /evaluations/requests?conversation_id=`), and a `?operation=<root>&compare=1` link (the `/todos` item, step 16)
// opens the panel at once. Hidden with the `evaluation` flag off (raw map, absent = off): no request, no notice, no panel.
// The list is read again when the conversation changes, when one of its operations ends, when the panel closes, and
// every minute while the page is visible (results arrive minutes after the request ends).

import { Scale } from 'lucide-react';
import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { gateState, useCapabilities } from '../../../api/capabilities';
import { isApiError } from '../../../api/client';
import { listCompareRequests } from '../../../api/evaluations';
import { Button } from '../../../components/ui/Button';
import { useI18n } from '../../../i18n/I18nProvider';
import { evaluationEnabled } from '../model';
import './notice.css';

const ComparePanel = lazy(() => import('./ComparePanel'));

/** How often the waiting list is read again while the page is visible. */
export const COMPARE_REFRESH_MS = 60_000;

interface CompareApi {
  /** Root operations whose comparison waits for the person's mark. */
  waiting: ReadonlySet<string>;
  open: (rootOpId: string) => void;
}

const CompareCtx = createContext<CompareApi | null>(null);
const NONE: ReadonlySet<string> = new Set();

export function CompareProvider({ conversationId, endedKey, linked = null, onLinkedClose, children }: {
  conversationId: string | null;
  /** Changes when an operation of the conversation ends (its results may now be waiting). */
  endedKey?: string;
  /** A root operation to open the panel for at once (`?operation=<root>&compare=1`); opened once per value. */
  linked?: string | null;
  /** Called when the panel opened from `linked` closes (the page drops `compare=1`). */
  onLinkedClose?: () => void;
  children: ReactNode;
}) {
  const on = evaluationEnabled(gateState(useCapabilities()));
  const [waiting, setWaiting] = useState<ReadonlySet<string>>(NONE);
  const [openRoot, setOpenRoot] = useState<string | null>(null);
  const seq = useRef(0);
  const openedLink = useRef<string | null>(null);

  const refresh = useCallback(() => {
    const n = ++seq.current;
    if (!on || !conversationId) {
      setWaiting(NONE);
      return;
    }
    listCompareRequests(conversationId).then(
      (out) => { if (n === seq.current) setWaiting(new Set(out.items.map((i) => i.root_op_id))); },
      (e: unknown) => { if (n === seq.current && isApiError(e) && e.status === 404) setWaiting(NONE); },
    );
  }, [on, conversationId]);

  useEffect(() => { refresh(); }, [refresh, endedKey]);

  useEffect(() => {
    if (!on || !conversationId) return;
    let handle: number | null = null;
    const start = () => { if (handle === null) handle = window.setInterval(refresh, COMPARE_REFRESH_MS); };
    const stop = () => { if (handle !== null) { window.clearInterval(handle); handle = null; } };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') { refresh(); start(); } else stop();
    };
    if (document.visibilityState === 'visible') start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => { stop(); document.removeEventListener('visibilitychange', onVisibility); };
  }, [on, conversationId, refresh]);

  useEffect(() => {
    if (!on || !linked) {
      if (!linked) openedLink.current = null;
      return;
    }
    if (openedLink.current === linked) return;
    openedLink.current = linked;
    setOpenRoot(linked);
  }, [on, linked]);

  const close = () => {
    const fromLink = openRoot !== null && openRoot === linked;
    setOpenRoot(null);
    refresh();
    if (fromLink) onLinkedClose?.();
  };

  const api = useMemo<CompareApi>(() => ({ waiting: on ? waiting : NONE, open: setOpenRoot }), [on, waiting]);
  return (
    <CompareCtx.Provider value={api}>
      {children}
      {on && openRoot && (
        <Suspense fallback={null}>
          <ComparePanel key={openRoot} rootOpId={openRoot} onClose={close} />
        </Suspense>
      )}
    </CompareCtx.Provider>
  );
}

/** "Compare results" on the card of a request whose comparison waits for the person's mark; nothing otherwise, also
 * outside a `CompareProvider`. */
export function CompareNotice({ opId }: { opId: string }) {
  const ctx = useContext(CompareCtx);
  const { t } = useI18n();
  if (!ctx || !ctx.waiting.has(opId)) return null;
  return (
    <div className="callout info slim as-compare-notice" data-compare-notice={opId}>
      <Scale aria-hidden />
      <span className="grow">{t('eval.cmp.notice')}</span>
      <Button size="sm" onClick={() => ctx.open(opId)}>{t('eval.cmp.open')}</Button>
    </div>
  );
}
