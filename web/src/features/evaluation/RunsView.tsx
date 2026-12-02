// Benchmark runs (scoring E4 Part C, evaluation-live.md §3.8): the runs loaded into the index, newest finished first, with
// their model (and whether it maps to a configuration), setup, case sets, figures (unknown tokens and cost read unknown,
// never 0), and whether each ranks in the Fixed ranking or why it stays apart. Remove asks first; the run leaves the
// ranking and the list (its files stay). After a remove, focus goes to the result line (the row may be gone). The table
// scrolls in its own box at every width (12 columns overflow a 1280 px screen in English); Remove stays pinned to the
// box's right edge (`evaluation.css`).

import { AlertTriangle, ChevronLeft, ChevronRight, RefreshCw, Trash2 } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { isApiError } from '../../api/client';
import {
  EVAL_POLICIES, EVAL_RUNS_PAGE, EVAL_TASK_KINDS, getEvalRuns, removeEvalRun,
  type EvalPolicy, type EvalRun, type EvalTaskKind,
} from '../../api/evaluation';
import { Chip } from '../../components/ui/Badges';
import { Button, IconButton } from '../../components/ui/Button';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { clampOffset, variantText } from './model';
import { useScoreFormat } from './scoreLabels';

const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };
const shortId = (id: string) => id.slice(0, 8);

export function RunsView() {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  const kindId = useId();
  const policyId = useId();
  const [kind, setKind] = useState<EvalTaskKind | ''>('');
  const [policy, setPolicy] = useState<EvalPolicy | ''>('');
  const [removed, setRemoved] = useState(false);
  const [offset, setOffset] = useState(0);
  const runs = useResource((signal) => getEvalRuns({ kind: kind || null, policy: policy || null, removed, offset, limit: EVAL_RUNS_PAGE }, { signal }), [kind, policy, removed, offset]);
  const [confirm, setConfirm] = useState<EvalRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ tone: 'ok' | 'warn'; text: string } | null>(null);
  const [removeError, setRemoveError] = useState<unknown>(null);
  const outcome = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  useEffect(() => {
    if (confirm !== null || !sent.current) return;
    sent.current = false;
    outcome.current?.focus(FOCUS_WITH_RING);
  }, [confirm]);
  const total = runs.data?.total;
  useEffect(() => {
    if (total !== undefined && offset > 0 && offset >= total) setOffset(clampOffset(total, EVAL_RUNS_PAGE, offset));
  }, [total, offset]);

  const filter = (apply: () => void) => { apply(); setOffset(0); };
  const ask = (run: EvalRun) => { sent.current = false; setConfirm(run); };
  const remove = async () => {
    const run = confirm;
    if (!run || busy) return;
    sent.current = true;
    setBusy(true);
    setRemoveError(null);
    setResult(null);
    try {
      await removeEvalRun(run.id);
      setResult({ tone: 'ok', text: t('eval.runs.remove.done', { id: shortId(run.id) }) });
    } catch (e) {
      if (isApiError(e) && e.code === 'run_removed') setResult({ tone: 'warn', text: t('eval.runs.remove.already', { id: shortId(run.id) }) });
      else setRemoveError(e);
    } finally {
      setBusy(false);
      setConfirm(null);
      runs.reload();
    }
  };

  const page = runs.data;
  return (
    <div className="stack" data-eval-runs>
      <p className="ev-note ev-wrap">{t('eval.runs.about')}</p>
      <div className="ev-filters">
        <div className="field">
          <label htmlFor={kindId}>{t('eval.sb.kind')}</label>
          <select id={kindId} className="select" value={kind} onChange={(e) => filter(() => setKind(e.target.value as EvalTaskKind | ''))}>
            <option value="">{t('eval.runs.kind.all')}</option>
            {EVAL_TASK_KINDS.map((k) => <option key={k} value={k}>{labels.taskKind(k)}</option>)}
          </select>
        </div>
        <div className="field">
          <label htmlFor={policyId}>{t('eval.sb.policy')}</label>
          <select id={policyId} className="select" value={policy} onChange={(e) => filter(() => setPolicy(e.target.value as EvalPolicy | ''))}>
            <option value="">{t('eval.runs.policy.all')}</option>
            {EVAL_POLICIES.map((p) => <option key={p} value={p}>{fmtS.policy(p)}</option>)}
          </select>
        </div>
        <label className="check"><input type="checkbox" checked={removed} onChange={(e) => filter(() => setRemoved(e.target.checked))} /> {t('eval.runs.removed')}</label>
        <span className="grow" />
        <Button size="sm" icon={<RefreshCw />} loading={runs.loading} onClick={runs.reload}>{t('eval.queue.refresh')}</Button>
      </div>
      {(result !== null || removeError !== null) && (
        <div ref={outcome} tabIndex={-1} className="stack-sm ev-outcome" data-eval-remove-outcome>
          {result && <p className={`callout ${result.tone} slim`} role="status">{result.tone === 'warn' && <AlertTriangle aria-hidden />}{result.text}</p>}
          <ErrorNotice error={removeError} />
        </div>
      )}
      {!page ? (runs.error ? <ErrorState error={runs.error} onRetry={runs.reload} /> : <SkeletonRows rows={3} cols={5} />) : (
        <section className="panel">
          <div className="panel-h"><h2>{t('eval.runs.title')}</h2></div>
          <div className="panel-b stack-sm">
            <ErrorNotice error={runs.error} onRetry={runs.reload} />
            {page.items.length === 0 ? <p className="faint">{t('eval.runs.none')}</p> : <RunTable runs={page.items} onRemove={ask} />}
            {page.total > 0 && (
              <nav className="ev-pager" aria-label={t('eval.runs.title')}>
                <span className="faint small">{t('eval.queue.range', { from: fmt.number(Math.min(offset + 1, page.total)), to: fmt.number(Math.min(offset + page.items.length, page.total)), total: fmt.number(page.total) })}</span>
                <span className="grow" />
                <IconButton size="sm" icon={<ChevronLeft />} label={t('eval.queue.prev')} focusableWhenDisabled disabled={offset <= 0 || runs.loading} onClick={() => setOffset(Math.max(0, offset - EVAL_RUNS_PAGE))} />
                <IconButton size="sm" icon={<ChevronRight />} label={t('eval.queue.next')} focusableWhenDisabled disabled={offset + EVAL_RUNS_PAGE >= page.total || runs.loading} onClick={() => setOffset(offset + EVAL_RUNS_PAGE)} />
              </nav>
            )}
          </div>
        </section>
      )}
      {confirm && (
        <ConfirmDialog
          title={t('eval.runs.remove.title')}
          body={t('eval.runs.remove.body', { id: shortId(confirm.id), model: [confirm.model.label ?? confirm.model.identity, confirm.model.model_id].filter(Boolean).join(' · ') })}
          confirmLabel={t('eval.runs.remove.confirm')}
          danger
          busy={busy}
          finalFocus={() => !sent.current}
          onConfirm={() => void remove()}
          onClose={() => { if (!busy) setConfirm(null); }}
        />
      )}
    </div>
  );
}

/** One row per run, from the documented fields only (never artifact paths: the server sends none). */
function RunTable({ runs, onRemove }: { runs: EvalRun[]; onRemove: (run: EvalRun) => void }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtS = useScoreFormat();
  return (
    <div className="table-wrap">
      <table className="t dense ev-runs">
        <thead>
          <tr>
            <th>{t('eval.runs.col.run')}</th><th>{t('eval.runs.col.kind')}</th><th>{t('eval.runs.col.model')}</th><th>{t('eval.runs.col.setup')}</th>
            <th>{t('eval.runs.col.cases')}</th><th>{t('eval.runs.col.pass')}</th><th>{t('eval.runs.col.results')}</th><th>{t('eval.runs.col.spend')}</th>
            <th>{t('eval.runs.col.time')}</th><th>{t('eval.runs.col.ranks')}</th><th>{t('eval.runs.col.loaded')}</th>
            <th className="act"><span className="sr-only">{t('eval.runs.col.actions')}</span></th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const f = r.figures;
            const unavailable = Object.values(f.availability).reduce((a, b) => a + b, 0);
            const variant = variantText(r.variant);
            return (
              <tr key={r.id} data-eval-run={r.id}>
                <td>
                  <div className="mono">{shortId(r.id)}</div>
                  <Chip tone={r.status === 'completed' ? 'ok' : 'warn'}>{fmtS.runStatus(r.status)}</Chip>
                  {r.simulated && <Chip tone="pending">{t('eval.runs.simulated')}</Chip>}
                  <div className="faint small">{fmt.dateTime(r.finished_at)}</div>
                </td>
                <td>{labels.taskKind(r.kind)}<div className="faint small">{fmtS.policy(r.policy)}</div></td>
                <td>
                  <div className="ev-wrap">{r.model.label ?? r.model.identity}</div>
                  <div className="faint small mono">{[r.model.provider, r.model.model_id].filter(Boolean).join(' / ')}</div>
                  {!r.model.mapped && <Chip tone="warn" title={t('eval.sb.notMapped.hint')}>{t('eval.sb.notMapped')}</Chip>}
                  {r.model.earlier_version && <Chip tone="stale" title={t('eval.sb.earlier.hint')}>{t('eval.sb.earlier')}</Chip>}
                </td>
                <td>
                  {t('eval.runs.setup', { arm: r.arm, purpose: r.purpose, k: fmt.number(r.k) })}
                  {variant && <div className="faint small mono ev-variant" data-eval-variant>{t('eval.runs.variant', { variant })}</div>}
                </td>
                <td>{r.case_sets.map((s, i) => <div key={i} className="small">{t('eval.runs.caseSet', { family: s.family ?? '—', version: s.version ?? '', cases: fmt.number(s.cases) })}</div>)}</td>
                <td>
                  {f.judged === 0 ? '—' : t('eval.sb.rate', { count: fmt.number(f.passed), of: fmt.number(f.judged), pct: fmtS.pct(f.rate) })}
                  {f.wilson && <div className="faint small">{fmtS.rateRange(f.wilson)}</div>}
                </td>
                <td>
                  {f.expected !== null ? t('eval.runs.results', { results: fmt.number(f.results), expected: fmt.number(f.expected) }) : fmt.number(f.results)}
                  <div className="faint small">{t('eval.runs.asked', { n: fmt.number(f.asked) })} · {t('eval.runs.availability', { n: fmt.number(unavailable) })}</div>
                </td>
                <td>
                  <div>{t('eval.runs.calls', { n: fmt.number(f.calls) })}</div>
                  <div className="small" data-eval-figure="tokens">{fmtS.tokens(f.tokens)}</div>
                  <div className="small" data-eval-figure="cost">{fmtS.cost(f.cost)}</div>
                </td>
                <td data-eval-figure="time">{fmtS.ms(f.median_wall_ms)}</td>
                <td data-eval-ranks={r.eligible ? 'yes' : r.apart_reason ?? 'removed'}>
                  {r.removed_at ? <Chip tone="pending">{t('eval.runs.removedAt', { when: fmt.dateTime(r.removed_at) })}</Chip>
                    : r.eligible ? <Chip tone="ok">{t('eval.runs.eligible')}</Chip>
                      : <Chip tone="warn">{t('eval.runs.apart', { reason: fmtS.apart(r.apart_reason ?? '') })}</Chip>}
                </td>
                <td>
                  <div className="small">{fmt.dateTime(r.loaded_at)}</div>
                  {r.loader?.name && <div className="faint small">{t('eval.runs.loadedBy', { name: r.loader.name })}</div>}
                </td>
                <td className="act">
                  {!r.removed_at && <Button size="sm" variant="ghost" icon={<Trash2 />} aria-label={t('eval.runs.remove.label', { id: shortId(r.id) })} onClick={() => onRemove(r)}>{t('eval.runs.remove')}</Button>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
