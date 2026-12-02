// RC10-A02..A04: a request's clock from its server events (server: services/run_progress.request_timings) — what it
// does now and for how long, its time since it was accepted and, for a retry, since the first send of the chain. The
// clock stops at the request's terminal. Never a percentage, never a phase the server has no event for.
// 11-27-ux-first-minutes A (AC1): above the clock line, a main-agent request's usual steps (requestSkeleton.ts) as chips,
// planned ones muted under the label "Usual steps"; each step current or done only from a server event; under them, from
// the design's adoption until the assembly step starts, its planned parts (AC8). Under the
// clock line (AC3), the server's estimate of the whole request (`timing.estimate`), labelled an estimate: its range and
// how many finished requests it rests on, "taking longer than estimated" with what it does now once past the upper
// bound (on the clock's 1 s tick), or why there is none. The estimate never moves the clock.

import { CheckCircle2, CircleDashed, CircleDot, MinusCircle, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import type { AiOperation, AiRequestActivity, AiRequestTiming } from '../../api/assistant';
import type { RunProgress } from '../../api/progress';
import { Chip, type Tone } from '../../components/ui/Badges';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { opKindLabel } from '../assistant/common';
import { PartList } from '../assistant/stage/PartList';
import { partRows, type PlannedPart } from '../assistant/stage/partRows';
import { stageLabel } from '../engines/labels';
import { nodeTypeLabel } from '../workflow/labels';
import { formatDuration } from '../workflow/model';
import { purposeLabel, translated } from './labels';
import { estimateLine, requestClock, type EstimateLine, type RequestClockView } from './model';
import { requestRootOf, requestSkeleton, skeletonPlan, type RequestSkeleton, type SkeletonState } from './requestSkeleton';
import { useServerNow } from './useServerNow';
import './progress.css';

/** `op` / `operations`: the operation whose card shows the clock and the conversation's operations, for the request's
 * usual steps (a main-agent request only); `progress`: the run that card polls (an assembly child's stages). */
export function RequestClock({ timing, op, operations = [], progress = null }: {
  timing: AiRequestTiming | null | undefined;
  op?: AiOperation;
  operations?: readonly AiOperation[];
  progress?: RunProgress | null;
}) {
  const { t } = useI18n();
  const now = useServerNow(!!timing && !timing.terminal_at);
  if (!timing) return null;
  const clock = requestClock(timing, now);
  const root = op ? requestRootOf(op, operations) : null;
  const skeleton = root ? requestSkeleton(root, operations, timing, progress) : null;
  const planned = root && skeleton ? skeletonPlan(root, operations) : null;
  const estimate = estimateLine(timing, now);
  return (
    <>
      {skeleton && <SkeletonRow skeleton={skeleton} />}
      {planned && <PlannedParts planned={planned} />}
      <span className="req-clock" role="timer" aria-live="off">
        {clock.activity && (
          <span className="req-clock-act">{t('as.clock.since', { what: activityText(t, clock.activity), d: formatDuration(clock.activity.forMs) })}</span>
        )}
        <span>{t(clock.stopped ? 'as.clock.took' : 'as.clock.elapsed', { d: formatDuration(clock.elapsedMs) })}</span>
        {clock.totalMs !== null && <span>{t('as.clock.chain', { n: clock.attempt, d: formatDuration(clock.totalMs) })}</span>}
      </span>
      {/* "no estimate" only where the request is known to be a main agent's (its usual steps show): no other has one */}
      {estimate && (estimate.kind !== 'none' || skeleton) && <EstimateRow line={estimate} activity={clock.activity} />}
    </>
  );
}

/** The estimate line: "Estimated 3–6 min · based on 12 similar requests" (seconds under 2 min), "Taking longer than
 * estimated · now: …", or "No estimate yet (fewer than 5 similar requests finished)". */
function EstimateRow({ line, activity }: { line: EstimateLine; activity: RequestClockView['activity'] }) {
  const { t } = useI18n();
  let text: string;
  if (line.kind === 'range') {
    const range = line.low === line.high ? String(line.high) : `${line.low}–${line.high}`;
    text = t(line.unit === 'min' ? 'fm.est.min' : 'fm.est.s', { range, n: line.n });
  } else if (line.kind === 'over') {
    text = activity ? t('fm.est.over', { what: activityText(t, activity) }) : t('fm.est.overIdle');
  } else {
    text = t('fm.est.none');
  }
  return <span className={`req-estimate is-${line.kind}`} data-estimate={line.kind}>{text}</span>;
}

const SKEL_TONE: Record<SkeletonState, Tone> = { planned: 'pending', current: 'accent', done: 'ok', skipped: 'stale', stopped: 'err' };
const SKEL_ICON: Record<SkeletonState, ReactNode> = {
  planned: <CircleDashed aria-hidden />, current: <CircleDot aria-hidden />, done: <CheckCircle2 aria-hidden />,
  skipped: <MinusCircle aria-hidden />, stopped: <XCircle aria-hidden />,
};

/** The usual steps as one row of chips: each step's fixed name, its state as icon and colour, and in words for screen
 * readers and on hover. */
function SkeletonRow({ skeleton }: { skeleton: RequestSkeleton }) {
  const { t } = useI18n();
  return (
    <div className="req-skeleton" data-single={skeleton.single || undefined}>
      <span className="req-skeleton-label" aria-hidden>{t('fm.skel.label')}</span>
      <ol className="req-skeleton-steps" aria-label={t('fm.skel.label')}>
        {skeleton.steps.map((s) => {
          const state = t(`fm.skel.state.${s.state}`);
          return (
            <li key={s.id} className={`req-skel-step is-${s.state}`} data-step={s.id} data-state={s.state}
              aria-current={s.state === 'current' ? 'step' : undefined}>
              <Chip tone={SKEL_TONE[s.state]} icon={SKEL_ICON[s.state]} title={state}>
                {t(`fm.skel.step.${s.id}`)}<span className="sr-only"> · {state}</span>
              </Chip>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** Under the chips, from the design's adoption until the assembly step starts (design §3.1, AC8): "Parts 0/N ·
 * Planned" with the planned part list collapsible under it. Every row reads planned; nothing here comes from a run. */
function PlannedParts({ planned }: { planned: readonly PlannedPart[] }) {
  const { t } = useI18n();
  const view = partRows(planned, null, 0);
  const line = `${t('fm.parts.count', { done: view.done, total: view.total })} · ${t('fm.parts.state.planned')}`;
  return (
    <details className="part-head-list req-skeleton-plan" data-planned-parts={view.total}>
      <summary className="small">{line}</summary>
      <PartList rows={view.rows} label={t('fm.parts.list', { n: view.total })} />
    </details>
  );
}

/** "Model request · design planner": the kind, then what it works on (each source names its own detail). */
function activityText(t: TFunction, a: Pick<AiRequestActivity, 'kind' | 'detail' | 'source'>): string {
  const kind = t(`as.clock.kind.${a.kind}`);
  const detail = activityDetail(t, a);
  return detail ? `${kind} · ${detail}` : kind;
}

function activityDetail(t: TFunction, a: Pick<AiRequestActivity, 'kind' | 'detail' | 'source'>): string | null {
  const d = a.detail;
  if (!d) return null;
  if (a.kind === 'model_call') return d === 'orchestrator' ? t('team.role.manager') : purposeLabel(t, d);
  if (a.kind === 'tool_step') return translated(t, `as.orch.tool.${d}`, translated(t, `as.consulted.tool.${d}`, d));
  if (a.kind === 'retry_wait') return t('as.clock.waitS', { s: d });
  if (a.source === 'node_attempt') return nodeTypeLabel(t, d);
  if (a.source === 'engine') return stageLabel(t, d);
  return opKindLabel(t, d);
}
