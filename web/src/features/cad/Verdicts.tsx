// Verdict chips and compact summaries shared by the assistant, the model and
// drawings tabs and the run page. Each verdict is its own chip with icon +
// text (never colour alone): geometry check, annotation check, DWG output and
// business acceptance are never merged into one "success".

import { AlertTriangle, Ban, CheckCircle2, CircleDashed, ClipboardCheck, FileInput, FileText, HelpCircle, ShieldCheck, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import type { CheckScope, CheckScopeReason, CheckSummary, ClarificationGap, ReconstructSource } from '../../api/types';
import { Chip } from '../../components/ui/Badges';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { geomCheckState, geomCheckTone, geomScope, geomScopeTone, gapKind, n, stateTone, summaryCounts, type AnnotationState, type DwgInfo, type GeomCheck, type GeomScopeInfo } from './status';
import './cad.css';

/** Translate a dynamic key when it exists, else the fallback. */
export function dyn(t: TFunction, key: string, fallback: string, vars?: Record<string, string | number>): string {
  return hasKey(key) ? t(key as MessageKey, vars) : fallback;
}

function StatusIcon({ tone }: { tone: 'ok' | 'err' | 'warn' | 'pending' }) {
  if (tone === 'ok') return <CheckCircle2 aria-hidden />;
  if (tone === 'err') return <XCircle aria-hidden />;
  if (tone === 'warn') return <AlertTriangle aria-hidden />;
  return <CircleDashed aria-hidden />;
}

/** A recorded value in words (numbers trimmed, lists "(a, b)", through / blind as words), with its unit. */
function valueWords(t: TFunction, v: unknown, unit: unknown): string {
  const words = (x: unknown): string =>
    typeof x === 'boolean' ? t(x ? 'cad.req.yes' : 'cad.req.no') : Array.isArray(x) ? `(${x.map(words).join(', ')})` : typeof x === 'number' ? n(x) : String(x ?? '?');
  return unit ? `${words(v)} ${String(unit)}` : words(v);
}

/** A requirement field or field path (`continuity.gap_mm`, `stations[1].tolerance`) in words: each name labelled (a
 * tolerance-type name first, then a requirement fact), indexes kept. */
function fieldWords(t: TFunction, path: string): string {
  return path.replace(/[A-Za-z_]+/g, (k) => dyn(t, `cad.scope.tol.${k}`, dyn(t, `cad.req.fact.${k}`, k))).replace(/\./g, ' ');
}

/** RC04-A07 / A09 from a reason's params: the requirement (and field) a repair dropped or loosened with the words it was
 * stated in, or loosened from its stated value, or the value adopted for it next to the one the final check measured. */
function requirementDetail(t: TFunction, code: string, p: Record<string, unknown>): string {
  const subject = [p.requirement, p.field && fieldWords(t, String(p.field))].filter(Boolean).join(' ');
  if (code === 'parameter_mismatch') return t('cad.scope.mismatch', { subject, value: valueWords(t, p.value, p.unit), measured: valueWords(t, p.measured, p.unit) });
  if (p.before != null) return t('cad.scope.widened', { subject, before: valueWords(t, p.before, null), after: p.after == null ? t('cad.scope.defaultValue') : valueWords(t, p.after, null) });
  return p.quote ? t('cad.scope.quoted', { subject, quote: String(p.quote) }) : subject;
}

/** One reason a pass is not a full verification, in the reader's language (the server's detail text where it has one;
 * for `not_recorded` the detail is the comma-separated names of the fields the report predates, named here; a requirement
 * reason is worded from its params, RC08-A07 — one stored before them keeps its detail). */
export function scopeReasonText(t: TFunction, r: CheckScopeReason): string {
  const detail =
    r.code === 'not_recorded'
      ? r.detail.split(',').map((f) => f.trim()).filter(Boolean).map((f) => dyn(t, `cad.scope.field.${f}`, f)).join(t('cad.scope.fieldSep'))
      : r.params && (r.code === 'parameter_mismatch' || r.code.startsWith('requirement_')) ? requirementDetail(t, r.code, r.params)
        : r.detail;
  return dyn(t, `cad.scope.reason.${r.code}`, r.detail ? `${r.code}: ${r.detail}` : r.code, { detail });
}

/** Hover text of a limited / unknown pass: what the scope means, then each reason. */
export function geomScopeTitle(t: TFunction, sc: 'limited' | 'unknown', scope: GeomScopeInfo): string {
  return [t(`cad.scope.hint.${sc}`), ...(scope?.scope_reasons ?? []).map((r) => scopeReasonText(t, r))].join(' · ');
}

/**
 * "几何检查：通过 / 未通过 / 未评估"; nothing (or "no requirement contract" when `showNone`) without a contract. A pass
 * reads "passed (limited)" / "passed (scope unknown)" unless `scope` (report_scope fields) says it was full (Q-02).
 */
export function GeomCheckChip({ status, short, showNone, scope }: { status: string | null | undefined; short?: boolean; showNone?: boolean; scope?: GeomScopeInfo }) {
  const { t } = useI18n();
  const s: GeomCheck = geomCheckState(status);
  if (s === 'none') {
    return showNone ? (
      <Chip tone="pending" icon={<HelpCircle aria-hidden />} title={t('cad.geom.noneHint')}>
        {t('cad.geom.none')}
      </Chip>
    ) : null;
  }
  const sc = geomScope(status, scope);
  if (sc && sc !== 'full') {
    const tone = geomScopeTone(sc);
    return (
      <Chip tone={tone} icon={<StatusIcon tone={tone} />} title={geomScopeTitle(t, sc, scope)} className={short ? 'sm' : ''}>
        {short ? t(`cad.scope.short.${sc}`) : t(`cad.scope.${sc}`)}
      </Chip>
    );
  }
  const tone = geomCheckTone(s);
  return (
    <Chip tone={tone} icon={<StatusIcon tone={tone} />} title={t('cad.geom.hint')} className={short ? 'sm' : ''}>
      {short ? t(`cad.geom.short.${s}`) : t(`cad.geom.${s}`)}
    </Chip>
  );
}

/**
 * A pass that covered less than everything, short ("Passed (limited)", after a check name when given), with the tone
 * and hover text of GeomCheckChip: for chips that would otherwise read a plain green pass (Q-02). Nothing for a full
 * pass or any other status; the verdict itself is never changed.
 */
export function GeomScopeChip({ status, scope, label }: { status: string | null | undefined; scope: GeomScopeInfo; label?: string }) {
  const { t } = useI18n();
  const sc = geomScope(status, scope);
  if (!sc || sc === 'full') return null;
  const tone = geomScopeTone(sc);
  const text = t(`cad.scope.short.${sc}`);
  return (
    <Chip tone={tone} icon={<StatusIcon tone={tone} />} title={geomScopeTitle(t, sc, scope)}>
      {label ? `${label} · ${text}` : text}
    </Chip>
  );
}

/** Why a pass is a limited verification (or why its scope is unknown), under its chip so touch users see it too. */
export function GeomScopeNote({ status, scope }: { status: string | null | undefined; scope: GeomScopeInfo }) {
  const { t } = useI18n();
  const sc = geomScope(status, scope);
  if (!sc || sc === 'full') return null;
  const reasons = scope?.scope_reasons ?? [];
  return (
    <div className="small" data-scope={sc}>
      <div className="cad-sub">{t(`cad.scope.title.${sc}`)}</div>
      {reasons.length ? (
        <ul className="cad-list">
          {reasons.map((r, i) => (
            <li key={i}>{scopeReasonText(t, r)}</li>
          ))}
        </ul>
      ) : (
        <p className="faint">{t('cad.scope.hint.unknown')}</p>
      )}
    </div>
  );
}

/** "Check mode create · material accounting passed" of a report or summary (absent fields: nothing). */
export function ScopeFacts({ scope }: { scope: Partial<Pick<CheckScope, 'mode' | 'accounting'>> | null | undefined }) {
  const { t } = useI18n();
  if (!scope?.mode) return null;
  const acc = scope.accounting?.status;
  return (
    <p className="faint small">
      {t('cad.scope.facts', {
        mode: dyn(t, `cad.scope.mode.${scope.mode}`, scope.mode),
        accounting: acc ? dyn(t, `cad.scope.acct.${acc}`, acc) : t('cad.scope.acct.none'),
      })}
    </p>
  );
}

/** Business acceptance is separate from every check: a generated result is "not accepted" until the task rules decide. */
export function AcceptanceChip() {
  const { t } = useI18n();
  return (
    <Chip tone="pending" icon={<ClipboardCheck aria-hidden />} title={t('cad.accept.hint')}>
      {t('cad.accept.pending')}
    </Chip>
  );
}

export function AnnotationChip({ state, failed }: { state: AnnotationState; failed?: number | null }) {
  const { t } = useI18n();
  const tone = stateTone(state);
  return (
    <Chip tone={tone} icon={<StatusIcon tone={tone} />}>
      {t(`cad.ann.${state}`)}
      {state === 'failed' && failed ? ` · ${t('cad.ann.failedN', { n: failed })}` : ''}
    </Chip>
  );
}

export function DwgChip({ info }: { info: DwgInfo }) {
  const { t } = useI18n();
  const tone = stateTone(info.state);
  const title =
    info.state === 'passed'
      ? t('cad.dwg.passedHint')
      : info.state === 'unavailable'
        ? [info.reason ? t('cad.dwg.reason', { reason: info.reason }) : '', t('cad.dwg.unavailableHint')].filter(Boolean).join(' ')
        : info.reason ?? undefined;
  return (
    <Chip tone={tone} icon={info.state === 'unavailable' ? <Ban aria-hidden /> : <StatusIcon tone={tone} />} title={title}>
      {info.state === 'passed' ? t('cad.dwg.passed', { release: info.release ?? 'R2000' }) : t(`cad.dwg.${info.state}`)}
    </Chip>
  );
}

/** The reason text under a DWG chip (unavailable / failed), so touch users see it too. */
export function DwgReason({ info }: { info: DwgInfo }) {
  const { t } = useI18n();
  if (info.state !== 'unavailable' && info.state !== 'failed') return null;
  const parts = [info.reason ? t('cad.dwg.reason', { reason: info.reason }) : null, info.code ? info.code : null, info.page ? t('cad.dwg.failedPage', { page: info.page }) : null].filter(Boolean);
  if (!parts.length) return null;
  return <p className="faint small">{parts.join(' · ')}</p>;
}

/** check_summary of a modeling step: verdict, requirement / item counts, first problems, uncovered / unknown notes. */
export function CheckSummaryView({ summary, title, acceptance = true }: { summary: CheckSummary | null | undefined; title?: ReactNode; acceptance?: boolean }) {
  const { t } = useI18n();
  if (!summary) {
    return (
      <div className="cad-block">
        <div className="cad-block-h">
          <ShieldCheck aria-hidden /> {title ?? t('cad.as.check')}
        </div>
        <p className="faint small">{t('cad.sum.none')}</p>
      </div>
    );
  }
  const counts = summaryCounts(summary);
  const req = summary.requirements;
  const kinds = req?.by_kind ? Object.entries(req.by_kind) : [];
  const notes = summary.notes;
  return (
    <div className="cad-block">
      <div className="cad-block-h">
        <ShieldCheck aria-hidden /> {title ?? t('cad.as.check')}
      </div>
      <div className="cad-chips">
        <GeomCheckChip status={summary.status} showNone scope={summary} />
        {acceptance && <AcceptanceChip />}
      </div>
      <GeomScopeNote status={summary.status} scope={summary} />
      <dl className="cad-kv small">
        {req && (
          <>
            <dt>{t('cad.sum.requirements')}</dt>
            <dd>
              {t('cad.sum.reqCounts', { total: req.total, geometric: req.geometric })}
              {kinds.length > 0 && <span className="faint"> · {kinds.map(([k, v]) => `${dyn(t, `cad.kind.${k}`, k)} ${v}`).join(' · ')}</span>}
            </dd>
          </>
        )}
        {counts.total > 0 && (
          <>
            <dt>{t('cad.sum.items')}</dt>
            <dd>
              {t('cad.sum.itemCounts', { passed: counts.passed, failed: counts.failed })}
              {counts.other ? t('cad.sum.itemOther', { n: counts.other }) : ''}
            </dd>
          </>
        )}
      </dl>
      {summary.reason && <p className="faint small">{t('cad.sum.reason', { reason: summary.reason })}</p>}
      {!!summary.unrequested && <p className="small">{t('cad.sum.unrequested', { n: summary.unrequested })}</p>}
      {!!summary.problems?.length && (
        <div>
          <div className="cad-sub">{t('cad.sum.problems')}</div>
          <ul className="cad-list small">
            {summary.problems.slice(0, 5).map((p, i) => (
              <li key={i}>{p}</li>
            ))}
          </ul>
        </div>
      )}
      {!!notes?.uncovered?.length && <NoteLines label={t('cad.sum.uncovered')} lines={notes.uncovered} />}
      {!!notes?.unknown?.length && <NoteLines label={t('cad.sum.unknown')} lines={notes.unknown} />}
      <ScopeFacts scope={summary} />
      {summary.validator_version && <p className="faint small mono">{t('cad.sum.validator', { v: summary.validator_version })}</p>}
    </div>
  );
}

function NoteLines({ label, lines }: { label: string; lines: string[] }) {
  return (
    <div>
      <div className="cad-sub">{label}</div>
      <ul className="cad-list small">
        {lines.slice(0, 8).map((l, i) => (
          <li key={i}>{l}</li>
        ))}
        {lines.length > 8 && <li className="faint">… +{lines.length - 8}</li>}
      </ul>
    </div>
  );
}

/** source_brief of a reconstruction: file, sheet, DWG conversion (provisional read support) and logged conflicts. */
export function ReconstructSourceView({ source, title }: { source: ReconstructSource | null | undefined; title?: ReactNode }) {
  const { t } = useI18n();
  if (!source) return null;
  const dwg = source.dwg;
  const status = dwg?.version_status ?? null;
  const frame = source.frame;
  const sheet = frame ? t('cad.src.sheetText', { number: frame.number ?? '', name: frame.name ?? '' }).trim() || source.frame_id || '—' : source.frame_id || '—';
  return (
    <div className="cad-block">
      <div className="cad-block-h">
        <FileInput aria-hidden /> {title ?? t('cad.as.source')}
      </div>
      <dl className="cad-kv small">
        <dt>{t('cad.src.file')}</dt>
        <dd>
          <span className="strong">{source.name}</span> <span className="mono faint">{source.source_sha256?.slice(0, 10)}</span>
        </dd>
        <dt>{t('cad.src.format')}</dt>
        <dd>
          {source.format.toUpperCase()}
          {source.dxf_role === 'derived' ? <span className="faint"> · {t('cad.src.derived')}</span> : null}
        </dd>
        {(frame || source.frame_id) && (
          <>
            <dt>{t('cad.src.sheet')}</dt>
            <dd>
              {sheet}
              {frame?.scale ? <span className="faint"> · {t('cad.src.scale', { scale: frame.scale })}</span> : null}
            </dd>
          </>
        )}
        {dwg && (
          <>
            <dt>{t('cad.src.dwg')}</dt>
            <dd>
              <span className="cad-chips">
                <span>{t('cad.src.dwgVersion', { version: dwg.version ?? '?', status: status ? dyn(t, `cad.src.${status}`, status) : t('cad.run.unknown') })}</span>
                {status === 'provisional' || status === 'untested' ? (
                  <Chip tone="warn" icon={<AlertTriangle aria-hidden />} title={t('cad.src.provisionalHint')}>
                    {dyn(t, `cad.src.${status}`, status)}
                  </Chip>
                ) : null}
              </span>
              {dwg.converter?.name ? <span className="faint"> {t('cad.src.converter', { name: dwg.converter.name, version: dwg.converter.version ?? '' })}</span> : null}
              {dwg.losses ? <div className="faint">{t('cad.src.losses', { n: dwg.losses })}</div> : null}
            </dd>
          </>
        )}
        {typeof source.conflicts === 'number' && (
          <>
            <dt>{t('cad.src.conflicts')}</dt>
            <dd>{source.conflicts ? t('cad.src.conflictsN', { n: source.conflicts }) : t('cad.src.noConflicts')}</dd>
          </>
        )}
      </dl>
      {(status === 'provisional' || status === 'untested') && <p className="faint small">{t('cad.src.provisionalHint')}</p>}
    </div>
  );
}

/** One line per gap: sheet / units / conflicting dimension / missing or assumed critical field. */
export function gapLine(t: TFunction, g: ClarificationGap): string {
  switch (gapKind(g)) {
    case 'sheet':
      return g.reason === 'not_found' ? t('cad.gap.sheetNotFound', { n: g.frames ?? '?' }) : t('cad.gap.sheet', { n: g.frames ?? '?' });
    case 'units':
      return t('cad.gap.units');
    case 'conflict': {
      const measured = typeof g.native_value === 'number' ? n(g.native_value) : typeof g.measurement === 'number' ? n(g.measurement) : '?';
      const base = t('cad.gap.conflict', { label: g.label || g.requirement_id || '', id: g.evidence_id ?? '?', displayed: g.displayed === null || g.displayed === undefined ? '?' : String(g.displayed), measured });
      return typeof g.expected_by_view === 'number' ? base + t('cad.gap.conflictView', { view: g.view ?? '?', expected: n(g.expected_by_view) }) : base;
    }
    default:
      return t(g.reason === 'assumed' ? 'cad.gap.assumed' : 'cad.gap.missing', { label: g.label || g.requirement_id || g.kind, field: g.field });
  }
}

export function ClarificationGaps({ gaps }: { gaps: ClarificationGap[] | null | undefined }) {
  const { t } = useI18n();
  if (!gaps?.length) return null;
  return (
    <div className="small">
      <div className="cad-sub">{t('cad.gap.title')}</div>
      <ul className="cad-list">
        {gaps.map((g, i) => (
          <li key={i}>{gapLine(t, g)}</li>
        ))}
      </ul>
    </div>
  );
}

export function DrawingKindIcon() {
  return <FileText aria-hidden />;
}
