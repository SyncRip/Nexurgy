import type { ProgressError, ProgressStage, ProgressUnitBudget } from '../../api/progress';
import { shortTime } from '../../domain/format';
import { hasKey } from '../../i18n/core';
import type { TFunction } from '../../i18n/I18nProvider';
import { codeText } from '../cad/ResultState';
import { unitIndex } from './model';
import { formatDuration } from '../workflow/model';
import { nodeErrorText } from '../workflow/labels';

export const translated = (t: TFunction, key: string, fallback: string, vars?: Record<string, string | number>) => hasKey(key) ? t(key, vars) : fallback;

export function purposeLabel(t: TFunction, purpose: string | null): string {
  if (!purpose) return t('cad.run.unknown');
  const key = `prog.purpose.${purpose}`;
  if (hasKey(key)) return t(key);
  if (purpose.endsWith('_repair')) return t('prog.purpose.repair', { purpose: purposeLabel(t, purpose.slice(0, -7)) });
  return translated(t, `core.purpose.${purpose}`, purpose);
}

export function unitLabel(t: TFunction, key: string, kind = key.split(':')[0]): string {
  if (kind === 'definition') return unitIndex(key);
  return translated(t, `prog.kind.${kind}`, key, { n: unitIndex(key) });
}

export function failureLabel(t: TFunction, error: { diagnostic_code?: string | null; code?: string | null; failure_class?: string | null;
  message?: string | null; checker_stage?: string | null }): string {
  const diagnostic = `diag.code.${error.diagnostic_code ?? ''}`;
  if (hasKey(diagnostic)) return t(diagnostic);
  const label = translated(t, `cad.fclass.${error.failure_class ?? ''}`, nodeErrorText(t, error.code ?? undefined, error.message ?? undefined));
  const stage = `cad.checker.stage.${error.checker_stage ?? ''}`;
  return hasKey(stage) ? t('cad.checker.withStage', { label, stage: t(stage) }) : label;
}

const secs = (v: number | null | undefined) => (v == null ? '—' : formatDuration(v * 1000));

/** K3 / K4: a part definition's own CAD time in lines — used of cap (+ extensions) and what is left, the latest window and
 * the layer that bounded it (or the open execution), then each extension with where it came from. AC40: while it runs,
 * the settled time, the server's estimate of the running time and of what is left ("deadline reached" at 0), marked as
 * an estimate; from an older server without the estimate, the settled figures said to be settled. */
export function unitBudgetLines(t: TFunction, b: ProgressUnitBudget | null | undefined): string[] {
  if (!b) return [];
  const total = b.cap_s == null ? null : b.cap_s + (b.extended_s || 0);
  const bound = b.bound ? translated(t, `prog.budget.bound.${b.bound}`, b.bound) : '—';
  const live = b.running_since && b.elapsed_open_s != null && b.remaining_live_s != null;
  return [
    live ? t('prog.budget.live', { used: secs(b.used_s), running: secs(b.elapsed_open_s), total: secs(total),
      remaining: b.remaining_live_s! > 0 ? t('prog.budget.liveLeft', { remaining: secs(b.remaining_live_s) }) : t('prog.budget.deadline') })
      : t(b.running_since ? 'prog.budget.lineSettled' : 'prog.budget.line', { used: secs(b.used_s), total: secs(total), remaining: secs(b.remaining_s) }),
    ...(b.running_since ? [t('prog.budget.running', { since: shortTime(b.running_since), window: secs(b.window_s) })]
      : b.window_s != null ? [t('prog.budget.window', { window: secs(b.window_s), bound })] : []),
    ...b.extensions.map((e) => t('prog.budget.ext', { seq: e.seq, seconds: secs(e.seconds),
      source: translated(t, `prog.budget.source.${e.source}`, String(e.source)) })),
  ];
}

/** K7: the limit a failure ran into, in numbers ('' when none was involved). */
export function budgetStopText(t: TFunction, e: ProgressError | null | undefined): string {
  const b = e?.budget;
  if (!b) return '';
  const layer = translated(t, `prog.budget.layer.${b.layer ?? ''}`, String(b.layer ?? '—'));
  if (b.limit_s == null && b.used_s == null && b.limit == null) return t('prog.budget.stopAt', { layer });
  return b.limit != null ? t('prog.budget.stopCalls', { layer, used: b.used ?? '—', limit: b.limit })
    : t('prog.budget.stop', { layer, used: secs(b.used_s), limit: secs(b.limit_s) });
}

/** J / K7: why a step started no further unit ('' when it did not stop early). */
export function stageStopText(t: TFunction, stop: ProgressStage['stop']): string {
  if (!stop) return '';
  const head = t('prog.stop', { reason: codeText(t, stop.stopped_by) ?? stop.stopped_by, n: stop.not_started });
  return stop.started == null ? head : `${head} · ${t('prog.stop.started', { n: stop.started })}`;
}
