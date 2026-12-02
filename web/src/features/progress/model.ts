// Pure helpers of the execution-process view (no React): status tones, what is open by default, the one-line summary.
// Design: .trellis/tasks/10-17-agent-progress-visibility/design.md §3.

import type { AiOperation, AiRequestActivity, AiRequestTiming } from '../../api/assistant';
import type { ProgressAssumption, ProgressStage, ProgressUnit, RunProgress, UsageBreakdown } from '../../api/progress';
import type { Tone } from '../../components/ui/Badges';
import type { TFunction } from '../../i18n/I18nProvider';
import { durationBetween } from '../workflow/model';

const TERMINAL = new Set(['succeeded', 'failed', 'partial', 'cancelled']);
const STAGE_ACTIVE = new Set(['ready', 'running', 'waiting_human']);
const UNIT_FAILED = new Set(['failed', 'blocked', 'needs_clarification']);

export const isTerminalProgress = (p: RunProgress | null | undefined): boolean => !!p && TERMINAL.has(p.status);

export function stageTone(status: string): Tone {
  if (status === 'succeeded') return 'ok';
  if (status === 'failed') return 'err';
  if (status === 'waiting_human') return 'warn';
  if (STAGE_ACTIVE.has(status)) return 'accent';
  return 'pending';
}

export function unitTone(status: string): Tone {
  if (status === 'built' || status === 'done') return 'ok';
  if (status === 'failed') return 'err';
  if (UNIT_FAILED.has(status)) return 'warn';
  if (status === 'pending') return 'accent';
  return 'pending';
}

export const unitFailed = (u: ProgressUnit): boolean => UNIT_FAILED.has(u.status);

/** A stage is shown open while it runs or when it (or one of its units) failed; finished stages stay closed. */
export function stageOpenByDefault(s: ProgressStage): boolean {
  return STAGE_ACTIVE.has(s.status) || s.status === 'failed' || s.units.some(unitFailed);
}

/** The whole view starts open while the run is active or when it failed; a successful run reads as one line. */
export function openByDefault(p: RunProgress): boolean {
  if (!isTerminalProgress(p)) return true;
  return p.status !== 'succeeded' || p.stages.some((s) => s.status === 'failed' || s.units.some(unitFailed));
}

/** Elapsed time of a stage or the run; `now` advances it while it runs. */
export function elapsedMs(item: { started_at: string | null; finished_at: string | null }, now: number): number | null {
  return durationBetween(item.started_at, item.finished_at, now);
}

export interface ProgressSummary {
  parts: number;
  partsBuilt: number;
  calls: number;
  failedCalls: number;
  tokens: TokenUsage;
  /** RC11-A05: the whole request (main-agent turns, other runs) when it made calls beyond this run. */
  request: { calls: number; tokens: TokenUsage } | null;
  assumptions: number;
  /** RC08-A03: the checks Turbo skipped, by name (the view names the layers they belong to). */
  checksSkipped: string[];
}

export function summarize(p: RunProgress): ProgressSummary {
  const decisions = p.stages.flatMap((s) => [...s.decisions, ...s.units.flatMap((u) => u.decisions)]);
  const r = p.request_usage;
  return {
    parts: p.totals.units,
    partsBuilt: p.totals.units_built,
    calls: p.totals.calls,
    failedCalls: p.totals.failed_calls,
    tokens: usageFromBreakdown(p.totals.usage),
    request: r && r.calls > p.totals.calls ? { calls: r.calls, tokens: usageFromBreakdown(r) } : null,
    assumptions: decisions.filter((d) => d.kind === 'assumption' && !isLegacyModelNote(d)).length,
    checksSkipped: [...new Set(decisions.flatMap((d) => (d.kind === 'check_skipped' ? d.checks : [])))],
  };
}

/** Units worth listing: part definitions always; other units (spec chunks …) only when they called a model. */
export function visibleUnits(s: ProgressStage): ProgressUnit[] {
  return s.units.filter((u) => u.kind === 'definition' || u.kind === 'model' || unitFailed(u) || (u.calls?.count ?? 0) > 0);
}

/** Failed units remain visible even beyond the compact preview limit. */
export function previewUnits(units: ProgressUnit[], limit: number): ProgressUnit[] {
  return units.filter((u, index) => index < limit || unitFailed(u));
}

/** RC11-A05: the input and output tokens the provider reported, each summed apart (server trace.Usage known_in /
 *  known_out), apart from the calls whose count is unknown (never 0) or only a worst-case estimate (never known usage).
 *  A count is null when its sum is 0 while some call left it out (unknown, never a reported 0). */
export interface TokenUsage {
  knownIn: number | null;
  knownOut: number | null;
  unknownCalls: number;
  estimatedCalls: number;
}

export function usageFromBreakdown(u: UsageBreakdown): TokenUsage {
  const gaps = u.unknown_calls > 0 || u.estimated_calls > 0;
  const known = (sum: number) => (sum === 0 && gaps ? null : sum);
  return { knownIn: known(u.known_in), knownOut: known(u.known_out), unknownCalls: u.unknown_calls, estimatedCalls: u.estimated_calls };
}

/** The reported input plus output tokens; null while either is unknown (never a partial sum). */
export function knownTotal(u: TokenUsage): number | null {
  return u.knownIn === null || u.knownOut === null ? null : u.knownIn + u.knownOut;
}

/** "unknown: 2 calls, Estimated: 1 calls": the calls kept apart from the reported tokens; null when there are none. */
function usageApart(t: TFunction, u: TokenUsage): string | null {
  const parts = [
    u.unknownCalls ? `${t('cad.run.unknown')}: ${t('prog.unit.calls', { n: u.unknownCalls })}` : null,
    u.estimatedCalls ? `${t('as.label.estimated')}: ${t('prog.unit.calls', { n: u.estimatedCalls })}` : null,
  ].filter(Boolean);
  return parts.length ? parts.join(', ') : null;
}

/** RC11-A05: tokens in words — the reported input and output apart (a count no call reported is unknown, never 0), then
 *  the calls kept apart; `none` when nothing was reported. The progress line and the budget meter both read it. */
export function usageText(t: TFunction, u: TokenUsage, num: (n: number) => string, none: string): string {
  const n = (v: number | null) => (v === null ? t('cad.run.unknown') : num(v));
  const lead = u.knownIn === null && u.knownOut === null ? none : t('ax.ev.tokens', { in: n(u.knownIn), out: n(u.knownOut) });
  const apart = usageApart(t, u);
  return apart ? `${lead} (${apart})` : lead;
}

/** Older modeling replies stored plain explanatory text, without making a structured AI decision. */
export function isLegacyModelNote(a: ProgressAssumption): boolean {
  return !!(a.basis || a.text) && !a.subject && !a.field && a.adopted == null && !a.author && !a.unit
    && !a.trigger && !a.state && a.confirmation == null && a.replaced_by == null && !a.problems?.length
    && !a.affected?.length && !a.alternatives?.length && !a.sources?.length;
}

export interface DisclosureState {
  identity: string;
  status: string;
  failures: string[];
  open: boolean;
}

/** Ordinary snapshots preserve the person's choice; a new failure or lifecycle transition resets the default. */
export function reconcileDisclosure(previous: DisclosureState | null, next: Omit<DisclosureState, 'open'>, defaultOpen: boolean): DisclosureState {
  if (!previous || previous.identity !== next.identity || previous.status !== next.status) return { ...next, open: defaultOpen };
  if (next.failures.join('\n') === previous.failures.join('\n')) return previous;
  return { ...next, open: previous.open || next.failures.some((key) => !previous.failures.includes(key)) };
}

export function stageFailures(stage: ProgressStage): string[] {
  return [
    ...(stage.status === 'failed' ? [stage.node_id] : []),
    ...stage.units.filter(unitFailed).map((u) => `${stage.node_id}/${u.key}/${u.status}`),
  ];
}

export function progressDisclosure(previous: DisclosureState | null, runId: string, p: RunProgress | null, active: boolean): DisclosureState {
  return reconcileDisclosure(previous, {
    identity: runId,
    status: p?.status ?? (active ? 'running' : 'unknown'),
    failures: p?.stages.flatMap(stageFailures) ?? [],
  }, p ? openByDefault(p) : active);
}

/** The work-unit key without its kind ("spec_chunk:2" → "2"). */
export function unitIndex(key: string): string {
  const i = key.indexOf(':');
  return i < 0 ? '' : key.slice(i + 1);
}

/** "12.3k" style token counts. */
export function compactTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 100_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return `${Math.round(n / 1000)}k`;
}

/** An adopted value as people read it: lists as "(4, 324, 0)", objects as "key: value" pairs, numbers trimmed. */
export function valueText(v: unknown): string {
  if (v === null || v === undefined) return '';
  if (Array.isArray(v)) return `(${v.map(valueText).join(', ')})`;
  if (typeof v === 'object') return Object.entries(v as Record<string, unknown>).map(([k, x]) => `${k}: ${valueText(x)}`).join(', ');
  if (typeof v === 'number') return String(+v.toFixed(3));
  return String(v);
}

// ─── RC10: the request clock ────────────────────────────────────────────────

/** The clock of the request `op` counts for (`request_operation_id`). */
export function requestTimingOf(op: Pick<AiOperation, 'timing' | 'request_operation_id'>, operations: readonly Pick<AiOperation, 'id' | 'timing'>[]): AiRequestTiming | null {
  if (op.timing) return op.timing;
  const id = op.request_operation_id;
  return (id ? operations.find((o) => o.id === id)?.timing : null) ?? null;
}

export interface RequestClockView {
  /** This request's time since it was accepted (to its terminal once it ended). */
  elapsedMs: number;
  /** A retry: the chain's time since the first send; null for a first request. */
  totalMs: number | null;
  attempt: number;
  /** What it does now and for how long; null once it ended or while nothing of it runs. */
  activity: (AiRequestActivity & { forMs: number }) | null;
  stopped: boolean;
}

/** RC10-A02..A04: a request's clock at the server's time `now`, from its server events only: stopped at the terminal. */
export function requestClock(timing: AiRequestTiming, now: number): RequestClockView {
  const end = timing.terminal_at;
  return {
    elapsedMs: durationBetween(timing.accepted_at, end, now) ?? 0,
    totalMs: timing.chain.attempt > 1 ? durationBetween(timing.chain.accepted_at, end, now) : null,
    attempt: timing.chain.attempt,
    activity: !end && timing.activity ? { ...timing.activity, forMs: durationBetween(timing.activity.since, null, now) ?? 0 } : null,
    stopped: !!end,
  };
}

/** 11-27-ux-first-minutes A (AC3): the estimate line under a request's clock. `range`: the server's estimate in minutes
 * (in seconds while its upper bound is under 2 min) and how many finished requests it is based on; `over`: the request
 * has run past that upper bound (the line names what it does now); `none`: a working request without an estimate
 * (fewer than 5 finished requests of its kind). */
export type EstimateLine =
  | { kind: 'range'; unit: 'min' | 's'; low: number; high: number; n: number }
  | { kind: 'over' }
  | { kind: 'none' };

/** The estimate line at the server's time `now`; null once the request ended or while nothing of it runs (it waits
 * for the person). Never a percentage and never part of the clock: the clock's own figures stay server events. It is
 * `over` once the elapsed time passes `high_s` or, in minutes, the upper bound shown (`high` min, rounded, up to 30 s
 * below `high_s`) when that comes first: the line never shows a bound the clock beside it has passed. */
export function estimateLine(timing: AiRequestTiming, now: number): EstimateLine | null {
  if (timing.terminal_at) return null;
  const e = timing.estimate;
  if (!e) return timing.activity ? { kind: 'none' } : null;
  const seconds = e.high_s < 120;
  const low = seconds ? e.low_s : Math.max(1, Math.round(e.low_s / 60));
  const high = seconds ? e.high_s : Math.max(low, Math.round(e.high_s / 60));
  if ((durationBetween(timing.accepted_at, null, now) ?? 0) > Math.min(e.high_s, seconds ? e.high_s : high * 60) * 1000) return { kind: 'over' };
  return { kind: 'range', unit: seconds ? 's' : 'min', low, high, n: e.n };
}
