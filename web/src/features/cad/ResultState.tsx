// The one ordered result state of a saved CAD result (DF-R02 / RD-S09), projected on the server
// (services/result_state.py) and shown with the same words and in the same order on every card: record created →
// geometry built → saved → checked (with its scope) → verified → accepted. A pass always says its scope; a failed check
// or scope check makes the headline "generated with failures"; the checks Turbo skipped are named by their layer.
// RC08-A07: failures and reasons are worded here from their code + params; one stored without them (an earlier
// projector) is shown as written, labelled so.

import { AlertTriangle, CheckCircle2, CircleDashed, MinusCircle, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { RESULT_DIMENSIONS, type CheckScopeReason, type ResultCheck, type ResultDimension, type ResultDimensionEntry, type ResultDimensionState,
  type ResultFailure, type ResultStageEntry, type ResultState, type ResultStatus } from '../../api/types';
import { Chip, type Tone } from '../../components/ui/Badges';
import { shortTime } from '../../domain/format';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { dyn, scopeReasonText } from './Verdicts';

const CHECK_TONE: Record<ResultCheck, Tone> = {
  passed: 'ok', passed_limited: 'warn', failed: 'err', needs_review: 'warn', skipped: 'stale', pending: 'pending', unknown: 'pending', not_evaluated: 'stale', none: 'stale',
};

/** CAP-08: the one reading every carrier uses — a saved result is "verified" only when its verified stage is done
 * (a full pass, nothing unconfirmed, no failure); "not verified" is shown only while that stage is still open (a
 * failed result says "failed", never "not verified" too). */
export function resultVerified(s: ResultState): boolean {
  return s.stages.some((e) => e.stage === 'verified' && e.state === 'done');
}

export function resultFailed(s: ResultState): boolean {
  return s.status === 'generated_with_failures' || s.status === 'failed';
}

export function resultUnverified(s: ResultState): boolean {
  return !resultFailed(s) && s.stages.some((e) => e.stage === 'verified' && e.state === 'open');
}

export function statusTone(s: ResultStatus): Tone {
  return s === 'generated_with_failures' || s === 'failed' ? 'err' : s === 'verified' || s === 'accepted' ? 'ok' : 'pending';
}

function icon(tone: Tone): ReactNode {
  if (tone === 'ok') return <CheckCircle2 aria-hidden />;
  if (tone === 'err') return <XCircle aria-hidden />;
  if (tone === 'warn') return <AlertTriangle aria-hidden />;
  if (tone === 'stale') return <MinusCircle aria-hidden />;
  return <CircleDashed aria-hidden />;
}

/** The checked stage's words: "Check passed (limited)", "Check skipped (Turbo)" … (never a bare "passed"). */
export function checkText(t: TFunction, entry: ResultStageEntry | undefined): string {
  const result = entry?.result ?? 'none';
  if (result === 'passed_limited' && entry?.scope?.scope === 'unknown') return t('resultState.check.passed_unknown');
  return t(`resultState.check.${result}` as MessageKey);
}

/** One stage in words: the stage name and how far it got. */
export function stageText(t: TFunction, e: ResultStageEntry): string {
  if (e.stage === 'checked' && e.state !== 'not_reached') return checkText(t, e);
  if (e.stage === 'verified' && e.state === 'open') return t('resultState.verified.open');
  // RC08-A04: a person's decision says who and when
  if (e.stage === 'accepted' && e.by && (e.state === 'done' || e.state === 'failed')) {
    return t(e.state === 'done' ? 'resultState.accepted.by' : 'resultState.rejected.by', { name: e.by.name ?? '—', at: e.at ? shortTime(e.at) : '—' });
  }
  if (e.stage === 'accepted' && e.state !== 'not_reached') return t(`resultState.accepted.${e.state === 'done' ? 'done' : e.state === 'failed' ? 'rejected' : 'open'}` as MessageKey);
  return `${t(`resultState.stage.${e.stage}` as MessageKey)} · ${t(`resultState.state.${e.state}` as MessageKey)}`;
}

/** The whole trail in one line (hover text of the compact chip). */
export function trailText(t: TFunction, s: ResultState): string {
  return [t(`resultState.status.${s.status}` as MessageKey), ...s.stages.map((e) => stageText(t, e))].join(' → ');
}

/** One declared embedding: its two ends as the interference record names them, the measured common volume and the
 * declared maximum (a check record's `declared_overlaps` entry, or a `declared_overlap` scope reason). */
export type Embedding = { a?: { names?: string[] } | null; b?: { names?: string[] } | null; volume_mm3?: number | null;
  max_volume_mm3?: unknown; key?: string | null };

/** CAP-08 / A08-09: the one wording of a declared embedding, "a ↔ b: measured X mm³ ≤ limit Y mm³ (declared K)" — the
 * checks page, the result card and chip hover and the delivery card all read it from here, so they cannot drift. */
export function embeddingText(t: TFunction, e: Embedding): string {
  const end = (x: Embedding['a']) => (x?.names ?? []).join(' / ') || '—';
  const v = e.volume_mm3 == null ? '—' : String(Math.round(e.volume_mm3 * 1000) / 1000);
  return t('asm.checks.embedded', { a: end(e.a), b: end(e.b), v, max: String(e.max_volume_mm3 ?? '—'), key: e.key ?? '—' });
}

const sep = (t: TFunction) => t('cad.scope.fieldSep');

/** A check by its name in the reader's language: an assembly check, a layer Turbo skips, else the name itself. */
export function checkName(t: TFunction, name: string): string {
  return dyn(t, `asm.checks.name.${name}`, dyn(t, `resultState.layer.${name}`, name));
}

/** RC08-A03: the checks Turbo skipped, by layer (the progress view and the trail say it the same way). */
export function skippedLayers(t: TFunction, names: readonly string[]): string {
  return [...new Set(names.map((n) => checkName(t, n)))].join(sep(t));
}

const str = (v: unknown) => (v == null || v === '' ? '—' : Array.isArray(v) ? v.map(String).join(' / ') : String(v));
/** An enum value through its key when one exists (``resultState.code.relation_broken`` …), else as recorded. */
const label = (t: TFunction, prefix: string, v: unknown) => dyn(t, `${prefix}${String(v)}`, str(v));

/** RC08-A07: a recorded code in the reader's language — a surface's own catalogue (`prefix`) first, then a result reason
 * (`resultState.code.*`), an error's words (`error.*`) or a model-call diagnostic (`diag.code.*`); null when this page has
 * none for it. The one lookup of every code → words rule (ResultState.test guards that the server's codes have one). */
export function codeText(t: TFunction, code: unknown, prefix?: string): string | null {
  const key = code ? [prefix, 'resultState.code.', 'error.', 'diag.code.'].filter(Boolean).map((p) => `${p}${String(code)}`).find(hasKey) : undefined;
  return key ? t(key) : null;
}

/** RC08-A07: a recorded code in words, the server text on hover; else that text verbatim, labelled as recorded (a code
 * without words is not necessarily older, so it is not labelled an earlier version's). */
export function errorWords(t: TFunction, e: { code?: string | null; message?: string | null }, prefix?: string): { text: string; title?: string } {
  const said = codeText(t, e.code, prefix);
  return said ? { text: said, title: e.message || undefined } : { text: t('resultState.raw', { text: e.message || str(e.code) }) };
}

export function ErrorLine({ error, prefix }: { error?: { code?: string; message?: string } | null; prefix?: string }) {
  const { t } = useI18n();
  if (!error?.code && !error?.message) return null;
  const w = errorWords(t, error, prefix);
  return <span className="small err-text" title={w.title}>{w.text}</span>;
}

const reasonPart = (t: TFunction, code: unknown) => (code ? t('resultState.f.reason', { reason: codeText(t, code) ?? str(code) }) : '');

type Params = Record<string, unknown>;

function findingText(t: TFunction, f: Params): string {
  if (f.code === 'overlap') {
    const v = typeof f.volume_mm3 === 'number' ? String(Math.round(f.volume_mm3 * 1000) / 1000) : str(f.volume_mm3);
    return t('resultState.finding.overlap', { a: str(f.a), b: str(f.b), v }) + (f.declared ? dyn(t, `resultState.finding.${String(f.declared)}`, '') : '');
  }
  if (f.code === 'mate') return t('resultState.finding.mate', { id: str(f.mate_id), status: label(t, 'resultState.code.relation_', f.status) });
  return t('resultState.finding.unplaced', { id: str(f.instance) });
}

function scopeItemText(t: TFunction, i: Params): string {
  switch (i.code) {
    case 'deliverable':
      return t('resultState.scope.deliverable', { item: label(t, 'orch.item.', i.item), requirement: label(t, 'resultState.req.', i.requirement),
        delivered: t(i.delivered ? 'resultState.delivered.yes' : 'resultState.delivered.no') });
    case 'component':
      return t('resultState.scope.component', { name: str(i.name), found: str(i.found ?? 0), count: str(i.count) });
    case 'component_group': case 'scope_resolution_failed': { // AC19: a spec-version group by its IDs, never "found 0"
      const g = (i.group ?? {}) as Params;
      const a = (i.actual ?? {}) as Params;
      return t(`resultState.scope.${i.code}` as MessageKey, { name: str(i.name), group: `${str(g.spec)} v${str(g.version)}`,
        built: str((a.definitions as Params | undefined)?.built), definitions: str(i.definitions),
        installed: str((a.instances as Params | undefined)?.installed), instances: str(i.instances) });
    }
    case 'reuse':
      return t('resultState.scope.reuse', { count: str(i.count), found: str(i.found), built: str(i.built) });
    case 'name': // names as written; a requested instance name (subject `instance`) is the count of saved components
      // carrying it (one is asked, RC-01 D2), none when nothing saved was compared
      if (i.subject === 'instance') return i.actual == null ? t('resultState.scope.name.none', { expected: str(i.expected) })
        : t('resultState.scope.name.count', { expected: str(i.expected), n: str(i.actual) });
      return t('resultState.scope.name', { expected: str(i.expected), actual: str(i.actual) });
    case 'structure': case 'topology':
      return t(`resultState.scope.${i.code}` as MessageKey, { expected: label(t, 'resultState.value.', i.expected), actual: label(t, 'resultState.value.', i.actual) });
    default:
      return str(i.code);
  }
}

/** RC08-A07: one recorded failure in the reader's language from its code + params; a failure without params (written
 * by an earlier projector) or with a code this page does not know is shown as recorded, labelled so — never re-worded. */
function failureText(t: TFunction, f: ResultFailure): string {
  const p = f.params;
  const list = (v: unknown, one: (x: Params) => string) => (Array.isArray(v) ? (v as Params[]).map(one).join(sep(t)) : '');
  if (p && f.code === 'check_failed') {
    const findings = list(p.findings, (x) => findingText(t, x));
    return (p.check ? t('resultState.f.checkNamed', { subject: str(p.subject), check: checkName(t, String(p.check)) }) : t('resultState.f.check', { subject: str(p.subject) }))
      + (findings ? t('resultState.f.findings', { list: findings }) : '');
  }
  if (p && f.code === 'relation_failed') return t('resultState.f.relation_failed', { key: str(p.key), reason: reasonPart(t, p.reason) });
  if (p && f.code === 'missing') return t('resultState.f.missing', { item: label(t, 'orch.item.', p.item), reason: reasonPart(t, p.reason) });
  if (p && f.code === 'scope_check_failed') return t('resultState.f.scope_check_failed', { items: list(p.items, (x) => scopeItemText(t, x)) });
  return t(p ? 'resultState.raw' : 'resultState.legacy', { text: f.message || f.code });
}

function reasonText(t: TFunction, r: CheckScopeReason): string {
  const p = r.params;
  if (r.code === 'input_not_covered' && p) { // RC08-A07: the part's check result or the child assembly's open checks, translated
    return Array.isArray(p.checks)
      ? t('resultState.reason.input.assembly', { subject: str(p.subject), checks: (p.checks as string[]).map((c) => checkName(t, c)).join(sep(t)) })
      : t('resultState.reason.input.part', { subject: str(p.subject), result: t(`resultState.check.${String(p.result)}` as MessageKey) });
  }
  if (r.code !== 'declared_overlap') return scopeReasonText(t, r);
  const e = r as CheckScopeReason & Embedding; // a state stored before the reason named its ends keeps its detail
  return t('resultState.reason.declared_overlap', { detail: e.a ? embeddingText(t, e) : r.detail });
}

/** What a limited pass did not cover, in words (empty for any other check result): the trail, the chip's hover and the
 * delivery card list the same reasons. */
export function limitedReasons(t: TFunction, s: ResultState): string[] {
  const checked = s.stages.find((e) => e.stage === 'checked');
  return checked?.result === 'passed_limited' ? (checked.scope?.reasons ?? []).map((r) => reasonText(t, r)) : [];
}

export type ConformScope = 'full' | 'limited' | 'unknown';

/** RC08-A02: the scope an engine's "meets the generated requirements" carries — the saved result's check, full only for
 * a full pass (the operation card and the model stage say it the same way). */
export function conformScope(state: ResultState | null | undefined): ConformScope {
  const checked = state?.stages.find((e) => e.stage === 'checked');
  if (checked?.result === 'passed') return 'full';
  return checked?.result === 'passed_limited' && checked.scope?.scope === 'limited' ? 'limited' : 'unknown';
}

/** One intent-coverage evidence (CAP-01) from its code + params: a scope check item, or a saved result (subject, status),
 * each with its check result when it has one; one stored without params is shown as written, labelled so. */
export function evidenceText(t: TFunction, e: { check?: string; message?: string | null; params?: Params | null }): string {
  const p = e.params;
  if (!p) return t('resultState.legacy', { text: e.message || '—' });
  if (p.code === 'candidate') { // AC01: a kept candidate by identity, never a delivery (the operation card says if it can be had now)
    return t('resultState.ev.candidate', { g: str(p.g), sha: str(p.step_sha256).slice(0, 12) });
  }
  if (e.check === 'revision') return revisionEvidence(t, p, e.message);
  const text = p.code === 'result' ? t('resultState.ev.result', { subject: str(p.subject), status: label(t, 'resultState.status.', p.status) })
    : scopeItemText(t, p);
  // BHD1 WP02 C08 (AC07-P3): a delivered package's own check is one layer — never "full verification"
  if (p.code === 'deliverable' && p.item === 'drawings' && p.result === 'passed') return t('scope.coverage.ev.drawingsOwn', { text });
  return p.result ? t('resultState.ev.check', { text, check: label(t, 'resultState.check.', p.result) }) : text;
}

/** BHD1 WP02 C07: a sub-condition decided on the request's current revision (server ``intent_coverage._fact``). */
function revisionEvidence(t: TFunction, p: Params, message?: string | null): string {
  const subject = str(p.subject);
  const n = (v: unknown) => (typeof v === 'number' ? v : 0);
  switch (p.code) {
    case 'coverage': case 'placement':
      return t('scope.coverage.ev.coverage', { subject, installed: str(p.installed), target: str(p.target), arranged: str(p.arranged_only), without: str(p.without_geometry) });
    case 'step':
      return t('scope.coverage.ev.step', { subject, state: dyn(t, `scope.coverage.ev.step.${String(p.state)}`, str(p.state)) });
    case 'check':
      return t('scope.coverage.ev.check', { subject, check: checkName(t, String(p.check)), result: dyn(t, `scope.coverage.ev.result.${String(p.result)}`, str(p.result)) });
    case 'dof':
      return t('scope.coverage.ev.dof', { subject, pending: String(Math.max(n(p.free) - n(p.approved), 0)), free: str(p.free) });
    case 'delivery':
      return t('scope.coverage.ev.delivery', { subject, label: str(p.label), state: str(p.state) });
    case 'no_delivery_for_revision': case 'no_drawings_for_revision':
      return t(`scope.coverage.ev.${p.code}` as MessageKey, { subject });
    case 'drawings': // C08: each current package's own check apart from its other layers (upstream, verified, warnings)
      return t('scope.coverage.ev.drawings', { subject, list: (Array.isArray(p.packages) ? (p.packages as Params[]) : []).map((x) => [
        t('scope.coverage.ev.pkg', { label: str(x.label), check: dyn(t, `scope.coverage.ev.result.${String(x.check_status)}`, str(x.check_status)) }),
        x.completeness !== 'complete' ? dyn(t, `orch.completeness.${String(x.completeness)}`, str(x.completeness)) : null,
        x.upstream_unverified ? t('scope.coverage.ev.pkgUpstream') : null,
        x.unverified ? t('scope.coverage.ev.pkgUnverified') : null,
        n(x.warnings) ? t('scope.coverage.ev.pkgWarnings', { n: n(x.warnings) }) : null,
      ].filter(Boolean).join(sep(t))).join('; ') });
    default:
      return message || str(p.code);
  }
}

/** A limited pass's reasons shown under a compact chip (the delivery card, A08-09): on the card, not only on hover. */
export function LimitedReasons({ state }: { state: ResultState }) {
  const { t } = useI18n();
  const reasons = limitedReasons(t, state);
  return reasons.length ? <ul className="rs-reasons faint small">{reasons.map((r) => <li key={r}>{r}</li>)}</ul> : null;
}

function stageTone(e: ResultStageEntry): Tone {
  if (e.stage === 'checked' && e.result && e.state !== 'not_reached') return CHECK_TONE[e.result];
  return e.state === 'done' ? 'ok' : e.state === 'failed' ? 'err' : e.state === 'skipped' || e.state === 'not_reached' ? 'stale' : 'pending';
}

function verifyReasons(t: TFunction, e: ResultStageEntry): string[] {
  return [
    e.check_limited ? t('resultState.verify.limited') : null,
    e.pending_checks?.length ? t('resultState.verify.pending', { names: e.pending_checks.map((c) => checkName(t, c)).join(sep(t)) }) : null,
    e.unconfirmed ? t('resultState.verify.unconfirmed', { n: e.unconfirmed }) : null,
    e.corrected ? t('resultState.verify.corrected', { n: e.corrected }) : null,
    e.upstream_unverified ? t('resultState.verify.upstream') : null,
  ].filter((x): x is string => !!x);
}

function SummaryFacts({ summary }: { summary: ResultState['summary'] }) {
  const { t } = useI18n();
  const f = summary.facts;
  if (!f) return null;
  const lines: string[] = [];
  if (f.with_record) {
    lines.push(t('resultState.summary.tools', { modeling: f.stages.modeling.join(', ') || t('resultState.summary.noneRecorded') })
      + (f.stages.repair.length ? t('resultState.summary.repairTools', { repair: f.stages.repair.join(', ') }) : ''));
    // RC08-A03: only a feature repair (H2) counts as a repair; routine heals (H1) and edits (H3) apart
    lines.push(t('resultState.summary.counts', { candidates: f.candidates ?? 0, jobs: f.tool_jobs ?? 0, accepted: f.repairs_accepted ?? 0, tried: f.repairs_tried ?? 0 })
      + (f.routine_heals ? t('resultState.summary.routine', { n: f.routine_heals }) : '') + (f.edits ? t('resultState.summary.edits', { n: f.edits }) : ''));
  }
  if ((f.parts ?? 1) > 1 || f.built != null) {
    lines.push([t('resultState.summary.parts', { n: f.parts ?? 0 }),
      f.built != null && f.reused != null ? t('resultState.summary.builtReused', { built: f.built, reused: f.reused }) : null,
      f.without_record ? t('resultState.summary.noRecord', { n: f.without_record }) : null].filter(Boolean).join(' · '));
  }
  if (!lines.length) return null;
  return <ul className="rs-summary faint small" aria-label={t('resultState.summary.title')}>{lines.map((l) => <li key={l}>{l}</li>)}</ul>;
}

const DIMENSION_TONE: Record<ResultDimensionState, Tone> = {
  pass: 'ok', fail: 'err', pending: 'pending', unknown: 'pending', not_assessed: 'stale', not_applicable: 'stale',
};

/** K16: one dimension in words — its name, its state and why ("Files: failed (missing: drawings)"); a reason without
 * words of its own is a recorded code (an execution's failure code) and is worded like every code. */
export function dimensionText(t: TFunction, name: ResultDimension, d: ResultDimensionEntry): string {
  const why = d.reason ? dyn(t, `resultState.dimReason.${d.reason}`, codeText(t, d.reason) ?? d.reason) : '';
  const item = (i: string) => dyn(t, `scope.item.${i}`, dyn(t, `resultState.dimItem.${i}`, i));
  const reason = [why, ...(d.items?.length ? [d.items.map(item).join(sep(t))] : [])].filter(Boolean).join(': ');
  const vars = { name: t(`resultState.dim.${name}` as MessageKey), state: t(`resultState.dimState.${d.state}` as MessageKey), reason };
  return t(reason ? 'resultState.dim.lineReason' : 'resultState.dim.line', vars);
}

/** K16: the result read in separate dimensions (those that apply), with "complete" only when every required one passed;
 * otherwise the blocking ones are named. The UI dimension stays unknown: only a browser observes it. */
export function ResultDimensions({ state }: { state: ResultState }) {
  const { t } = useI18n();
  const dims = state.dimensions;
  if (!dims) return null;
  const shown = RESULT_DIMENSIONS.filter((n) => dims[n] && dims[n].state !== 'not_applicable');
  const blocking = (state.blocking ?? []).map((n) => t(`resultState.dim.${n}` as MessageKey)).join(sep(t));
  const tone: Tone = state.complete ? 'ok' : 'warn';
  return (
    <div className="rs-dims" aria-label={t('resultState.dims.title')} data-complete={String(!!state.complete)}>
      <Chip tone={tone} icon={icon(tone)} className="sm">
        {state.complete ? t('resultState.dims.complete') : t('resultState.dims.incomplete', { names: blocking })}
      </Chip>
      <ul className="rs-stages">
        {shown.map((n) => {
          const d = dims[n];
          const tn = DIMENSION_TONE[d.state] ?? 'pending';
          return <li key={n} data-dim={n} data-dim-state={d.state}><span className={`chip sm ${tn}`}>{icon(tn)}{dimensionText(t, n, d)}</span></li>;
        })}
      </ul>
    </div>
  );
}

/** AC01: the useful models kept apart from the formal revisions, each as it can be had now (a model no longer stored
 * keeps its place: it existed). */
export function keptText(t: TFunction, layer: ResultState['candidates']): string | null {
  if (!layer?.items.length) return null;
  const list = layer.items.map((c) => t('resultState.kept.item', { g: c.g ?? '—', state: label(t, 'resultState.kept.', c.available) }));
  return t('resultState.kept.line', { list: list.join(sep(t)), n: layer.formal_revisions });
}

/** The ordered stages with the headline, the failures, the Turbo-skipped checks and the summary from the records. */
export function ResultStateTrail({ state }: { state: ResultState }) {
  const { t } = useI18n();
  const tone = statusTone(state.status);
  const kept = keptText(t, state.candidates);
  return (
    <div className="rs-trail" data-result-status={state.status} aria-label={t('resultState.title')}>
      <Chip tone={tone} icon={icon(tone)} className="rs-headline">{t(`resultState.status.${state.status}` as MessageKey)}</Chip>
      {state.failures.length > 0 && (
        <ul className="rs-failures small err-text">{state.failures.map((f, i) => <li key={i}>{failureText(t, f)}</li>)}</ul>
      )}
      <ol className="rs-stages">
        {state.stages.map((e) => {
          const st = stageTone(e);
          const reasons = e.stage === 'checked' ? (e.scope?.reasons ?? []).map((r) => reasonText(t, r)) : e.stage === 'verified' && e.state === 'open' ? verifyReasons(t, e) : [];
          return (
            <li key={e.stage} className={`rs-stage rs-${e.state}`} data-stage={e.stage} data-state={e.state}>
              <span className={`chip sm ${st}`}>{icon(st)}{stageText(t, e)}</span>
              {reasons.length > 0 && <ul className="rs-reasons faint small">{reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
            </li>
          );
        })}
      </ol>
      {state.skipped.length > 0 && (
        <p className="faint small" title={state.skipped.join(', ')}>
          {t('resultState.skipped', { names: skippedLayers(t, state.skipped) })} {t('resultState.skippedNote')}
        </p>
      )}
      {kept && <p className="faint small" data-kept={state.candidates?.items.length}>{kept}</p>}
      <ResultDimensions state={state} />
      <SummaryFacts summary={state.summary} />
    </div>
  );
}

/** The hover text of the compact chip: the whole trail, then what a limited pass did not cover and why the result is
 * not verified yet (CAP-08: a limited pass always opens onto its reasons). */
export function chipTitle(t: TFunction, s: ResultState): string {
  const verified = s.stages.find((e) => e.stage === 'verified');
  const open = verified?.state === 'open' ? verifyReasons(t, verified) : [];
  // K16: a result that is not complete says which dimensions block it
  const blocking = s.dimensions && s.complete === false
    ? [t('resultState.dims.incomplete', { names: (s.blocking ?? []).map((n) => t(`resultState.dim.${n}` as MessageKey)).join(sep(t)) })] : [];
  return [trailText(t, s), ...limitedReasons(t, s), ...open, ...blocking].join('\n');
}

/** The compact form for headers, revision strips and lists: the checked stage with its scope, or the failure headline;
 * the whole trail with the reasons on hover. */
export function ResultCheckChip({ state }: { state: ResultState }) {
  const { t } = useI18n();
  const checked = state.stages.find((e) => e.stage === 'checked');
  const failed = state.status === 'generated_with_failures' || state.status === 'failed';
  const tone = failed ? 'err' : checked && checked.state !== 'not_reached' && checked.result ? CHECK_TONE[checked.result] : 'pending';
  return (
    <Chip tone={tone} icon={icon(tone)} className="sm" title={chipTitle(t, state)}>
      {failed ? t(`resultState.status.${state.status}` as MessageKey) : checkText(t, checked)}
    </Chip>
  );
}
