// The verdict of an AI change to a model (server `parent_contract.modify_report`, RD-S10), in one panel: the change
// contract (base revision, what changes, what is kept), every parent requirement with its disposition, and the
// differences in three groups — expected (the contract), unexpected and not checked — each requirement named by the
// revision and list it came from ("R2 of R1"), never by the id it was renumbered to. Reports saved before the contract
// existed keep their requested / kept / unexplained sections. RC-03: the contract is the one frozen before the build
// (its version, sha, time and the head it expects; a later version names what changed and why), and a row not bound
// to it is listed as not checked.

import { AlertTriangle, CheckCircle2, CircleDashed, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { Chip } from '../../components/ui/Badges';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { tk } from './common';

type Verdict = 'passed' | 'failed' | 'not_evaluated';
type Status = Verdict | 'needs_review';
/** Where a requirement came from: a revision's list (`rev_no` null: this change's own list). */
type Source = { rev_no: number | null; id: string };
type Ops = { removed: string[]; changed: string[]; added: string[] };
type Disposition = 'kept' | 'superseded' | 'not_applicable' | 'open';
/** An owed requirement in the change contract frozen before the build (`item`: its contract id). */
type ContractItem = { item: string; source: Source; kind: string; label?: string | null; reason?: string };
type Measure = { measure: string; status: 'kept' | 'changed' | 'declared' | 'unchecked'; detail: string; by?: string };
type Row = { item: 'op' | 'requirement' | 'geometry' | 'measure' | 'recheck' | 'contract'; source?: Source | null; id?: string | null; fate?: keyof Ops;
  kind?: string; label?: string | null; status?: string; by?: string; problems?: string[]; may_be_intended?: boolean; detail?: string;
  measure?: string };

export type ModifyReport = {
  schema: 'partroute.modify_report/1';
  status: Status;
  reasons?: string[];
  parent_rev_no?: number;
  requested_changes?: {
    ops?: Ops;
    requirements?: { requirement_id: string; kind: string; label?: string | null; status: Verdict }[];
    restated?: { id: string; by: string; source: Source }[];
  };
  kept?: { requirement_id: string; source: Source; kind: string; label?: string | null; status: Verdict; affected?: boolean;
    problems?: string[]; may_be_intended?: boolean }[];
  unexplained?: string[];
  recheck?: { status?: string; reason?: string; error?: string } | null;
  contract?: { base: { rev_no: number }; change: { ops: Ops; follows: string[]; requirements: string[] };
    keep: { ops: string[]; measures: string[]; requirements?: ContractItem[] };
    version?: number; sha256?: string; frozen_at?: string; expected_head?: { rev_no: number } | null; prev_sha256?: string | null;
    diff?: { field: string }[] | null; reason?: { repair?: string | null } | null; unknown?: ContractItem[] } | null;
  dispositions?: { requirement_id: string; source: Source; kind: string; label?: string | null; disposition: Disposition;
    status?: Verdict; by?: string; problems?: string[]; may_be_intended?: boolean; basis?: string }[];
  preservation?: Measure[];
  differences?: { expected: Row[]; unexpected: Row[]; unchecked: Row[] };
};

const TONE: Record<Status, 'ok' | 'err' | 'warn' | 'pending'> = { passed: 'ok', failed: 'err', needs_review: 'warn', not_evaluated: 'pending' };

function Icon({ status }: { status: Status }) {
  if (status === 'passed') return <CheckCircle2 aria-hidden />;
  if (status === 'failed') return <XCircle aria-hidden />;
  if (status === 'needs_review') return <AlertTriangle aria-hidden />;
  return <CircleDashed aria-hidden />;
}

/** The stored report (a revision's `checks.modify_report`), or null for anything else. */
export function asModifyReport(value: unknown): ModifyReport | null {
  const v = value as Partial<ModifyReport> | null;
  return v && typeof v === 'object' && v.schema === 'partroute.modify_report/1' && typeof v.status === 'string' && v.status in TONE
    ? (v as ModifyReport) : null;
}

/** "R2 of R1" for a requirement of revision R1's list, "R1 of this change" for one of this change's own list. */
export function sourceLabel(t: TFunction, source: Source | null | undefined, fallback = ''): string {
  if (!source) return fallback;
  return source.rev_no == null ? t('modrep.thisChange', { id: source.id }) : t('modrep.source', { id: source.id, rev: `R${source.rev_no}` });
}

const opsText = (t: TFunction, ops: Ops) =>
  (['changed', 'added', 'removed'] as const).filter((k) => ops[k]?.length).map((k) => t(`modrep.ops.${k}`, { ids: ops[k].join(', ') }));

export function ModifyReportPanel({ report }: { report: unknown }) {
  const { t } = useI18n();
  const r = asModifyReport(report);
  if (!r) return null;
  const verdict = (s: Verdict) => <Chip tone={TONE[s]} icon={<Icon status={s} />} className="sm">{t(`modrep.verdict.${s}`)}</Chip>;
  return <details className="as-modify-report" open={r.status !== 'passed'} data-status={r.status}>
    <summary title={t('modrep.hint')}>{t('modrep.title')}{' '}
      <Chip tone={TONE[r.status]} icon={<Icon status={r.status} />} className="sm">{t(`modrep.status.${r.status}`)}</Chip></summary>
    {!!r.reasons?.length && <ul className="cad-list small">{r.reasons.map((line, i) => <li key={i}>{line}</li>)}</ul>}
    {r.differences ? <Contracted r={r} /> : <Legacy r={r} verdict={verdict} />}
  </details>;
}

/** A report with its change contract, dispositions and three groups of differences. */
function Contracted({ r }: { r: ModifyReport }) {
  const { t, fmt } = useI18n();
  const dispositions = r.dispositions ?? [];
  const settled = dispositions.filter((d) => d.disposition !== 'open').length;
  const mine = (id: string) => sourceLabel(t, { rev_no: null, id });
  const c = r.contract;
  const supersedes = dispositions.filter((d) => d.disposition === 'superseded' && d.by)
    .map((d) => `${sourceLabel(t, d.source, d.requirement_id)} → ${mine(d.by!)}`);
  const uncertain = dispositions.filter((d) => d.disposition === 'open').map((d) => sourceLabel(t, d.source, d.requirement_id));
  const groups = [['expected', r.differences!.expected], ['unexpected', r.differences!.unexpected], ['unchecked', r.differences!.unchecked]] as const;
  return <>
    {c && <section data-part="contract">
      <div className="cad-sub">{t('modrep.contract')}</div>
      <ul className="cad-list small">
        <li>{t('modrep.contract.base', { rev: `R${c.base.rev_no}` })}</li>
        {c.version != null && <li>{t('modrep.contract.frozen', { v: c.version, sha: (c.sha256 ?? '').slice(0, 12),
          at: c.frozen_at ? fmt.dateTime(c.frozen_at) : '—' })}{c.expected_head
          ? ` · ${t('modrep.contract.head', { rev: `R${c.expected_head.rev_no}` })}` : ''}</li>}
        {c.prev_sha256 && <li className="faint">{t('modrep.contract.revised', { prev: c.prev_sha256.slice(0, 12),
          fields: (c.diff ?? []).map((d) => d.field).join(', ') || '—', why: c.reason?.repair ?? '—' })}</li>}
        <li>{t('modrep.contract.change', { list: [...opsText(t, c.change.ops),
          ...(c.change.follows.length ? [t('modrep.contract.follows', { ids: c.change.follows.join(', ') })] : []),
          ...c.change.requirements.map(mine)].join(' · ') || t('modrep.none') })}</li>
        <li>{t('modrep.contract.keep', { list: [...(c.keep.ops.length ? [t('modrep.contract.keepOps', { ids: c.keep.ops.join(', ') })] : []),
          ...(c.keep.requirements ?? []).map((k) => sourceLabel(t, k.source, k.item)),
          ...c.keep.measures.map((m) => tk(t, `modrep.measure.${m}`, m))].join(' · ') || t('modrep.none') })}</li>
        {supersedes.length > 0 && <li>{t('modrep.contract.supersedes', { list: supersedes.join(', ') })}</li>}
        {uncertain.length > 0 && <li>{t('modrep.contract.uncertain', { list: uncertain.join(', ') })}</li>}
        {!!c.unknown?.length && <li>{t('modrep.contract.unknown', { list: c.unknown.map((u) => sourceLabel(t, u.source, u.item)).join(', ') })}</li>}
      </ul>
    </section>}
    {dispositions.length > 0 && <section data-part="dispositions">
      <div className="cad-sub">{t('modrep.dispositions', { n: settled, total: dispositions.length })}</div>
      <ul className="cad-list small">{dispositions.map((d) => {
        const state = d.disposition === 'open' ? (d.status === 'failed' ? 'failed' : 'not_evaluated') : d.disposition;
        const tone = state === 'failed' ? 'err' : state === 'not_evaluated' ? 'warn' : state === 'not_applicable' ? 'pending' : 'ok';
        return <li key={d.requirement_id} data-disposition={d.disposition}>
          <Chip tone={tone} className="sm">{t(`modrep.disp.${state}`)}</Chip>
          {` ${sourceLabel(t, d.source, d.requirement_id)} · ${d.kind}${d.label ? ` · ${d.label}` : ''} `}
          <span className="faint">{[d.by && t('modrep.by', { by: mine(d.by) }), d.may_be_intended && t('modrep.maybe'),
            d.disposition === 'not_applicable' && d.basis].filter(Boolean).join(' · ')}</span>
          {!!d.problems?.length && <div className="faint">{d.problems.join('; ')}</div>}
        </li>;
      })}</ul>
    </section>}
    {groups.map(([name, rows]) => <section key={name} data-part={name}>
      <div className="cad-sub">{t(`modrep.${name}`)}</div>
      {rows.length ? <ul className="cad-list small">{rows.map((row, i) => <li key={i}><RowText row={row} /></li>)}</ul>
        : <p className="faint small">{t('modrep.none')}</p>}
    </section>)}
  </>;
}

function RowText({ row }: { row: Row }) {
  const { t } = useI18n();
  if (row.item === 'op') return <span className="mono">{t(`modrep.ops.${row.fate ?? 'changed'}`, { ids: row.id ?? '' })}</span>;
  if (row.item === 'measure') {
    return <>{tk(t, `modrep.measure.${row.measure}`, row.measure ?? '')}: {row.detail}
      {row.by && <span className="faint"> · {t('modrep.declared', { by: row.by })}</span>}</>;
  }
  if (row.item === 'recheck') return <>{t('modrep.recheck')}: {row.detail}</>;
  if (row.item === 'contract') return <>{t('modrep.contractRow')}: {row.detail}</>;
  const name = sourceLabel(t, row.source);
  const head = [name, row.kind, row.label].filter(Boolean).join(' · ');
  const notes = [row.status && row.status !== 'passed' && tk(t, `modrep.verdict.${row.status}`, row.status),
    row.by && t('modrep.by', { by: sourceLabel(t, { rev_no: null, id: row.by }) }), row.may_be_intended && t('modrep.maybe')].filter(Boolean);
  return <>{head && <span className={row.detail ? 'mono' : undefined}>{head}</span>}{head && row.detail ? ': ' : ''}{row.detail}
    {notes.length > 0 && <span className="faint"> · {notes.join(' · ')}</span>}
    {!!row.problems?.length && <div className="faint">{row.problems.join('; ')}</div>}</>;
}

/** A report saved before the change contract: requested changes, kept requirements, unexplained differences. */
function Legacy({ r, verdict }: { r: ModifyReport; verdict: (s: Verdict) => ReactNode }) {
  const { t } = useI18n();
  const req = r.requested_changes ?? {};
  const ops = req.ops;
  const kept = [...(r.kept ?? [])].sort((a, b) => Number(!!b.affected) - Number(!!a.affected));
  return <>
    <section data-part="requested">
      <div className="cad-sub">{t('modrep.requested')}</div>
      <ul className="cad-list small">
        {ops && opsText(t, ops).map((line) => <li key={line} className="mono">{line}</li>)}
        {(req.requirements ?? []).map((q) => <li key={q.requirement_id}>{verdict(q.status)}{` ${q.requirement_id} · ${q.kind}${q.label ? ` · ${q.label}` : ''} `}</li>)}
        {(req.restated ?? []).map((s) => <li key={`${s.source.rev_no}:${s.id}`} className="faint">
          {t('modrep.restated', { id: s.source.id, rev: s.source.rev_no ?? '', by: s.by })}</li>)}
      </ul>
    </section>
    <section data-part="kept">
      <div className="cad-sub">{t('modrep.kept')}</div>
      {kept.length ? <ul className="cad-list small">{kept.map((k) => <li key={k.requirement_id} data-status={k.status}>
        {verdict(k.status)}{` ${sourceLabel(t, k.source, k.requirement_id)} · ${k.kind}${k.label ? ` · ${k.label}` : ''} `}
        <span className="faint">{[k.affected && t('modrep.affected'), k.may_be_intended && t('modrep.maybe')].filter(Boolean).join(' · ')}</span>
        {!!k.problems?.length && <div className="faint">{k.problems.join('; ')}</div>}
      </li>)}</ul> : <p className="faint small">{t(r.recheck ? 'modrep.keptNone' : 'modrep.noContract')}</p>}
    </section>
    <section data-part="unexplained">
      <div className="cad-sub">{t('modrep.unexplained')}</div>
      {r.unexplained?.length ? <ul className="cad-list small">{r.unexplained.map((line, i) => <li key={i}>{line}</li>)}</ul>
        : <p className="faint small">{t('modrep.none')}</p>}
    </section>
  </>;
}
