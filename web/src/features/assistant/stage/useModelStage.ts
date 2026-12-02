// When the full assistant shows the model stage (MS-R01): automatically when a model / surface / assembly operation of
// the current conversation starts (unless the person turned the automatic switch off), on demand from the header for
// the newest one (replay), never for operations that had already finished when the conversation was opened.
// Only while the server's `model_stage` flag is on.

import { useCallback, useEffect, useRef, useState } from 'react';
import type { AiConversationDetail, AiOperation } from '../../../api/assistant';
import { useCapabilities } from '../../../api/capabilities';
import { stageEnabled } from '../../../api/modelStage';
import { useStageAutoPref } from '../../../prefs/stagePrefs';
import { finishedStageOps, latestStageOp, newlyStarted } from './events';

const phone = () => typeof window !== 'undefined' && !!window.matchMedia?.('(max-width: 767px)').matches;

export interface ModelStageState {
  /** The operation on stage (null: the ordinary chat layout). */
  op: AiOperation | null;
  /** Opens the newest stage-worthy operation; null when there is none (or the flag is off). */
  open: (() => void) | null;
  close: () => void;
  auto: boolean;
  setAuto: (on: boolean) => void;
  chatOpen: boolean;
  toggleChat: () => void;
}

export function useModelStage(detail: AiConversationDetail | null, active: boolean): ModelStageState {
  const caps = useCapabilities();
  const enabled = active && stageEnabled(caps);
  const [auto, setAuto] = useStageAutoPref();
  const [opId, setOpId] = useState<string | null>(null);
  const [chatOpen, setChatOpen] = useState(() => !phone());
  const seen = useRef<{ conv: string; ids: Set<string> } | null>(null);

  useEffect(() => {
    if (!enabled || !detail) return;
    if (seen.current?.conv !== detail.conversation.id) {
      seen.current = { conv: detail.conversation.id, ids: finishedStageOps(detail.operations) };
      setOpId(null);
    }
    const started = newlyStarted(detail.operations, seen.current.ids);
    if (started && auto) {
      setOpId(started.id);
      setChatOpen(!phone());
    }
  }, [enabled, detail, auto]);

  const latest = enabled && detail ? latestStageOp(detail.operations) : null;
  const latestId = latest?.id ?? null;
  const open = useCallback(() => { if (latestId) setOpId(latestId); }, [latestId]);
  const close = useCallback(() => setOpId(null), []);
  const toggleChat = useCallback(() => setChatOpen((v) => !v), []);
  const op = enabled && opId ? detail?.operations.find((o) => o.id === opId) ?? null : null;
  return { op, open: latestId ? open : null, close, auto, setAuto, chatOpen, toggleChat };
}
