// Labels of CAD tools, executors, unavailable reasons, failure categories, stages, policies, reviews, heal steps and
// findings. A value the dictionary does not know yet (added on the server first) stays readable as the server's label
// or the raw code.

import type { CadToolPolicy, CandidateReview, Executor, Reason } from '../../api/cadTools';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import type { TFunction } from '../../i18n/I18nProvider';

function dyn(t: TFunction, key: string, fallback: string): string {
  return hasKey(key) ? t(key as MessageKey) : fallback;
}

/** `auto` or a tool id. */
export const toolLabel = (t: TFunction, id: string, serverLabel?: string) => dyn(t, `ct.tool.${id}`, serverLabel || id);

/** Who built a candidate: the tool's worker, a heal job, the parent revision, or nothing changed. */
export function executorLabel(t: TFunction, tool: string | null, executor: Executor | string): string {
  if (executor === 'heal') return t('ct.executor.heal', { tool: toolLabel(t, tool ?? 'ocp') });
  if (executor === 'parent') return t('ct.executor.parent');
  if (executor === 'unchanged') return t('ct.executor.unchanged');
  return tool ? toolLabel(t, tool) : '—';
}

export const reasonLabel = (t: TFunction, reason: Reason | null) => (reason ? dyn(t, `ct.reason.${reason.code}`, reason.code) : t('ct.reason.unknown'));
export const failureLabel = (t: TFunction, category: string) => dyn(t, `ct.fail.${category}`, category.replace(/_/g, ' '));
/** An attempt's failure: its `detail` (memory_wait, slot_wait) or `code` (exchange_infidelity) when it has words, else its category. */
export const attemptFailureLabel = (t: TFunction, e: { category: string; code?: string; detail?: string }) =>
  failureLabel(t, [e.detail, e.code].find((c) => !!c && hasKey(`ct.fail.${c}`)) ?? e.category);
export const stageLabel = (t: TFunction, stage: string) => dyn(t, `ct.stage.${stage}`, stage.replace(/_/g, ' '));
export const sourceLabel = (t: TFunction, source: string) => dyn(t, `ct.source.${source}`, source);
/** Why a Turbo race decision's answer was not used: invalid_choice / malformed / provider_error / root_deadline. */
export const fallbackLabel = (t: TFunction, code: string) => dyn(t, `ct.race.fallback.${code}`, code.replace(/_/g, ' '));

/** "Auto · CadQuery 2.8, OCP 7.9" (preferred · allowed). */
export const policyText = (t: TFunction, p: CadToolPolicy) =>
  t('ct.policy', { preferred: toolLabel(t, p.preferred_tool), allowed: p.allowed_tools.map((id) => toolLabel(t, id)).join(t('ct.sep')) });

/** The intended-geometry check of a candidate: passed / not_applicable / unknown / failed / not_run. */
export const intendedLabel = (t: TFunction, status: string) => dyn(t, `ct.intended.${status}`, status.replace(/_/g, ' '));

/** A candidate review in one line: readback, requirements, the intended-geometry check (design reviews only), regressions. */
export function reviewText(t: TFunction, r: CandidateReview): string {
  if (r.readback?.status !== 'passed') return t('ct.review.readbackFailed');
  const q = r.requirements ?? { status: 'not_run' };
  const parts = [
    q.status === 'not_run' ? t('ct.review.reqNotRun') : q.status === 'not_applicable' ? t('ct.review.reqNone')
      : t('ct.review.req', { passed: q.passed?.length ?? 0, failed: q.failed?.length ?? 0, unknown: q.unknown?.length ?? 0 }),
  ];
  if (r.intended) parts.push(t('ct.review.intended', { result: intendedLabel(t, r.intended.status) }));
  if (r.regressed?.length) parts.push(t('ct.review.regressed', { n: r.regressed.length }));
  return parts.join(' · ');
}

/** Why a heal was rejected (protocol HEAL_REASONS: an H1 guard item, a precheck, no_strategy). */
export const healReasonLabel = (t: TFunction, code: string) => dyn(t, `ct.heal.reason.${code}`, code.replace(/_/g, ' '));
/** An H2 strategy (protocol H2_STRATEGIES). */
export const strategyLabel = (t: TFunction, code: string) => dyn(t, `ct.heal.strategy.${code}`, code.replace(/_/g, ' '));
/** A finding kind (protocol SEVERITY_ORDER). */
export const findingLabel = (t: TFunction, kind: string) => dyn(t, `ct.finding.${kind}`, kind.replace(/_/g, ' '));
