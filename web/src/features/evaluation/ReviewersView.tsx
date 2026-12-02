// Reviewers (scoring E5, evaluation-review.md; evaluation-pages.md §3.2): per kind the loaded reviewer item set and one
// row per reviewer identity (configuration, its version, the prompt version, the packet mode) with its status - the newest
// passed or failed test, else running, else incomplete, else untested - and the test that decides it: errors caught with
// the lower bound of the catch rate on a bar marked at P17's pass mark, right items failed, classes, tokens (unknown, never
// 0) and date; then the reviews it wrote and how many count. "Start a test" asks first (it spends: one call per item) and
// names the packet mode; the server tests the configuration's current identity and the result line names the version it
// tested. The test list is paged like the job list; a running test is cancelled after a confirmation; a test's items open
// in a drawer (the team's items and the reviewer's answers). Administrators only: no packet, review text or anything of a
// requester is shown (the server sends none). After a start or a cancel, focus goes to the result line; Refresh and the
// pager stay focusable while they load.

import { AlertTriangle, ChevronLeft, ChevronRight, ListChecks, Play, RefreshCw, X } from 'lucide-react';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { isApiError } from '../../api/client';
import {
  cancelEvalReviewerTest, EVAL_PACKET_MODES, EVAL_REVIEWER_RULE, EVAL_REVIEWER_TESTS_PAGE, EVAL_TASK_KINDS, getEvalReviewerItems,
  getEvalReviewers, getEvalReviewerTest, getEvalReviewerTests, postEvalReviewerTest,
  type EvalClassCounts, type EvalIdentityTest, type EvalPacketMode, type EvalReviewerIdentity, type EvalReviewerItemSet,
  type EvalReviewers, type EvalReviewerTest, type EvalReviewerTestItem, type EvalTaskKind,
} from '../../api/evaluation';
import { Chip, type Tone } from '../../components/ui/Badges';
import { Button, IconButton } from '../../components/ui/Button';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { Drawer } from '../../components/ui/Drawer';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { clampOffset, lowerBoundBar, testTokens } from './model';
import { useScoreFormat } from './scoreLabels';

const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };
const shortId = (id: string) => id.slice(0, 8);
const STATUS_TONE: Record<string, Tone> = { passed: 'ok', failed: 'err', running: 'accent', incomplete: 'warn', cancelled: 'pending', untested: 'pending' };
/** Item classes in the order the server scores them (`review_rules.ITEM_CLASSES`); a newer class follows, shown raw. */
const CLASS_ORDER = ['right', 'check', 'request', 'geometry', 'natural'];
const START_REFUSALS: Record<string, MessageKey> = {
  test_running: 'eval.rv.start.running', no_item_set: 'eval.rv.start.noItemSet', item_set_unavailable: 'eval.rv.start.itemSetUnavailable',
};

type Outcome = { tone: 'ok' | 'warn'; text: string };
type Ask = { kind: 'start'; identity: EvalReviewerIdentity } | { kind: 'cancel'; test: EvalReviewerTest };

function useReviewerFormat() {
  const { t, fmt } = useI18n();
  return useMemo(() => {
    const coded = (prefix: string, code: string) => (hasKey(`${prefix}${code}`) ? t(`${prefix}${code}` as MessageKey) : code);
    return {
      status: (s: string) => coded('eval.rv.status.', s),
      mode: (m: string) => coded('eval.rv.mode.', m),
      trigger: (tr: string) => coded('eval.rv.trigger.', tr),
      klass: (c: string) => coded('eval.rv.class.', c),
      verdict: (v: string) => coded('eval.rv.verdict.', v),
      reason: (r: string) => coded('eval.rv.notUsable.', r),
      /** A share with one decimal, so 0.699 (fails P17) never reads as 70 %. */
      share: (v: number | null | undefined) => (typeof v === 'number' && Number.isFinite(v) ? fmt.number(v, { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 }) : '—'),
      name: (label: string | null, modelId: string | null) => [label ?? t('eval.sb.removedConfig'), modelId].filter(Boolean).join(' · '),
    };
  }, [t, fmt]);
}

export function ReviewersView() {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtR = useReviewerFormat();
  const kindId = useId();
  const modeId = useId();
  const [kind, setKind] = useState<EvalTaskKind>('part_model');
  const [offset, setOffset] = useState(0);
  const reviewers = useResource((signal) => getEvalReviewers(kind, { signal }), [kind]);
  const tests = useResource((signal) => getEvalReviewerTests({ kind, offset, limit: EVAL_REVIEWER_TESTS_PAGE }, { signal }), [kind, offset]);
  const sets = useResource((signal) => getEvalReviewerItems(kind, { signal }), [kind]);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [mode, setMode] = useState<EvalPacketMode>('image');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Outcome | null>(null);
  const [writeError, setWriteError] = useState<unknown>(null);
  const [drawer, setDrawer] = useState<string | null>(null);
  // As the queue's cancel: once a start or a cancel was sent, focus goes to the result line after the dialog closed (the
  // row may change under it); a dismissed dialog returns focus to its opener.
  const outcome = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  useEffect(() => {
    if (ask !== null || !sent.current) return;
    sent.current = false;
    outcome.current?.focus(FOCUS_WITH_RING);
  }, [ask]);
  const total = tests.data?.total;
  useEffect(() => {
    if (total !== undefined && offset > 0 && offset >= total) setOffset(clampOffset(total, EVAL_REVIEWER_TESTS_PAGE, offset));
  }, [total, offset]);

  const refresh = () => { reviewers.reload(); tests.reload(); sets.reload(); };
  const open = (next: Ask) => { sent.current = false; setMode('image'); setAsk(next); };
  const send = async () => {
    const asked = ask;
    if (!asked || busy) return;
    sent.current = true;
    setBusy(true);
    setWriteError(null);
    setResult(null);
    try {
      if (asked.kind === 'start') {
        const { test } = await postEvalReviewerTest({ kind, config_id: asked.identity.config_id, packet_mode: mode });
        setResult({ tone: 'ok', text: t('eval.rv.start.done', { id: shortId(test.id), name: fmtR.name(test.label, test.model_id), version: test.config_version, mode: fmtR.mode(test.packet_mode), items: fmt.number(test.items) }) });
      } else {
        await cancelEvalReviewerTest(asked.test.id);
        setResult({ tone: 'ok', text: t('eval.rv.cancel.done', { id: shortId(asked.test.id) }) });
      }
    } catch (e) {
      if (isApiError(e) && asked.kind === 'start' && START_REFUSALS[e.code]) setResult({ tone: 'warn', text: t(START_REFUSALS[e.code]) });
      else if (isApiError(e) && asked.kind === 'start' && e.code === 'model_not_usable') {
        const reason = typeof e.details.reason === 'string' ? fmtR.reason(e.details.reason) : t('eval.unknown');
        setResult({ tone: 'warn', text: t('eval.rv.start.notUsable', { reason }) });
      } else if (isApiError(e) && asked.kind === 'cancel' && e.code === 'test_finished') {
        const ended = typeof e.details.status === 'string' ? fmtR.status(e.details.status) : t('eval.unknown');
        setResult({ tone: 'warn', text: t('eval.rv.cancel.already', { id: shortId(asked.test.id), status: ended }) });
      } else setWriteError(e);
    } finally {
      setBusy(false);
      setAsk(null);
      refresh();
    }
  };

  const board = reviewers.data;
  const page = tests.data;
  return (
    <div className="stack" data-eval-reviewers>
      <p className="ev-note ev-wrap">{t('eval.rv.about')}</p>
      <div className="ev-filters">
        <div className="field">
          <label htmlFor={kindId}>{t('eval.sb.kind')}</label>
          <select id={kindId} className="select" value={kind} onChange={(e) => { setKind(e.target.value as EvalTaskKind); setOffset(0); }}>
            {EVAL_TASK_KINDS.map((k) => <option key={k} value={k}>{labels.taskKind(k)}</option>)}
          </select>
        </div>
        <span className="grow" />
        {/* `loading`, not `disabled`: a natively disabled button drops a keyboard user's focus to the page start */}
        <Button size="sm" icon={<RefreshCw />} loading={reviewers.loading || tests.loading || sets.loading} onClick={refresh}>{t('eval.queue.refresh')}</Button>
      </div>
      {(result !== null || writeError !== null) && (
        <div ref={outcome} tabIndex={-1} className="stack-sm ev-outcome" data-eval-rv-outcome>
          {result && <p className={`callout ${result.tone} slim`} role="status">{result.tone === 'warn' && <AlertTriangle aria-hidden />}{result.text}</p>}
          <ErrorNotice error={writeError} />
        </div>
      )}
      {!board ? (reviewers.error ? <ErrorState error={reviewers.error} onRetry={reviewers.reload} /> : <SkeletonRows rows={3} cols={5} />) : (
        <>
          <ErrorNotice error={reviewers.error} onRetry={reviewers.reload} />
          <ItemSetPanel board={board} sets={sets.data?.items} />
          <IdentityTable board={board} onStart={(identity) => open({ kind: 'start', identity })} onItems={setDrawer} />
        </>
      )}
      <section className="panel">
        <div className="panel-h"><h2>{t('eval.rv.tests')}</h2></div>
        <div className="panel-b stack-sm">
          {!page ? (tests.error ? <ErrorState error={tests.error} onRetry={tests.reload} /> : <SkeletonRows rows={3} cols={5} />) : (
            <>
              <ErrorNotice error={tests.error} onRetry={tests.reload} />
              {page.items.length === 0 ? <p className="faint">{t('eval.rv.tests.none')}</p> : <TestTable tests={page.items} onCancel={(test) => open({ kind: 'cancel', test })} onItems={setDrawer} />}
              {page.total > 0 && (
                <nav className="ev-pager" aria-label={t('eval.rv.tests')}>
                  <span className="faint small">{t('eval.queue.range', { from: fmt.number(Math.min(offset + 1, page.total)), to: fmt.number(Math.min(offset + page.items.length, page.total)), total: fmt.number(page.total) })}</span>
                  <span className="grow" />
                  <IconButton size="sm" icon={<ChevronLeft />} label={t('eval.queue.prev')} focusableWhenDisabled disabled={offset <= 0 || tests.loading} onClick={() => setOffset(Math.max(0, offset - EVAL_REVIEWER_TESTS_PAGE))} />
                  <IconButton size="sm" icon={<ChevronRight />} label={t('eval.queue.next')} focusableWhenDisabled disabled={offset + EVAL_REVIEWER_TESTS_PAGE >= page.total || tests.loading} onClick={() => setOffset(offset + EVAL_REVIEWER_TESTS_PAGE)} />
                </nav>
              )}
            </>
          )}
        </div>
      </section>
      {ask?.kind === 'start' && (
        <ConfirmDialog
          title={t('eval.rv.start.title')}
          body={(
            <div className="stack-sm">
              <p>{t('eval.rv.start.body', { name: fmtR.name(ask.identity.label, ask.identity.model_id), version: ask.identity.config_version, items: fmt.number(board?.item_set ? Object.values(board.item_set.counts.by_class).reduce((a, b) => a + b, 0) : 0) })}</p>
              <div className="field">
                <label htmlFor={modeId}>{t('eval.rv.start.mode')}</label>
                <select id={modeId} className="select" value={mode} disabled={busy} onChange={(e) => setMode(e.target.value as EvalPacketMode)}>
                  {EVAL_PACKET_MODES.map((m) => <option key={m} value={m}>{fmtR.mode(m)}</option>)}
                </select>
                <span className="field-hint">{t(mode === 'text' ? 'eval.rv.start.textHint' : 'eval.rv.start.imageHint')}</span>
              </div>
            </div>
          )}
          confirmLabel={t('eval.rv.start.confirm')}
          busy={busy}
          finalFocus={() => !sent.current}
          onConfirm={() => void send()}
          onClose={() => { if (!busy) setAsk(null); }}
        />
      )}
      {ask?.kind === 'cancel' && (
        <ConfirmDialog
          title={t('eval.rv.cancel.title')}
          body={t('eval.rv.cancel.body', { id: shortId(ask.test.id), name: fmtR.name(ask.test.label, ask.test.model_id) })}
          confirmLabel={t('eval.rv.cancel.confirm')}
          danger
          busy={busy}
          finalFocus={() => !sent.current}
          onConfirm={() => void send()}
          onClose={() => { if (!busy) setAsk(null); }}
        />
      )}
      {drawer && <TestDrawer id={drawer} onClose={() => setDrawer(null)} />}
    </div>
  );
}

// ─── the item set ──────────────────────────────────────────────────────────

/** The classes of `byClass` in the server's order, a newer one last. */
const classesOf = (byClass: Record<string, unknown>) =>
  [...CLASS_ORDER.filter((c) => c in byClass), ...Object.keys(byClass).filter((c) => !CLASS_ORDER.includes(c))];

function ItemSetPanel({ board, sets }: { board: EvalReviewers; sets: EvalReviewerItemSet[] | undefined }) {
  const { t, fmt } = useI18n();
  const fmtR = useReviewerFormat();
  const set = board.item_set;
  return (
    <section className="panel" data-eval-item-set={set ? `${set.family}/${set.version}` : ''}>
      <div className="panel-h"><h2>{t('eval.rv.itemSet.title')}</h2></div>
      <div className="panel-b stack-sm">
        {set ? (
          <>
            <p><strong>{t('eval.rv.itemSet.current', { family: set.family, version: set.version, right: fmt.number(set.counts.right), wrong: fmt.number(set.counts.wrong) })}</strong></p>
            <p className="faint small">{t('eval.rv.itemSet.classes', { classes: classesOf(set.counts.by_class).map((c) => `${fmtR.klass(c)} ${fmt.number(set.counts.by_class[c])}`).join(' · ') })}</p>
          </>
        ) : <p className="callout warn slim"><AlertTriangle aria-hidden />{t('eval.rv.itemSet.none')}</p>}
        <p className="ev-note">{t('eval.rv.rule', { bound: fmtR.share(EVAL_REVIEWER_RULE.minLowerBound), right: fmtR.share(EVAL_REVIEWER_RULE.maxRightFailed) })} {t('eval.rv.promptVersion', { version: board.prompt_version })}</p>
        {sets && sets.length > 0 && (
          <details className="ev-fold" data-eval-item-sets>
            <summary>{t('eval.rv.sets', { n: fmt.number(sets.length) })}</summary>
            <ul className="ev-plain">
              {sets.map((s) => (
                <li key={s.id}>
                  {t('eval.rv.set', { family: s.family, version: s.version, right: fmt.number(s.counts.right), wrong: fmt.number(s.counts.wrong), when: fmt.dateTime(s.loaded_at) })}
                  {s.loader?.name ? ` ${t('eval.runs.loadedBy', { name: s.loader.name })}` : ''}{' '}
                  {s.current ? <Chip tone="ok">{t('eval.rv.set.current')}</Chip> : s.archived_at ? <Chip tone="pending">{t('eval.rv.set.archived', { when: fmt.dateTime(s.archived_at) })}</Chip> : null}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </section>
  );
}

// ─── shared cells ──────────────────────────────────────────────────────────

/** The Wilson lower bound of the catch rate as text and on a bar from 0 to 1 marked at P17's pass mark. */
function LowerBound({ value }: { value: number | null }) {
  const { t } = useI18n();
  const fmtR = useReviewerFormat();
  const bar = lowerBoundBar(value);
  if (!bar) return null;
  const text = t('eval.rv.bound', { bound: fmtR.share(value) });
  return (
    <span className="ev-rate" data-eval-bound={value ?? ''}>
      <span className="faint small">{text}</span>
      <span className="ev-ibar" role="img" aria-label={t('eval.rv.boundBar', { bound: fmtR.share(value), mark: fmtR.share(EVAL_REVIEWER_RULE.minLowerBound) })}>
        <span className="ev-ibar-range" style={{ left: '0%', width: `${bar.width}%` }} />
        <span className="ev-ibar-mark" style={{ left: `${bar.mark}%` }} />
      </span>
    </span>
  );
}

/** The numbers of a closed test (`catch` / `n` or `wrong_caught` / `wrong_items`); a running test has none yet. */
type Closed = { closed: boolean; caught: number | null; n: number | null; lowerBound: number | null; rightFailed: number | null; rightItems: number | null; byClass: Record<string, EvalClassCounts> | null };

function CatchCell({ c }: { c: Closed }) {
  const { t, fmt } = useI18n();
  if (!c.closed || c.caught === null || c.n === null) return <td data-eval-figure="catch" className="faint">—</td>;
  return (
    <td data-eval-figure="catch">
      <div>{t('eval.rv.of', { count: fmt.number(c.caught), of: fmt.number(c.n) })}</div>
      <LowerBound value={c.lowerBound} />
    </td>
  );
}

function FalseFailCell({ c }: { c: Closed }) {
  const { t, fmt } = useI18n();
  const fmtR = useReviewerFormat();
  if (!c.closed || c.rightFailed === null || c.rightItems === null) return <td data-eval-figure="false-fails" className="faint">—</td>;
  return (
    <td data-eval-figure="false-fails">
      {t('eval.rv.of', { count: fmt.number(c.rightFailed), of: fmt.number(c.rightItems) })}
      {c.rightItems > 0 && <div className="faint small">{fmtR.share(c.rightFailed / c.rightItems)}</div>}
    </td>
  );
}

/** Per class the items caught (answered `fail`) of the items; right items are the false-fail column; unknown and invalid
 * answers summed. */
function ClassCell({ c }: { c: Closed }) {
  const { t, fmt } = useI18n();
  const fmtR = useReviewerFormat();
  if (!c.closed || !c.byClass) return <td data-eval-figure="classes" className="faint">—</td>;
  const byClass = c.byClass;
  const keys = classesOf(byClass).filter((k) => k !== 'right');
  const unknown = Object.values(byClass).reduce((a, v) => a + (v.unknown ?? 0), 0);
  const invalid = Object.values(byClass).reduce((a, v) => a + (v.invalid ?? 0), 0);
  return (
    <td data-eval-figure="classes">
      {keys.map((k) => <div key={k} className="small">{t('eval.rv.classCaught', { klass: fmtR.klass(k), count: fmt.number(byClass[k].fail ?? 0), of: fmt.number(byClass[k].items ?? 0) })}</div>)}
      {(unknown > 0 || invalid > 0) && <div className="faint small">{t('eval.rv.unknownInvalid', { unknown: fmt.number(unknown), invalid: fmt.number(invalid) })}</div>}
    </td>
  );
}

function TokensCell({ closed, tokens }: { closed: boolean; tokens: { tokens_in: number | null; tokens_out: number | null } }) {
  const fmtS = useScoreFormat();
  // a closed test with a count missing is unknown, never 0; a running test has no figures yet
  return <td data-eval-figure="tokens" className={closed ? undefined : 'faint'}>{closed ? fmtS.tokens(testTokens(tokens)) : '—'}</td>;
}

const fromIdentity = (test: EvalIdentityTest | null): Closed => ({
  closed: !!test?.finished_at, caught: test?.catch ?? null, n: test?.n ?? null, lowerBound: test?.lower_bound ?? null,
  rightFailed: test?.right_failed ?? null, rightItems: test?.right_items ?? null, byClass: test?.by_class ?? null,
});
const fromTest = (test: EvalReviewerTest): Closed => ({
  closed: !!test.finished_at, caught: test.wrong_caught, n: test.wrong_items, lowerBound: test.lower_bound,
  rightFailed: test.right_failed, rightItems: test.right_items, byClass: test.by_class,
});

// ─── identities ────────────────────────────────────────────────────────────

function IdentityTable({ board, onStart, onItems }: { board: EvalReviewers; onStart: (identity: EvalReviewerIdentity) => void; onItems: (testId: string) => void }) {
  const { t, fmt } = useI18n();
  const fmtR = useReviewerFormat();
  return (
    <section className="panel">
      <div className="panel-h"><h2>{t('eval.rv.identities')}</h2></div>
      <div className="panel-b stack-sm">
        {board.identities.length === 0 ? <p className="faint">{t('eval.rv.none')}</p> : (
          <div className="table-wrap">
            <table className="t dense ev-reviewers">
              <thead>
                <tr>
                  <th>{t('eval.rv.col.reviewer')}</th><th>{t('eval.rv.col.status')}</th><th>{t('eval.rv.col.catch')}</th>
                  <th>{t('eval.rv.col.falseFails')}</th><th>{t('eval.rv.col.classes')}</th><th>{t('eval.rv.col.tokens')}</th>
                  <th>{t('eval.rv.col.date')}</th><th>{t('eval.rv.col.reviews')}</th>
                  <th className="act"><span className="sr-only">{t('eval.rv.col.actions')}</span></th>
                </tr>
              </thead>
              <tbody>
                {board.identities.map((i) => {
                  const test = i.test;
                  const c = fromIdentity(test);
                  const name = fmtR.name(i.label, i.model_id);
                  return (
                    <tr key={`${i.config_id}@${i.config_version}/${i.prompt_version}/${i.packet_mode}`} data-eval-reviewer={`${i.config_id}@${i.config_version}/${i.packet_mode}`} data-eval-reviewer-status={i.status}>
                      <th scope="row" className="ev-model-cell">
                        <div className="ev-wrap">{i.label}</div>
                        <div className="faint small mono ev-wrap">{i.model_id}</div>
                        <div className="faint small">{t('eval.rv.version', { version: i.config_version, prompt: i.prompt_version })} · {fmtR.mode(i.packet_mode)}</div>
                        {!i.current && <Chip tone="stale" title={t('eval.rv.earlier.hint')}>{t('eval.rv.earlier')}</Chip>}
                      </th>
                      <td>
                        <Chip tone={STATUS_TONE[i.status] ?? 'pending'}>{fmtR.status(i.status)}</Chip>
                        {i.running_test_id && i.status !== 'running' && <Chip tone="accent">{t('eval.rv.retestRunning')}</Chip>}
                        {test && <div className="faint small">{t('eval.rv.testOf', { id: shortId(test.id), trigger: fmtR.trigger(test.trigger) })}</div>}
                        {test && <Button size="sm" variant="ghost" icon={<ListChecks />} aria-label={t('eval.rv.items.label', { id: shortId(test.id) })} onClick={() => onItems(test.id)}>{t('eval.rv.items')}</Button>}
                      </td>
                      <CatchCell c={c} />
                      <FalseFailCell c={c} />
                      <ClassCell c={c} />
                      <TokensCell closed={c.closed} tokens={test ?? { tokens_in: null, tokens_out: null }} />
                      <td data-eval-figure="date" className="small">
                        {test?.finished_at ? fmt.dateTime(test.finished_at) : test?.created_at ? t('eval.rv.startedAt', { when: fmt.dateTime(test.created_at) }) : '—'}
                      </td>
                      <td data-eval-figure="reviews">{t('eval.rv.reviews', { written: fmt.number(i.reviews.written), counted: fmt.number(i.reviews.counted) })}</td>
                      <td className="act">
                        {i.current && board.item_set && <Button size="sm" variant="ghost" icon={<Play />} aria-label={t('eval.rv.start.label', { name })} onClick={() => onStart(i)}>{t('eval.rv.start')}</Button>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}

// ─── tests ─────────────────────────────────────────────────────────────────

function TestTable({ tests, onCancel, onItems }: { tests: EvalReviewerTest[]; onCancel: (test: EvalReviewerTest) => void; onItems: (testId: string) => void }) {
  const { t, fmt } = useI18n();
  const fmtR = useReviewerFormat();
  return (
    <div className="table-wrap">
      <table className="t dense ev-rtests">
        <thead>
          <tr>
            <th>{t('eval.rv.col.test')}</th><th>{t('eval.rv.col.reviewer')}</th><th>{t('eval.rv.col.catch')}</th>
            <th>{t('eval.rv.col.falseFails')}</th><th>{t('eval.rv.col.classes')}</th><th>{t('eval.rv.col.tokens')}</th>
            <th>{t('eval.rv.col.when')}</th>
            <th className="act"><span className="sr-only">{t('eval.rv.col.actions')}</span></th>
          </tr>
        </thead>
        <tbody>
          {tests.map((r) => {
            const c = fromTest(r);
            return (
              <tr key={r.id} data-eval-rtest={r.id}>
                <td>
                  <div className="mono">{shortId(r.id)}</div>
                  <Chip tone={STATUS_TONE[r.status] ?? 'pending'}>{fmtR.status(r.status)}</Chip>
                  <div className="faint small">{fmtR.trigger(r.trigger)}{r.actor?.name ? ` · ${t('eval.rv.by', { name: r.actor.name })}` : ''}</div>
                  <Button size="sm" variant="ghost" icon={<ListChecks />} aria-label={t('eval.rv.items.label', { id: shortId(r.id) })} onClick={() => onItems(r.id)}>{t('eval.rv.items')}</Button>
                </td>
                <td>
                  <div className="ev-wrap">{r.label ?? t('eval.sb.removedConfig')}</div>
                  <div className="faint small mono ev-wrap">{[r.provider, r.model_id].filter(Boolean).join(' / ')}</div>
                  <div className="faint small">{t('eval.rv.version', { version: r.config_version, prompt: r.prompt_version })} · {fmtR.mode(r.packet_mode)}</div>
                  {r.item_set && <div className="faint small">{t('eval.rv.testSet', { family: r.item_set.family, version: r.item_set.version, items: fmt.number(r.items) })}</div>}
                </td>
                <CatchCell c={c} />
                <FalseFailCell c={c} />
                <ClassCell c={c} />
                <TokensCell closed={c.closed} tokens={r} />
                <td className="small">
                  <div>{fmt.dateTime(r.created_at)}</div>
                  <div className="faint">{r.finished_at ? fmt.dateTime(r.finished_at) : fmtR.status('running')}</div>
                </td>
                <td className="act">
                  {r.status === 'running' && <Button size="sm" variant="ghost" icon={<X />} aria-label={t('eval.rv.cancel.label', { id: shortId(r.id) })} onClick={() => onCancel(r)}>{t('eval.rv.cancel')}</Button>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ─── one test's items ──────────────────────────────────────────────────────

const answerTone = (item: EvalReviewerTestItem): Tone =>
  item.verdict === 'unknown' || item.verdict === 'invalid' || item.valid === false ? 'warn' : item.expected && item.verdict === item.expected ? 'ok' : item.expected ? 'err' : 'pending';

/** The team's items of a test and the reviewer's answer to each (never a packet: the server sends none). */
function TestDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const fmtR = useReviewerFormat();
  const fmtS = useScoreFormat();
  const detail = useResource((signal) => getEvalReviewerTest(id, { signal }), [id]);
  const d = detail.data;
  const test = d?.test;
  return (
    <Drawer
      size="lg"
      title={t('eval.rv.drawer.title', { id: shortId(id) })}
      subtitle={test ? `${fmtR.name(test.label, test.model_id)} · ${t('eval.rv.version', { version: test.config_version, prompt: test.prompt_version })} · ${fmtR.mode(test.packet_mode)}` : undefined}
      onClose={onClose}
    >
      <div className="stack-sm" data-eval-test-detail={id}>
        {!d || !test ? (detail.error ? <ErrorState error={detail.error} onRetry={detail.reload} /> : <SkeletonRows rows={4} cols={4} />) : (
          <>
            <p className="ev-note">{t('eval.rv.drawer.about')}</p>
            <div className="ev-meta">
              <Chip tone={STATUS_TONE[test.status] ?? 'pending'}>{fmtR.status(test.status)}</Chip>
              {test.finished_at && test.wrong_caught !== null && test.wrong_items !== null && <span>{t('eval.rv.drawer.caught', { count: fmt.number(test.wrong_caught), of: fmt.number(test.wrong_items) })}</span>}
              {test.finished_at && test.right_failed !== null && test.right_items !== null && <span>{t('eval.rv.drawer.falseFails', { count: fmt.number(test.right_failed), of: fmt.number(test.right_items) })}</span>}
              {test.finished_at && test.check_caught !== null && test.check_items !== null && test.check_items > 0 && <span>{t('eval.rv.drawer.check', { count: fmt.number(test.check_caught), of: fmt.number(test.check_items) })}</span>}
              {test.finished_at && <span data-eval-figure="drawer-tokens">{fmtS.tokens(testTokens(test))}</span>}
              {test.rule_version && <span className="mono">{test.rule_version}</span>}
            </div>
            {test.finished_at && <LowerBound value={test.lower_bound} />}
            {!d.items_available && <p className="callout warn slim"><AlertTriangle aria-hidden />{t('eval.rv.drawer.unavailable')}</p>}
            <div className="table-wrap">
              <table className="t dense ev-items">
                <thead>
                  <tr>
                    <th>{t('eval.rv.col.item')}</th><th>{t('eval.rv.col.class')}</th><th>{t('eval.rv.col.expected')}</th>
                    <th>{t('eval.rv.col.what')}</th><th>{t('eval.rv.col.job')}</th><th>{t('eval.rv.col.answer')}</th>
                  </tr>
                </thead>
                <tbody>
                  {d.items.map((i) => (
                    <tr key={i.key} data-eval-item={i.key}>
                      <td className="mono">{i.key}</td>
                      <td>{i.class ? fmtR.klass(i.class) : '—'}</td>
                      <td>{i.expected ? fmtR.verdict(i.expected) : '—'}</td>
                      <td className="ev-wrap">{i.what ?? '—'}</td>
                      <td>{i.status ? labels.status(i.status) : '—'}</td>
                      <td data-eval-answer={i.verdict ?? ''}>
                        {i.verdict ? <Chip tone={answerTone(i)}>{fmtR.verdict(i.verdict)}</Chip> : '—'}
                        {i.valid === false && <div className="faint small">{t('eval.rv.invalidReply')}</div>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </Drawer>
  );
}
