// 11-27-ux-first-minutes F3 (design §8, AC27): the next-step chips under a succeeded request's final reply, beside
// (never inside) the reply's follow-ups. The drawings chip sends a NEW request with its fixed text; the other two only
// bring the request's own not-checked coverage rows or its parameter panel into view. What applies is nextSteps.ts.
import { ArrowRight, Check, ListChecks, Loader2, SlidersHorizontal } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { AiConversationDetail, AiSendBody } from '../../api/assistant';
import { isApiError } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError } from './common';
import { afterBuildPlan, conversationRunning } from './DesignAfterBuild';
import type { GenerationJourney } from './journey';
import { newRequestId } from './model';
import { drawingsBody, drawingsText, nextSteps, type NextStep } from './nextSteps';
import './nextSteps.css';

/** Scroll the journey's `selector` into view and focus `focus` inside it (else the element itself). */
function reveal(from: HTMLElement | null, selector: string, focus: string | null): boolean {
  const journey = from?.closest('[data-journey-id]');
  const target = journey?.querySelector<HTMLElement>(selector);
  if (!target) return false;
  target.scrollIntoView?.({ block: 'center' });
  ((focus ? target.querySelector<HTMLElement>(focus) : null) ?? target).focus({ preventScroll: true });
  return true;
}

export function NextStepChips({ journey, detail }: { journey: GenerationJourney; detail: AiConversationDetail }) {
  const { t } = useI18n();
  const { store } = useAssistantSession();
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const attempt = useRef<AiSendBody | null>(null);
  const mounted = useRef(true);
  const titleId = useId();
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  const steps = nextSteps(journey, afterBuildPlan(journey, detail.operations));
  if (detail.conversation.archived || !steps.length) return null;
  const running = conversationRunning(detail.operations);
  const text = drawingsText(journey.root.request.text ?? '');

  const send = async () => {
    if (busy || running) return;
    // An unknown outcome replays the same body (one client_request_id); a refusal (4xx) makes the next send new.
    const body = attempt.current ?? drawingsBody(journey.root, newRequestId());
    attempt.current = body;
    setBusy(true);
    setError(null);
    try {
      await store.send(journey.root.conversation_id, body);
      attempt.current = null;
      if (mounted.current) setSent(body.text);
    } catch (e) {
      if (isApiError(e) && e.status >= 400 && e.status < 500) attempt.current = null;
      if (mounted.current) setError(e);
    } finally {
      if (mounted.current) setBusy(false);
    }
  };

  const chip = (step: NextStep) => {
    if (step.kind === 'drawings') {
      return <button key="drawings" type="button" className="btn sm fm-next-chip" data-next-step="drawings" title={t('fm.next.sends', { text })}
        disabled={busy || running || !!sent} onClick={() => void send()}>
        {busy ? <Loader2 aria-hidden className="spin-icon" /> : sent ? <Check aria-hidden /> : <ArrowRight aria-hidden />}
        {t('fm.next.drawings')}
      </button>;
    }
    if (step.kind === 'unchecked') {
      return <button key="unchecked" type="button" className="btn sm ghost fm-next-chip" data-next-step="unchecked"
        onClick={(e) => reveal(e.currentTarget, '[data-intent-coverage]', '.table-wrap')}>
        <ListChecks aria-hidden />{t('fm.next.unchecked', { n: step.count })}
      </button>;
    }
    return <button key="parameters" type="button" className="btn sm ghost fm-next-chip" data-next-step="parameters"
      onClick={(e) => reveal(e.currentTarget, '[data-parameter-panel]', 'input:not(:disabled)')}>
      <SlidersHorizontal aria-hidden />{t('fm.next.parameters', { n: step.count })}
    </button>;
  };

  const status = busy ? t('fm.next.sending') : sent ? t('fm.design.sent', { text: sent })
    : running && steps.some((s) => s.kind === 'drawings') ? t('fm.next.running') : '';
  return (
    <div className="fm-next" role="group" aria-labelledby={titleId} data-next-steps={steps.map((s) => s.kind).join(' ')}>
      <span id={titleId} className="fm-next-title">{t('fm.next.title')}</span>
      <div className="fm-next-list">{steps.map(chip)}</div>
      <p className={`fm-next-status small faint${status ? '' : ' sr-only'}`} role="status">{status}</p>
      <AsError error={error} />
    </div>
  );
}
