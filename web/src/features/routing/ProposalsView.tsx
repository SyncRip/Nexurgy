// Settings → Evaluation → Proposals (administrators, `routing` flag; routing R4, `/admin/routing/proposals`): the open
// proposals of a new first model (one per kind at most), the newest hourly check with each kind's outcome in words, the
// selected proposal (`?proposal=`, the to-do item's link) and the answered ones (status and kind filters, pages of 20).
// The selected proposal shows the model first when it was made and the proposed one, the evidence frozen with it - the
// deciding policy's Fixed and Live rankings side by side (`.ev-rankings` stacks them at 375 px), the other policy's states
// below - and what holds now (list version, readiness, the rule's outcome). Approve asks first (a `ConfirmDialog` that is
// not `danger`: an approval is undone in Lists and order or by a later return, so it opens on its confirm button) and
// sends the evidence hash and list version this page showed; decline sends at once. Both need a reason. Each refusal (409)
// is a sentence with a Reload; nothing is retried by itself. With `evaluation` off a notice says so and Approve is
// disabled (decline works). After an answer, focus goes to the result line; Refresh and the pager stay focusable while
// they load. This view names models: the to-do item that links here never does.

import { AlertTriangle, Check, ChevronLeft, ChevronRight, RefreshCw, X } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { isApiError } from '../../api/client';
import {
  approveRoutingProposal, declineRoutingProposal, getRoutingProposal, getRoutingProposals, ROUTED_KINDS, ROUTING_PROPOSALS_PAGE,
  type RoutedKind, type RoutingEvidence, type RoutingEvidenceRanking, type RoutingPolicy, type RoutingProposal,
  type RoutingProposalCheck, type RoutingProposalModel, type RoutingProposalNow, type RoutingRankingSource,
} from '../../api/routing';
import { Chip, type Tone } from '../../components/ui/Badges';
import { Button, IconButton } from '../../components/ui/Button';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { clampOffset, type ViewFlags } from '../evaluation/model';
import { IntervalBar, StateChip } from '../evaluation/ScoreboardView';
import { useScoreFormat } from '../evaluation/scoreLabels';
import { useRoutingLabels } from './labels';
import { reasonValue } from './model';
import { ReasonField } from './parts';
import './routing.css';

type StatusFilter = 'answered' | 'all';
const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };
const STATUS_TONE: Record<string, Tone> = { open: 'pending', approved: 'ok', declined: 'warn', superseded: 'stale', withdrawn: 'stale' };
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function ProposalsView({ flags }: { flags: ViewFlags }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const [params] = useSearchParams();
  const selected = params.get('proposal');
  const [status, setStatus] = useState<StatusFilter>('answered');
  const [kind, setKind] = useState<RoutedKind | ''>('');
  const [offset, setOffset] = useState(0);
  // A proposal picked from a list here moves focus to its heading; one opened by a link (a to-do item) does not.
  const [picked, setPicked] = useState(false);
  const open = useResource((signal) => getRoutingProposals({ status: 'open' }, { signal }), []);
  const answered = useResource((signal) => getRoutingProposals({ status, kind: kind || null, offset }, { signal }), [status, kind, offset]);
  const detail = useResource((signal) => getRoutingProposal(selected ?? '', { signal }), [selected], { enabled: !!selected });
  const total = answered.data?.total;
  // The list shrank under the current page (an answer moved a proposal): go to its last page.
  useEffect(() => {
    if (total !== undefined && offset > 0 && offset >= total) setOffset(clampOffset(total, ROUTING_PROPOSALS_PAGE, offset));
  }, [total, offset]);

  if (!open.data) return open.error ? <ErrorState error={open.error} onRetry={open.reload} /> : <SkeletonRows rows={4} cols={3} />;
  const refresh = () => { open.reload(); answered.reload(); if (selected) detail.reload(); };
  const link = (id: string) => {
    const next = new URLSearchParams(params);
    next.set('section', 'evaluation');
    next.set('view', 'proposals');
    next.set('proposal', id);
    return `?${next}`;
  };
  const pick = () => setPicked(true);
  const shown = detail.data && detail.data.id === selected ? detail.data : null;
  const page = answered.data;
  return (
    <div className="stack rt-view" data-rt-proposals-view>
      <p className="ev-note">{t('routing.prop.intro')}</p>
      {!flags.evaluation && (
        <div className="callout warn" role="note" data-rt-evaluation-off>
          <AlertTriangle aria-hidden />
          <p>{t('routing.prop.evaluationOff')}</p>
        </div>
      )}
      <div className="ev-filters">
        <span className="grow" />
        {/* `loading`, not `disabled`: a natively disabled button drops a keyboard user's focus to the page start */}
        <Button size="sm" icon={<RefreshCw />} loading={open.loading || answered.loading || (!!selected && detail.loading)} onClick={refresh}>
          {t('routing.prop.refresh')}
        </Button>
      </div>
      <ErrorNotice error={open.error} onRetry={open.reload} />

      <section className="panel" data-rt-open>
        <div className="panel-h"><h2>{t('routing.prop.open')}</h2></div>
        <div className="panel-b stack-sm">
          {open.data.items.length === 0 ? <p className="faint" data-rt-open-none>{t('routing.prop.openNone')}</p>
            : <ProposalList items={open.data.items} selected={selected} link={link} onPick={pick} />}
        </div>
      </section>

      {selected && (shown ? (
        <ProposalDetail key={shown.id} proposal={shown} flags={flags} focusOnMount={picked} reloading={detail.loading}
          onChanged={refresh} />
      ) : detail.error ? <ErrorState error={detail.error} onRetry={detail.reload} /> : <SkeletonRows rows={4} cols={2} />)}

      <LastCheck check={open.data.last_check} />

      <section className="panel" data-rt-answered>
        <div className="panel-h"><h2>{t('routing.prop.answered')}</h2></div>
        <div className="panel-b stack">
          <div className="ev-filters">
            <label className="field">
              <span>{t('routing.prop.filter.status')}</span>
              <select className="select sm" value={status} onChange={(e) => { setStatus(e.target.value as StatusFilter); setOffset(0); }}>
                <option value="answered">{t('routing.prop.filter.answered')}</option>
                <option value="all">{t('routing.prop.filter.all')}</option>
              </select>
            </label>
            <label className="field">
              <span>{t('routing.prop.filter.kind')}</span>
              <select className="select sm" value={kind} onChange={(e) => { setKind(e.target.value as RoutedKind | ''); setOffset(0); }}>
                <option value="">{t('routing.prop.filter.allKinds')}</option>
                {ROUTED_KINDS.map((k) => <option key={k} value={k}>{labels.kind(k)}</option>)}
              </select>
            </label>
          </div>
          <ErrorNotice error={answered.error} onRetry={answered.reload} />
          {!page ? (answered.error ? null : <SkeletonRows rows={3} cols={3} />)
            : page.items.length === 0 ? <p className="faint" data-rt-answered-none>{t('routing.prop.answeredNone')}</p>
              : <ProposalList items={page.items} selected={selected} link={link} onPick={pick} />}
          {page && page.total > 0 && (
            <nav className="ev-pager" aria-label={t('routing.prop.answered')}>
              <span className="faint small">{t('routing.prop.range', {
                from: fmt.number(Math.min(offset + 1, page.total)), to: fmt.number(Math.min(offset + page.items.length, page.total)), total: fmt.number(page.total),
              })}</span>
              <span className="grow" />
              <IconButton size="sm" icon={<ChevronLeft />} label={t('routing.prop.prev')} focusableWhenDisabled disabled={offset <= 0 || answered.loading}
                onClick={() => setOffset(Math.max(0, offset - ROUTING_PROPOSALS_PAGE))} />
              <IconButton size="sm" icon={<ChevronRight />} label={t('routing.prop.next')} focusableWhenDisabled
                disabled={offset + ROUTING_PROPOSALS_PAGE >= page.total || answered.loading} onClick={() => setOffset(offset + ROUTING_PROPOSALS_PAGE)} />
            </nav>
          )}
        </div>
      </section>
    </div>
  );
}

/** A model as the proposal froze it: its label, or "configuration removed". */
function useModelName() {
  const { t } = useI18n();
  return (m: RoutingProposalModel) => m.label ?? t('routing.prop.removed');
}

function ProposalList({ items, selected, link, onPick }: { items: RoutingProposal[]; selected: string | null; link: (id: string) => string; onPick: () => void }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const name = useModelName();
  return (
    <ul className="rt-props">
      {items.map((p) => (
        <li key={p.id} className="rt-prop-row" data-rt-proposal-row={p.id} aria-current={p.id === selected ? 'true' : undefined}>
          <Link to={{ search: link(p.id) }} onClick={onPick}><strong>{t('routing.prop.title', { kind: labels.kind(p.kind), type: labels.proposalType(p.type) })}</strong></Link>
          <span className="ev-wrap">{t('routing.prop.row', { current: name(p.current), proposed: name(p.proposed) })}</span>
          <Chip tone={STATUS_TONE[p.status] ?? 'pending'}>{labels.proposalStatus(p.status)}</Chip>
          <time className="faint small" dateTime={p.created_at}>{t('routing.prop.created', { time: fmt.dateTime(p.created_at) })}</time>
        </li>
      ))}
    </ul>
  );
}

function LastCheck({ check }: { check: RoutingProposalCheck | null }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const seconds = (ms: number | null) => (ms === null ? t('eval.unknown') : t('routing.served.seconds', { n: fmt.number(ms / 1000, { maximumFractionDigits: 1 }) }));
  return (
    <section className="panel" data-rt-last-check>
      <div className="panel-h"><h2>{t('routing.prop.lastCheck')}</h2></div>
      <div className="panel-b stack-sm">
        {!check ? <p className="faint">{t('routing.prop.lastCheck.none')}</p> : (
          <>
            <p className="small">{t('routing.prop.lastCheck.at', {
              time: fmt.dateTime(check.started_at), duration: seconds(check.duration_ms), recorded: fmt.number(check.recorded), closed: fmt.number(check.closed),
            })}</p>
            <ul className="ev-plain">
              {ROUTED_KINDS.filter((k) => check.outcomes[k]).map((k) => {
                const o = check.outcomes[k]!;
                const outcome = o.return ? t('routing.prop.lastCheck.return', { outcome: labels.outcome(o.change), back: labels.outcome(o.return) }) : labels.outcome(o.change);
                return <li key={k} data-rt-check-kind={k}>{t('routing.prop.lastCheck.kind', { kind: labels.kind(k), outcome })}</li>;
              })}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}

interface Outcome { tone: 'ok' | 'warn'; text: string; entries?: string[]; reload: boolean }

function ProposalDetail({ proposal: p, flags, focusOnMount, reloading, onChanged }: {
  proposal: RoutingProposal;
  flags: ViewFlags;
  focusOnMount: boolean;
  reloading: boolean;
  onChanged: () => void;
}) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const fmtS = useScoreFormat();
  const name = useModelName();
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const [reason, setReason] = useState('');
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState<'approve' | 'decline' | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [error, setError] = useState<unknown>(null);
  // As the reviewers' start: once an answer was sent, focus goes to the result line after it renders (and after the
  // confirmation closed: it returns focus nowhere then); a dismissed confirmation returns focus to Approve.
  const result = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  useEffect(() => { if (focusOnMount) heading.current?.focus(); }, [focusOnMount]);
  useEffect(() => {
    if (asking || busy !== null || !sent.current) return;
    sent.current = false;
    result.current?.focus(FOCUS_WITH_RING);
  }, [asking, busy]);

  const kind = labels.kind(p.kind);
  const answerReason = reasonValue(reason);
  const isOpen = p.status === 'open';

  /** A 409 of an answer in words (nothing was written, except the supersede the server committed with its refusal). */
  const refusal = (e: unknown): Outcome | null => {
    if (!isApiError(e) || e.status !== 409) return null;
    const d = e.details;
    switch (e.code) {
      case 'proposal_closed':
        return { tone: 'warn', text: t('routing.prop.refused.proposal_closed', { status: labels.proposalStatus(String(d.status ?? '')) }), reload: true };
      case 'list_changed':
        return { tone: 'warn', text: t('routing.prop.refused.list_changed', { version: String(d.current_version ?? '') }), reload: true };
      case 'evidence_changed':
        return d.status === 'superseded'
          ? { tone: 'warn', text: t('routing.prop.refused.superseded', { outcome: labels.outcome(String(d.reason ?? '')) }), reload: true }
          : { tone: 'warn', text: t('routing.prop.refused.stale_page'), reload: true };
      case 'model_not_ready': {
        const entries = Array.isArray(d.entries) ? (d.entries as { config_id?: unknown; label?: unknown; issue_codes?: unknown }[]) : [];
        return {
          tone: 'warn', text: t('routing.prop.refused.model_not_ready'), reload: true,
          entries: entries.map((x) => t('routing.refused.entry', {
            label: typeof x.label === 'string' && x.label ? x.label : String(x.config_id ?? '').slice(0, 8),
            codes: labels.codes(Array.isArray(x.issue_codes) ? x.issue_codes.filter((c): c is string => typeof c === 'string') : []),
          })),
        };
      }
      case 'feature_disabled':
        return { tone: 'warn', text: t('routing.prop.refused.feature_disabled'), reload: true };
      default:
        return null;
    }
  };

  const answer = async (which: 'approve' | 'decline') => {
    if (busy !== null || answerReason === null) return;
    sent.current = true;
    setBusy(which);
    setError(null);
    setOutcome(null);
    try {
      if (which === 'approve') {
        // the hash and list version this page showed: a page older than the evidence or the list is refused
        const out = await approveRoutingProposal(p.id, { expected_evidence_hash: p.evidence_hash, expected_list_version: p.list_version, reason: answerReason });
        setOutcome({ tone: 'ok', reload: false, text: t('routing.prop.approve.done', {
          version: out.proposal.approved_list_version ?? out.kind.version, kind, label: name(out.proposal.proposed) }) });
      } else {
        const out = await declineRoutingProposal(p.id, answerReason);
        setOutcome({ tone: 'ok', reload: false, text: t('routing.prop.decline.done', {
          label: name(out.proposal.proposed), kind, time: out.proposal.quiet_until ? fmt.dateTime(out.proposal.quiet_until) : t('eval.unknown') }) });
      }
      setReason('');
      onChanged();
    } catch (e) {
      const refused = refusal(e);
      if (refused) setOutcome(refused);
      else setError(e);
    } finally {
      setBusy(null);
      setAsking(false);
    }
  };

  const by = p.answered_by?.name ?? t('routing.prop.someone');
  return (
    <section className="panel rt-proposal" data-rt-proposal={p.id} data-rt-proposal-status={p.status} aria-labelledby={headingId}>
      <div className="panel-h">
        <h2 id={headingId} ref={heading} tabIndex={-1}>{t('routing.prop.title', { kind, type: labels.proposalType(p.type) })}</h2>
        <span className="grow" />
        <Chip tone={STATUS_TONE[p.status] ?? 'pending'}>{labels.proposalStatus(p.status)}</Chip>
      </div>
      <div className="panel-b stack">
        <div className="rt-prop-models" data-rt-prop-models>
          <ModelBox title={t('routing.prop.current')} model={p.current} role="current" />
          <span aria-hidden className="faint">→</span>
          <ModelBox title={t('routing.prop.proposed')} model={p.proposed} role="proposed" />
        </div>
        <p className="ev-meta" data-rt-prop-meta>{t('routing.prop.meta', {
          version: p.list_version, source: t(p.source === 'live' ? 'routing.prop.source.live' : 'routing.prop.source.fixed'),
          policy: fmtS.policy(p.policy), time: fmt.dateTime(p.created_at),
        })}</p>
        <div className="rt-prop-closure" data-rt-prop-closure>
          {p.status === 'approved' && <p>{t('routing.prop.answer.approved', { name: by, time: p.answered_at ? fmt.dateTime(p.answered_at) : '', version: p.approved_list_version ?? '' })}</p>}
          {p.status === 'declined' && <p>{t('routing.prop.answer.declined', { name: by, time: p.answered_at ? fmt.dateTime(p.answered_at) : '' })}</p>}
          {p.answer_reason && <p className="rt-reason ev-wrap">{t('routing.reasonShown', { reason: p.answer_reason })}</p>}
          {p.status === 'superseded' && <p>{t('routing.prop.closed.superseded', { time: p.closed_at ? fmt.dateTime(p.closed_at) : '', outcome: labels.outcome(p.closed_reason) })}</p>}
          {p.status === 'withdrawn' && <p>{t('routing.prop.closed.withdrawn', { time: p.closed_at ? fmt.dateTime(p.closed_at) : '' })}</p>}
          {p.quiet_until && <p className="faint small">{t('routing.prop.answer.quiet', { time: fmt.dateTime(p.quiet_until) })}</p>}
          {p.recheck && <p className="faint small">{t('routing.prop.recheck', { time: fmt.dateTime(p.recheck.computed_at) })}</p>}
        </div>
        {p.evidence && <Evidence evidence={p.evidence} />}
        {p.now && <NowBox now={p.now} isOpen={isOpen} />}
        {isOpen && (
          <form className="stack-sm" data-rt-prop-answer onSubmit={(e) => e.preventDefault()}>
            <ReasonField value={reason} onChange={setReason} disabled={busy !== null} showInvalid />
            <div className="ev-actions">
              <button type="button" className="btn primary sm" disabled={!flags.evaluation || answerReason === null || busy !== null}
                onClick={() => { sent.current = false; setAsking(true); }}><Check /> {t('routing.prop.approve')}</button>
              <button type="button" className="btn sm" disabled={answerReason === null || busy !== null}
                onClick={() => void answer('decline')}><X /> {t(busy === 'decline' ? 'common.working' : 'routing.prop.decline')}</button>
            </div>
          </form>
        )}
        {(outcome !== null || error !== null) && (
          <div ref={result} tabIndex={-1} className="stack-sm ev-outcome" data-rt-prop-result>
            {outcome && (
              <div className={`callout ${outcome.tone}`} role={outcome.tone === 'warn' ? 'alert' : 'status'}>
                {outcome.tone === 'warn' ? <AlertTriangle aria-hidden /> : <Check aria-hidden />}
                <div className="grow stack-sm">
                  <p>{outcome.text}</p>
                  {outcome.entries && outcome.entries.length > 0 && <ul className="rt-refused" data-rt-refused>{outcome.entries.map((x) => <li key={x}>{x}</li>)}</ul>}
                </div>
                {outcome.reload && <Button size="sm" icon={<RefreshCw />} loading={reloading} onClick={onChanged}>{t('eval.reload')}</Button>}
              </div>
            )}
            <ErrorNotice error={error} />
          </div>
        )}
      </div>
      {asking && (
        <ConfirmDialog
          title={t('routing.prop.approve.title')}
          body={t('routing.prop.approve.body', { proposed: name(p.proposed), current: name(p.current), kind })}
          confirmLabel={t('routing.prop.approve')}
          busy={busy !== null}
          finalFocus={() => !sent.current}
          onConfirm={() => void answer('approve')}
          onClose={() => { if (busy === null) setAsking(false); }}
        />
      )}
    </section>
  );
}

function ModelBox({ title, model, role }: { title: string; model: RoutingProposalModel; role: 'current' | 'proposed' }) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  return (
    <div className="rt-prop-model" data-rt-prop-model={role}>
      <span className="faint small">{title}</span>
      <strong className="ev-wrap">{model.label ?? t('routing.prop.removed')}</strong>
      {(model.provider || model.model_id) && (
        <span className="faint small ev-wrap">{[model.provider ? labels.provider(model.provider) : null, model.model_id].filter(Boolean).join(' · ')}
          {model.config_version != null ? ` · v${model.config_version}` : ''}</span>
      )}
    </div>
  );
}

/** Names of the evidence's identities: the two models the proposal names by their frozen labels, any other by the start of
 * its configuration id; a live identity adds its version. */
function useEvidenceNames(evidence: RoutingEvidence) {
  const known = new Map<string, string>();
  for (const m of [evidence.first, evidence.proposed]) if (m.config_id && m.label) known.set(m.config_id, m.label);
  return (key: string | null | undefined) => {
    if (!key) return '—';
    const at = key.lastIndexOf('@');
    const id = at > 0 ? key.slice(0, at) : key;
    const label = known.get(id) ?? (UUID_RE.test(id) ? id.slice(0, 8) : id);
    return at > 0 ? `${label} · v${key.slice(at + 1)}` : label;
  };
}

function Evidence({ evidence }: { evidence: RoutingEvidence }) {
  const { t, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const policy = evidence.decided_by.policy;
  const other: RoutingPolicy = policy === 'standard' ? 'turbo' : 'standard';
  const state = (source: RoutingRankingSource, pol: RoutingPolicy) => fmtS.state(evidence.rankings[`${source}/${pol}`]?.state ?? 'not_ranked');
  return (
    <div className="stack-sm" data-rt-evidence>
      <p className="strong">{t('routing.prop.evidence')}</p>
      <p className="faint small">{t('routing.prop.evidence.computed', { time: fmt.dateTime(evidence.computed_at), rule: evidence.rule })}
        {evidence.after ? ` ${t('routing.prop.evidence.after', { time: fmt.dateTime(evidence.after) })}` : ''}</p>
      <div className="ev-rankings" role="group" aria-label={t('routing.prop.evidence')} data-rt-evidence-pair={policy}>
        {(['fixed', 'live'] as const).map((source) => (
          <EvidenceCard key={source} source={source} policy={policy} evidence={evidence} decided={evidence.decided_by.source === source} />
        ))}
      </div>
      <p className="small" data-rt-evidence-other={other}>{t('routing.prop.evidence.other', {
        policy: fmtS.policy(other), fixed: state('fixed', other), live: state('live', other),
      })}</p>
    </div>
  );
}

function EvidenceCard({ source, policy, evidence, decided }: { source: RoutingRankingSource; policy: RoutingPolicy; evidence: RoutingEvidence; decided: boolean }) {
  const { t, tn, fmt } = useI18n();
  const fmtS = useScoreFormat();
  const name = useEvidenceNames(evidence);
  const id = useId();
  const ranking: RoutingEvidenceRanking | undefined = evidence.rankings[`${source}/${policy}`];
  const fixed = source === 'fixed';
  const role = (configId: string | null) => (configId && configId === evidence.proposed.config_id ? 'routing.prop.role.proposed'
    : configId && configId === evidence.first.config_id ? 'routing.prop.role.first' : null);
  return (
    <section className="panel ev-rank" data-rt-evidence-ranking={`${source}/${policy}`} data-eval-state={ranking?.state ?? 'not_ranked'} aria-labelledby={id}>
      <div className="panel-h">
        <h3 id={id}>{t('routing.prop.evidence.title', { title: t(fixed ? 'eval.sb.fixed.title' : 'eval.sb.live.title'), policy: fmtS.policy(policy) })}</h3>
        <span className="grow" />
        {decided && <Chip tone="ok">{t('routing.prop.evidence.decided')}</Chip>}
        <StateChip state={ranking?.state ?? 'not_ranked'} />
      </div>
      <div className="panel-b stack-sm">
        {!ranking ? <p className="faint small">{t('routing.prop.evidence.missing')}</p> : (
          <>
            {ranking.minimum != null && <p className="ev-note">{t(fixed ? 'routing.prop.evidence.minFixed' : 'routing.prop.evidence.minLive', { min: fmt.number(ranking.minimum) })}</p>}
            {ranking.leader ? <p className="ev-leader"><strong>{t('eval.sb.leader', { name: name(ranking.leader) })}</strong></p>
              : ranking.candidate ? <p className="ev-leader">{t('eval.sb.candidate', { name: name(ranking.candidate) })}</p> : null}
            {ranking.identities.length > 0 && (
              <ul className="ev-idents" aria-label={t('eval.sb.models')}>
                {ranking.identities.map((i) => {
                  const r = role(i.config_id);
                  return (
                    <li key={i.identity} data-rt-identity={i.identity}>
                      <span className="ev-ident-name"><strong>{name(i.identity)}</strong>
                        {r && <Chip tone={r === 'routing.prop.role.proposed' ? 'ok' : 'pending'}>{t(r)}</Chip>}
                        {i.earlier_version && <Chip tone="stale" title={t('eval.sb.earlier.hint')}>{t('eval.sb.earlier')}</Chip>}
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
            {ranking.pairs.length > 0 && (
              <ul className="ev-pairs" aria-label={t('eval.sb.comparisons')}>
                {ranking.pairs.map((pair) => (
                  <li key={`${pair.a}|${pair.b}`} data-rt-pair={`${pair.a}|${pair.b}`} data-eval-state={pair.state}>
                    <span className="ev-ident-name">{t('eval.sb.vs', { a: name(pair.a), b: name(pair.b) })} <StateChip state={pair.state} /></span>
                    <span className="small">{pair.count != null ? `${tn(fixed ? 'eval.sb.cases' : 'eval.sb.pairs', pair.count)} · ` : ''}{t('eval.sb.meanD', { d: fmtS.signed(pair.mean) })} · {fmtS.dRange(pair.interval)}</span>
                    <IntervalBar interval={pair.interval} min={-1} max={1} label={fmtS.dRange(pair.interval)} />
                  </li>
                ))}
              </ul>
            )}
            {fixed && ranking.runs && ranking.runs.length > 0 && (
              <details className="ev-fold" data-rt-runs={ranking.runs.length}>
                <summary>{tn('routing.prop.evidence.runs', ranking.runs.length)}</summary>
                <ul className="ev-plain">
                  {ranking.runs.map((run) => (
                    <li key={run.run_id}>{t('routing.prop.evidence.run', { id: run.run_id.slice(0, 8), name: name(run.identity), time: run.finished_at ? fmt.dateTime(run.finished_at) : t('eval.unknown') })}</li>
                  ))}
                </ul>
              </details>
            )}
            {!fixed && ranking.period?.from && ranking.period.to && (
              <p className="faint small" data-rt-period>{t('routing.prop.evidence.period', { from: fmt.dateTime(ranking.period.from), to: fmt.dateTime(ranking.period.to) })}</p>
            )}
          </>
        )}
      </div>
    </section>
  );
}

function NowBox({ now, isOpen }: { now: RoutingProposalNow; isOpen: boolean }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  const outcome = now.outcome;
  return (
    <div className="rt-prop-now" data-rt-now>
      <p className="strong">{t('routing.prop.now')}</p>
      <ul className="ev-plain">
        <li data-rt-now-list={now.list_version}>{now.first
          ? t('routing.prop.now.list', { version: now.list_version, label: now.first.label ?? t('routing.prop.removed') })
          : t('routing.prop.now.listNone', { version: now.list_version })}</li>
        <li data-rt-now-ready={String(now.readiness.usable)}>{now.readiness.usable ? t('routing.prop.now.ready')
          : t('routing.prop.now.notReady', { codes: labels.codes(now.readiness.issue_codes) })}</li>
        {isOpen && outcome && (
          <li data-rt-now-outcome={outcome}>{outcome === 'proposal'
            ? t('routing.prop.now.holds', { time: now.checked_at ? fmt.dateTime(now.checked_at) : t('eval.unknown') })
            : outcome === 'list_changed' ? t('routing.prop.now.list_changed') : t('routing.prop.now.outcome', { outcome: labels.outcome(outcome) })}</li>
        )}
      </ul>
    </div>
  );
}
