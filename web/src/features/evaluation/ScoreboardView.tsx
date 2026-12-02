// Scoreboard (scoring E4, evaluation-live.md §3.6): one kind under one policy. The Fixed cases and the Live evidence
// rankings are two cards side by side, never merged (AC28): each has its own state, and a live comparison may be clear
// while the live ranking as a whole still says "not enough results". Every figure is of the chosen policy only (AC36);
// per-model live figures name their time basis (served = the whole operation, redo = `design()` only) and show unknown
// tokens and cost as unknown, never 0 (AC37). The window / minimum edit names the kind's version (409 keeps the draft);
// resets, the reassessment and the score reload are in `ScoreActions`. Each model row also holds its review figures
// (scoring E5): reviews received and how many count, reviews written and how many count, the reviewing tokens and cost.
// With the `routing` flag on, one routing line (routing R4) names the kind's open proposal with a link to it, else the
// newest hourly check's outcome in words. `IntervalBar` and `StateChip` are shared with the Proposals view.

import { AlertTriangle, Check, ChevronDown, ChevronRight, RefreshCw, Save } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { isApiError } from '../../api/client';
import {
  EVAL_POLICIES, EVAL_TASK_KINDS, getEvalPairs, getEvalScoreboard, patchEvalKind,
  type EvalBoardModel, type EvalFixedIdentity, type EvalFixedRanking, type EvalLiveFigures, type EvalLiveIdentity,
  type EvalLiveRanking, type EvalPolicy, type EvalRankState, type EvalRate, type EvalRoutingLine, type EvalScoreboard,
  type EvalTaskKind,
} from '../../api/evaluation';
import { Chip, type Tone } from '../../components/ui/Badges';
import { Button } from '../../components/ui/Button';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { useRoutingLabels } from '../routing/labels';
import { useEvalLabels } from './labels';
import { barGeometry, WINDOW_BOUNDS, windowBody, windowDirty, windowDraft, windowInvalid, windowValue, type WindowDraft, type WindowField } from './model';
import { ScoreActions } from './ScoreActions';
import { useScoreFormat } from './scoreLabels';

const STATE_TONE: Record<EvalRankState, Tone> = { clear: 'ok', not_separable: 'pending', not_enough_results: 'warn', not_ranked: 'pending', not_run: 'pending' };
const stateTone = (s: string): Tone => STATE_TONE[s as EvalRankState] ?? 'pending';

/** Names of model identities: a live key (`<config id>@<version>`), a fixed identity, or a configuration id. */
type Name = (key: string | null | undefined) => string;

function useNames(board: EvalScoreboard) {
  const { t } = useI18n();
  const removed = t('eval.sb.removedConfig');
  const named = (label: string | null, modelId: string | null, earlier?: boolean | null, version?: number | null) =>
    [label ?? removed, modelId, earlier && version != null ? `v${version}` : null].filter(Boolean).join(' · ');
  const live = new Map(board.live.identities.map((i) => [i.key, named(i.label, i.model_id, i.earlier_version, i.config_version)]));
  const fixed = new Map(board.fixed.identities.map((i) => [i.identity, named(i.label ?? i.identity, i.model_id)]));
  for (const a of board.fixed.apart) if (!fixed.has(a.identity)) fixed.set(a.identity, a.label ?? a.identity);
  const configs = new Map(board.models.filter((m) => m.config_id).map((m) => [m.config_id as string, named(m.label, m.model_id)]));
  const of = (map: Map<string, string>): Name => (key) => (key ? map.get(key) ?? key : removed);
  return { live: of(live), fixed: of(fixed), config: of(configs), model: (m: EvalBoardModel) => named(m.label, m.model_id, m.earlier_version, m.config_version) };
}

export function ScoreboardView() {
  const { t } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  const kindId = useId();
  const policyId = useId();
  const [kind, setKind] = useState<EvalTaskKind>('part_model');
  const [policy, setPolicy] = useState<EvalPolicy>('turbo');
  const board = useResource((signal) => getEvalScoreboard({ kind, policy }, { signal }), [kind, policy]);
  return (
    <div className="stack" data-eval-scoreboard>
      <div className="ev-filters">
        <div className="field">
          <label htmlFor={kindId}>{t('eval.sb.kind')}</label>
          <select id={kindId} className="select" value={kind} onChange={(e) => setKind(e.target.value as EvalTaskKind)}>
            {EVAL_TASK_KINDS.map((k) => <option key={k} value={k}>{labels.taskKind(k)}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor={policyId}>{t('eval.sb.policy')}</label>
          <select id={policyId} className="select" value={policy} onChange={(e) => setPolicy(e.target.value as EvalPolicy)}>
            {EVAL_POLICIES.map((p) => <option key={p} value={p}>{fmtS.policy(p)}</option>)}
          </select>
        </div>
        <span className="grow" />
        <Button size="sm" icon={<RefreshCw />} loading={board.loading} onClick={board.reload}>{t('eval.queue.refresh')}</Button>
      </div>
      {!board.data ? (board.error ? <ErrorState error={board.error} onRetry={board.reload} /> : <SkeletonRows rows={5} cols={3} />) : (
        <>
          <ErrorNotice error={board.error} onRetry={board.reload} />
          <Board board={board.data} reload={board.reload} reloading={board.loading} />
        </>
      )}
    </div>
  );
}

function Board({ board, reload, reloading }: { board: EvalScoreboard; reload: () => void; reloading: boolean }) {
  const { t, tn, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  const names = useNames(board);
  const p = board.period;
  return (
    <div className="stack" data-eval-board={`${board.kind}:${board.policy}`}>
      <div className="ev-note ev-period" data-eval-period={p.starts_at}>
        <p><strong>{t('eval.sb.period', { from: fmt.dateTime(p.from), to: fmt.dateTime(p.to) })}</strong> {t(p.starts_at === 'reset' ? 'eval.sb.period.reset' : 'eval.sb.period.window', { window: labels.duration(p.window_s) })} {tn('eval.sb.period.results', p.results)}</p>
        <p>{t('eval.sb.policyOnly', { policy: fmtS.policy(board.policy) })}</p>
        {board.notes.map((n) => <p key={n}>{fmtS.note(n)}</p>)}
      </div>
      {board.routing && <RoutingLine line={board.routing} />}
      <div className="ev-rankings" role="group" aria-label={t('eval.sb.rankings')}>
        <FixedCard fixed={board.fixed} name={names.fixed} config={names.config} />
        <LiveCard board={board} live={board.live} name={names.live} />
      </div>
      <FiguresTable board={board} names={names} />
      <WindowForm board={board} reload={reload} reloading={reloading} />
      <ScoreActions board={board} onChanged={reload} />
      <EpochsTable board={board} name={(id, version) => names.config(id) + (version != null ? ` · v${version}` : '')} />
    </div>
  );
}

/** Routing R4's line: the kind's open proposal (the model it proposes, a link to its page), else the newest hourly check's
 * outcome for the kind in words. Codes only come from the server; this administrator view names the model. */
function RoutingLine({ line }: { line: EvalRoutingLine }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const p = line.proposal;
  return (
    <div className="ev-note ev-routing" data-eval-routing>
      {p ? (
        <p data-eval-routing-proposal={p.id}>
          <strong>{t(p.type === 'return' ? 'routing.board.openReturn' : 'routing.board.openChange', { label: p.label ?? t('eval.sb.removedConfig') })}</strong>{' '}
          <Link to={{ search: `?section=evaluation&view=proposals&proposal=${encodeURIComponent(p.id)}` }}>{t('routing.board.show')}</Link>
        </p>
      ) : line.check ? (
        <p data-eval-routing-check={line.check.change ?? ''}>{t('routing.board.check', { time: fmt.dateTime(line.check.at), outcome: line.check.return
          ? t('routing.prop.lastCheck.return', { outcome: labels.outcome(line.check.change), back: labels.outcome(line.check.return) })
          : labels.outcome(line.check.change) })}</p>
      ) : <p data-eval-routing-check="">{t('routing.board.noCheck')}</p>}
    </div>
  );
}

// ─── the two rankings ──────────────────────────────────────────────────────

/** An interval on a bar from `min` to `max`, with 0 marked when inside; the text beside it carries the numbers. */
export function IntervalBar({ interval, min, max, label }: { interval: [number, number] | null; min: number; max: number; label: string }) {
  if (!interval) return null;
  const g = barGeometry(interval, min, max);
  return (
    <span className="ev-ibar" role="img" aria-label={label}>
      <span className="ev-ibar-range" style={{ left: `${g.left}%`, width: `${g.width}%` }} />
      {g.zero !== null && <span className="ev-ibar-zero" style={{ left: `${g.zero}%` }} />}
    </span>
  );
}

export function StateChip({ state }: { state: string }) {
  const fmtS = useScoreFormat();
  return <Chip tone={stateTone(state)}>{fmtS.state(state)}</Chip>;
}

function LeaderLine({ leader, candidate, name }: { leader: string | null; candidate: string | null; name: Name }) {
  const { t } = useI18n();
  if (leader) return <p className="ev-leader" data-eval-leader={leader}><strong>{t('eval.sb.leader', { name: name(leader) })}</strong></p>;
  if (candidate) return <p className="ev-leader" data-eval-candidate={candidate}>{t('eval.sb.candidate', { name: name(candidate) })}</p>;
  return null;
}

function RateLine({ rate }: { rate: Pick<EvalRate, 'count' | 'of' | 'rate' | 'wilson'> & { state?: EvalRate['state'] } }) {
  const { t, fmt } = useI18n();
  const fmtS = useScoreFormat();
  return (
    <span className="ev-rate">
      <span>{t('eval.sb.rate', { count: fmt.number(rate.count), of: fmt.number(rate.of), pct: fmtS.pct(rate.rate) })}</span>
      {rate.wilson && <span className="faint small">{fmtS.rateRange(rate.wilson)}</span>}
      <IntervalBar interval={rate.wilson} min={0} max={1} label={fmtS.rateRange(rate.wilson)} />
      {rate.state === 'not_enough_results' && rate.of > 0 && <span className="faint small">{t('eval.sb.belowMin')}</span>}
    </span>
  );
}

function FixedCard({ fixed, name, config }: { fixed: EvalFixedRanking; name: Name; config: Name }) {
  const { t, tn, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const id = useId();
  return (
    <section className="panel ev-rank" data-eval-ranking="fixed" data-eval-state={fixed.state} aria-labelledby={id}>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.fixed.title')}</h2><span className="grow" /><StateChip state={fixed.state} /></div>
      <div className="panel-b stack-sm">
        <p className="ev-note">{t('eval.sb.fixed.about', { min: fmt.number(fixed.min_cases) })}</p>
        {fixed.single_model && <p className="faint small">{t('eval.sb.single')}</p>}
        <LeaderLine leader={fixed.leader} candidate={fixed.candidate} name={name} />
        {fixed.identities.length > 0 && (
          <ul className="ev-idents" aria-label={t('eval.sb.models')}>
            {fixed.identities.map((i: EvalFixedIdentity) => (
              <li key={i.identity} data-eval-identity={i.identity}>
                <span className="ev-ident-name"><strong>{name(i.identity)}</strong>
                  {!i.mapped && <Chip tone="warn" title={t('eval.sb.notMapped.hint')}>{t('eval.sb.notMapped')}</Chip>}
                  {i.earlier_version && <Chip tone="stale" title={t('eval.sb.earlier.hint')}>{t('eval.sb.earlier')}</Chip>}
                </span>
                <RateLine rate={{ count: i.figures.passed, of: i.figures.judged, rate: i.figures.rate, wilson: i.figures.wilson }} />
                <span className="faint small">{t('eval.sb.fixed.figures', { results: fmt.number(i.figures.results), asked: fmt.number(i.figures.asked), availability: fmt.number(Object.values(i.figures.availability).reduce((a, b) => a + b, 0)) })}</span>
              </li>
            ))}
          </ul>
        )}
        {fixed.pairs.length > 0 && (
          <ul className="ev-pairs" aria-label={t('eval.sb.comparisons')}>
            {fixed.pairs.map((p) => (
              <li key={`${p.a}|${p.b}`} data-eval-pair={`${p.a}|${p.b}`} data-eval-state={p.state}>
                <span className="ev-ident-name">{t('eval.sb.vs', { a: name(p.a), b: name(p.b) })} <StateChip state={p.state} /></span>
                <span className="small">{tn('eval.sb.cases', p.cases)} · {t('eval.sb.meanD', { d: fmtS.signed(p.mean) })} · {fmtS.dRange(p.interval)}</span>
                <IntervalBar interval={p.interval} min={-1} max={1} label={fmtS.dRange(p.interval)} />
                {p.inputs_differ > 0 && <span className="faint small">{t('eval.sb.inputsDiffer', { n: fmt.number(p.inputs_differ) })}</span>}
              </li>
            ))}
          </ul>
        )}
        {fixed.families.length > 1 && (
          <details className="ev-fold">
            <summary>{t('eval.sb.families')}</summary>
            <ul className="ev-plain">
              {fixed.families.map((f) => (
                <li key={f.family}><span className="mono">{f.family}</span> <StateChip state={f.state} />{f.leader ? ` ${t('eval.sb.leader', { name: name(f.leader) })}` : ''}</li>
              ))}
            </ul>
          </details>
        )}
        {fixed.not_run.length > 0 && <p className="small">{t('eval.sb.notRunModels', { names: fixed.not_run.map((c) => config(c)).join(', ') })}</p>}
        {fixed.apart_total > 0 && (
          <details className="ev-fold" data-eval-apart={fixed.apart_total}>
            <summary>{t('eval.sb.apartTitle', { n: fmt.number(fixed.apart_total) })}</summary>
            <ul className="ev-plain">
              {fixed.apart.map((a) => (
                <li key={a.run_id}><span className="mono">{a.run_id.slice(0, 8)}</span> {a.label ?? a.identity} · {fmtS.apart(a.reason)}{a.finished_at ? ` · ${fmt.dateTime(a.finished_at)}` : ''}</li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </section>
  );
}

function LiveCard({ board, live, name }: { board: EvalScoreboard; live: EvalLiveRanking; name: Name }) {
  const { t, tn, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const id = useId();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <section className="panel ev-rank" data-eval-ranking="live" data-eval-state={live.state} aria-labelledby={id}>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.live.title')}</h2><span className="grow" /><StateChip state={live.state} /></div>
      <div className="panel-b stack-sm">
        <p className="ev-note">{t('eval.sb.live.about', { min: fmt.number(live.min_results) })}</p>
        {!live.source && <p className="faint small">{t('eval.sb.live.noSource')}</p>}
        {live.single_model && <p className="faint small">{t('eval.sb.single')}</p>}
        <LeaderLine leader={live.leader} candidate={live.candidate} name={name} />
        <p className="faint small">{t('eval.sb.live.basis', { judged: fmt.number(live.basis.judged), check: fmt.number(live.basis.check) })}</p>
        {live.identities.length > 0 && (
          <ul className="ev-idents" aria-label={t('eval.sb.models')}>
            {live.identities.map((i: EvalLiveIdentity) => (
              <li key={i.key} data-eval-identity={i.key}>
                <span className="ev-ident-name"><strong>{name(i.key)}</strong>
                  {i.earlier_version && <Chip tone="stale" title={t('eval.sb.earlier.hint')}>{t('eval.sb.earlier')}</Chip>}
                </span>
                <RateLine rate={i.judged_pass_rate} />
              </li>
            ))}
          </ul>
        )}
        {live.pairs.length > 0 && (
          <ul className="ev-pairs" aria-label={t('eval.sb.comparisons')}>
            {live.pairs.map((p) => {
              const key = `${p.a}|${p.b}`;
              const shown = open === key;
              return (
                <li key={key} data-eval-pair={key} data-eval-state={p.state}>
                  <span className="ev-ident-name">{t('eval.sb.vs', { a: name(p.a), b: name(p.b) })} <StateChip state={p.state} /></span>
                  <span className="small">{tn('eval.sb.pairs', p.pairs)} · {t('eval.sb.meanD', { d: fmtS.signed(p.mean) })} · {fmtS.dRange(p.interval)}</span>
                  <IntervalBar interval={p.interval} min={-1} max={1} label={fmtS.dRange(p.interval)} />
                  <span>
                    <button type="button" className="btn ghost sm" aria-expanded={shown} onClick={() => setOpen(shown ? null : key)}>
                      {shown ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />} {t('eval.sb.drill.show')}
                    </button>
                  </span>
                  {shown && <PairDrill board={board} a={p.a} b={p.b} name={name} />}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </section>
  );
}

/** The period's requests (opaque subject ids) where both identities have a result: each verdict, its basis and d. */
function PairDrill({ board, a, b, name }: { board: EvalScoreboard; a: string; b: string; name: Name }) {
  const { t, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const res = useResource((signal) => getEvalPairs(board.kind, { a, b, policy: board.policy }, { signal }), [board.kind, board.policy, a, b]);
  if (!res.data) return res.error ? <ErrorNotice error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={2} cols={4} />;
  const d = res.data;
  return (
    <div className="stack-sm ev-drill" data-eval-drill={`${a}|${b}`}>
      <p className="small strong">{t('eval.sb.drill.title', { a: name(a), b: name(b) })}</p>
      {d.pairs.length === 0 ? <p className="faint small">{t('eval.sb.drill.none')}</p> : (
        <div className="table-wrap">
          <table className="t dense">
            <thead><tr><th>{t('eval.sb.drill.request')}</th><th>{name(a)}</th><th>{name(b)}</th><th>d</th></tr></thead>
            <tbody>
              {d.pairs.map((r) => (
                <tr key={r.subject_id}>
                  <td className="mono">{r.subject_id.slice(0, 8)}</td>
                  <td>{t('eval.sb.verdictOf', { verdict: fmtS.verdict(r.a.verdict), basis: fmtS.basis(r.a.basis) })}</td>
                  <td>{t('eval.sb.verdictOf', { verdict: fmtS.verdict(r.b.verdict), basis: fmtS.basis(r.b.basis) })}</td>
                  <td className="mono">{r.d === null ? '—' : fmtS.signed(r.d)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d.total > d.pairs.length && <p className="faint small">{t('eval.sb.drill.shown', { shown: fmt.number(d.pairs.length), total: fmt.number(d.total) })}</p>}
    </div>
  );
}

// ─── per-model figures ─────────────────────────────────────────────────────

function RateCell({ rate }: { rate: EvalRate }) {
  const { t, fmt } = useI18n();
  const fmtS = useScoreFormat();
  if (rate.of === 0) return <td className="faint">—</td>;
  return (
    <td>
      <div>{t('eval.sb.rate', { count: fmt.number(rate.count), of: fmt.number(rate.of), pct: fmtS.pct(rate.rate) })}</div>
      {rate.wilson && <div className="faint small">{fmtS.rateRange(rate.wilson)}</div>}
      {rate.state === 'not_enough_results' && <div className="faint small">{t('eval.sb.belowMin')}</div>}
    </td>
  );
}

function FigureCells({ f }: { f: EvalLiveFigures }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  const reasons = [
    ...Object.entries(f.availability.classes).map(([c, n]) => `${fmtS.outcome(c)} ${fmt.number(n)}`),
    ...Object.entries(f.availability.not_run).map(([r, n]) => `${labels.reason(r)} ${fmt.number(n)}`),
  ];
  return (
    <>
      <td><div>{fmt.number(f.results)}</div><div className="faint small">{t('eval.sb.servedRedo', { served: fmt.number(f.served), extra: fmt.number(f.extra) })}</div></td>
      <td><div>{fmt.number(f.availability.total)}</div>{reasons.length > 0 && <div className="faint small">{reasons.join(' · ')}</div>}</td>
      <td>{fmt.number(f.asked)}</td>
      <RateCell rate={f.check_fail_rate} />
      <RateCell rate={f.judged_pass_rate} />
      <RateCell rate={f.marked_pass_rate} />
      <RateCell rate={f.reviewed_pass_rate} />
      <td>{f.coverage.of === 0 ? '—' : `${fmt.number(f.coverage.judged)} / ${fmt.number(f.coverage.of)} · ${fmtS.pct(f.coverage.share)}`}</td>
      <td>{fmt.number(f.limited_passes)}</td>
      <td data-eval-figure="tokens-served">{fmtS.tokens(f.tokens.served)}</td>
      <td data-eval-figure="tokens-redo">{fmtS.tokens(f.tokens.evaluation)}</td>
      <td data-eval-figure="cost-served">{fmtS.cost(f.cost.served)}</td>
      <td data-eval-figure="cost-redo">{fmtS.cost(f.cost.evaluation)}</td>
      <td data-eval-figure="time-served"><div>{fmtS.ms(f.time.served.median_wall_ms)}</div><div className="faint small">{t('eval.sb.timed', { n: fmt.number(f.time.served.timed) })}</div></td>
      <td data-eval-figure="time-redo"><div>{fmtS.ms(f.time.evaluation.median_wall_ms)}</div><div className="faint small">{t('eval.sb.timed', { n: fmt.number(f.time.evaluation.timed) })}</div></td>
    </>
  );
}

/** A model's review figures (scoring E5): reviews its results received and how many count (by verdict), reviews it wrote
 * of this kind and how many count, and their tokens and cost (unknown, never 0; nothing written is a dash). */
function ReviewCells({ m }: { m: EvalBoardModel }) {
  const { t, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const got = m.reviews;
  const wrote = m.reviewing;
  const verdicts = Object.entries(got.by_verdict).filter(([, n]) => n > 0).map(([v, n]) => `${fmtS.reviewVerdict(v)} ${fmt.number(n)}`);
  return (
    <>
      <td data-eval-figure="reviews-received">
        <div>{t('eval.sb.reviews', { n: fmt.number(got.received), counted: fmt.number(got.counted) })}</div>
        {verdicts.length > 0 && <div className="faint small">{verdicts.join(' · ')}</div>}
      </td>
      <td data-eval-figure="reviews-written">{t('eval.sb.reviews', { n: fmt.number(wrote.written), counted: fmt.number(wrote.counted) })}</td>
      <td data-eval-figure="review-tokens">{wrote.written === 0 ? '—' : fmtS.tokens(wrote.tokens)}</td>
      <td data-eval-figure="review-cost">{wrote.written === 0 ? '—' : fmtS.cost(wrote.cost)}</td>
    </>
  );
}

function FiguresTable({ board, names }: { board: EvalScoreboard; names: ReturnType<typeof useNames> }) {
  const { t } = useI18n();
  const fmtS = useScoreFormat();
  const id = useId();
  const cols = 15;
  return (
    <section className="panel" aria-labelledby={id}>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.figures')}</h2></div>
      <div className="panel-b stack-sm">
        <p className="ev-note">{t('eval.sb.figures.about')}</p>
        <div className="table-wrap">
          <table className="t dense ev-figures">
            <thead>
              <tr>
                <th>{t('eval.sb.col.model')}</th><th>{t('eval.sb.col.results')}</th><th>{t('eval.sb.col.availability')}</th>
                <th>{t('eval.sb.col.asked')}</th><th>{t('eval.sb.col.checkFail')}</th><th>{t('eval.sb.col.judged')}</th>
                <th>{t('eval.sb.col.marked')}</th><th>{t('eval.sb.col.reviewed')}</th><th>{t('eval.sb.col.coverage')}</th>
                <th>{t('eval.sb.col.limited')}</th><th>{t('eval.sb.col.tokensServed')}</th><th>{t('eval.sb.col.tokensRedo')}</th>
                <th>{t('eval.sb.col.costServed')}</th><th>{t('eval.sb.col.costRedo')}</th>
                <th>{t('eval.sb.col.timeServed', { basis: fmtS.timeBasis(board.time_basis.served) })}</th>
                <th>{t('eval.sb.col.timeRedo', { basis: fmtS.timeBasis(board.time_basis.evaluation) })}</th>
                <th>{t('eval.sb.col.reviewsReceived')}</th><th>{t('eval.sb.col.reviewsWritten')}</th>
                <th>{t('eval.sb.col.reviewTokens')}</th><th>{t('eval.sb.col.reviewCost')}</th>
              </tr>
            </thead>
            <tbody>
              {board.models.map((m) => (
                <tr key={`${m.config_id ?? 'removed'}@${m.config_version ?? ''}`} data-eval-model={m.config_id ?? ''}>
                  <th scope="row" className="ev-model-cell">
                    <div className="ev-wrap">{names.model(m)}</div>
                    {!m.takes_part && <Chip tone="pending">{t('eval.sb.notTakingPart')}</Chip>}
                    {m.earlier_version && <Chip tone="stale" title={t('eval.sb.earlier.hint')}>{t('eval.sb.earlier')}</Chip>}
                  </th>
                  {m.figures ? <FigureCells f={m.figures} /> : <td colSpan={cols} className="faint">{t('eval.sb.noFigures')}</td>}
                  <ReviewCells m={m} />
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

// ─── window and minimum ────────────────────────────────────────────────────

const WINDOW_LABELS: Record<WindowField, 'eval.sb.window' | 'eval.sb.minResults'> = { window_s: 'eval.sb.window', min_results: 'eval.sb.minResults' };

/** The kind's window and minimum; the save names the kind's version. A 409 `version_conflict` keeps the draft and offers a
 * reload; a new board (a reload, the saved answer) replaces the draft. */
function WindowForm({ board, reload, reloading }: { board: EvalScoreboard; reload: () => void; reloading: boolean }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const id = useId();
  const [draft, setDraft] = useState<WindowDraft>(() => windowDraft(board));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  useEffect(() => { setDraft(windowDraft(board)); setError(null); }, [board]);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const dirty = windowDirty(board, draft);
  const invalid = windowInvalid(draft);
  const body = windowBody(board, draft, board.version);
  const save = async () => {
    if (!body || busy || conflict) return;
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await patchEvalKind(board.kind, body);
      setSaved(true);
      reload();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  const edit = (field: WindowField, text: string) => { setSaved(false); setDraft({ ...draft, [field]: text }); };
  return (
    <section className="panel" aria-labelledby={id} data-eval-window-version={board.version}>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.window.title')}</h2><span className="grow" />{dirty && <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>{t('eval.unsaved')}</Chip>}</div>
      <div className="panel-b stack">
        <p className="ev-meta">{t('eval.sb.window.version', { version: board.version, kind: labels.taskKind(board.kind) })}</p>
        {conflict ? (
          <div className="callout warn" role="alert">
            <AlertTriangle aria-hidden />
            <p className="grow">{t('eval.conflict')}</p>
            <Button size="sm" icon={<RefreshCw />} loading={reloading} onClick={reload}>{t('eval.reload')}</Button>
          </div>
        ) : <ErrorNotice error={error} />}
        {saved && !dirty && <p className="callout ok slim" role="status"><Check aria-hidden /> {t('eval.sb.window.saved')}</p>}
        <form className="form-grid" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          {(['window_s', 'min_results'] as WindowField[]).map((field) => {
            const [min, max] = WINDOW_BOUNDS[field];
            const bad = invalid.includes(field);
            const fieldId = `${id}-${field}`;
            return (
              <div className="field" key={field}>
                <label htmlFor={fieldId}>{t(WINDOW_LABELS[field])}</label>
                <input id={fieldId} className="input" inputMode="numeric" autoComplete="off" value={draft[field]} disabled={busy} aria-invalid={bad || undefined}
                  aria-describedby={`${fieldId}-hint`} data-eval-field={field} onChange={(e) => edit(field, e.target.value)} />
                <span id={`${fieldId}-hint`} className={bad ? 'field-error' : 'field-hint'}>
                  {bad ? t('eval.range', { min: fmt.number(min), max: fmt.number(max) })
                    : field === 'window_s' ? t('eval.sb.window.hint', { duration: labels.duration(windowValue(draft, 'window_s')) }) : t('eval.sb.minResults.hint')}
                </span>
              </div>
            );
          })}
          <div className="ev-actions span-2">
            <Button type="submit" variant="primary" icon={<Save />} loading={busy} focusableWhenDisabled disabled={!dirty || !body || conflict}>{t('eval.sb.window.save')}</Button>
          </div>
        </form>
      </div>
    </section>
  );
}

// ─── history by epoch ──────────────────────────────────────────────────────

function EpochsTable({ board, name }: { board: EvalScoreboard; name: (configId: string | null, version: number | null) => string }) {
  const { t, fmt } = useI18n();
  const id = useId();
  if (board.epochs.length === 0) return null;
  return (
    <section className="panel" aria-labelledby={id}>
      <div className="panel-h"><h2 id={id}>{t('eval.sb.epochs.title')}</h2></div>
      <div className="panel-b stack-sm">
        <p className="ev-note">{t('eval.sb.epochs.about')}</p>
        <div className="table-wrap">
          <table className="t dense ev-epochs">
            <thead><tr><th>{t('eval.sb.col.epoch')}</th><th>{t('eval.sb.col.from')}</th><th>{t('eval.sb.col.to')}</th><th>{t('eval.sb.col.results')}</th><th>{t('eval.sb.col.perModel')}</th></tr></thead>
            <tbody>
              {board.epochs.map((e) => (
                <tr key={e.epoch} data-eval-epoch={e.epoch}>
                  <td>{fmt.number(e.epoch)} {e.current && <Chip tone="accent">{t('eval.sb.epoch.current')}</Chip>}</td>
                  <td>{e.from ? fmt.dateTime(e.from) : t('eval.sb.epoch.start')}</td>
                  <td>{e.to ? fmt.dateTime(e.to) : t('eval.sb.epoch.now')}</td>
                  <td>{fmt.number(e.results)}</td>
                  <td>{e.models.length === 0 ? '—' : e.models.map((m) => t('eval.sb.epoch.model', { name: name(m.config_id, m.config_version), results: fmt.number(m.results), availability: fmt.number(m.availability) })).join('; ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
