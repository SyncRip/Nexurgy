// The modeling record of one operation: the stored record once it finished, otherwise GET …/engine — every 2 s in a
// visible tab while the operation runs, once in any other state. A failed read keeps the last record shown.
// A preview's final level may land after the request ended (RC-07): the server then writes it into the stored record,
// so a finished record that still names a pending / coarse preview is read again every 2 s until 60 s after the
// operation ended (server time; an operation that ended earlier is not read again). Only the record's preview
// references change that way; the operation's status is the operation's own and never moves back.

import { useCallback, useEffect, useState } from 'react';
import { AI_TERMINAL, type AiOperation } from '../../api/assistant';
import { getOperationEngine, modelingRecord, type ModelingRecord } from '../../api/cadTools';
import { isAbortError } from '../../api/client';
import type { PreviewRef } from '../../api/modelStage';
import { serverNow } from '../../api/serverClock';
import { wait, whenVisible } from '../progress/polling';

/** Operation kinds that always build a model, so their frozen tool policy applies (every root request freezes one);
 *  any other kind shows its record only once it stored one (a drawing request that modelled a part). */
export const ENGINE_KINDS: ReadonlySet<string> = new Set(['model_create', 'model_modify']);

const POLL_MS = 2000;
/** How long after the end a late preview level is waited for. */
export const LATE_PREVIEW_MS = 60_000;

/** A preview the record names that can still change (queued, or its coarse level only). */
function previewsChanging(record: ModelingRecord | null): boolean {
  if (!record) return false;
  return [...record.candidates, ...record.heals, ...record.diagnoses].some((x) => {
    const status = (x as { preview?: PreviewRef | null }).preview?.status;
    return status === 'pending' || status === 'coarse';
  });
}

export function useOperationEngine(op: Pick<AiOperation, 'id' | 'kind' | 'status' | 'request' | 'result' | 'finished_at'>) {
  const stored = modelingRecord(op.result?.engine);
  const tracked = !!op.request?.cad_tools && ENGINE_KINDS.has(op.kind);
  const running = op.status === 'running';
  const settled = AI_TERMINAL.has(op.status) && !!stored;
  // `after`: read once the operation had ended (the stored record, with any late preview level written into it)
  const [live, setLive] = useState<{ id: string; record: ModelingRecord; after: boolean } | null>(null);
  const [nonce, setNonce] = useState(0);
  const current = live?.id === op.id ? live : null;
  const shown = settled ? (current?.after && previewsChanging(stored) ? current.record : stored) : current?.record ?? stored;
  const until = Date.parse(op.finished_at ?? '') + LATE_PREVIEW_MS; // NaN without an end: never read late
  const late = settled && tracked && previewsChanging(shown) && serverNow() < until;

  useEffect(() => {
    if (!tracked || (settled && !late)) return;
    const ctrl = new AbortController();
    void (async () => {
      while (!ctrl.signal.aborted) {
        await whenVisible(ctrl.signal);
        if (ctrl.signal.aborted) return;
        try {
          const record = modelingRecord(await getOperationEngine(op.id, { signal: ctrl.signal }));
          if (record && !ctrl.signal.aborted) setLive({ id: op.id, record, after: settled });
        } catch (e) {
          if (ctrl.signal.aborted || isAbortError(e)) return;
        }
        if (!running && !(late && serverNow() < until)) return;
        await wait(POLL_MS, ctrl.signal);
      }
    })();
    return () => ctrl.abort();
  }, [op.id, tracked, settled, running, late, until, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { record: shown, reload };
}
