// Recognition review panel: the server's verdict on the saved version (exact replica or draft, with why — open
// critical fields, pages with their open issues, open conflicts; contract C6), the page ledger with each page's
// conditions (a person acknowledges them one by one, C1; a degraded page is retried on its run page, C5), and every
// recognised field with its raw text, normalized semantics, each reader's reading, status, reasons and targets.
// Decisions are per field — confirm, reject, correct (the annotation editor, or the text of a text field, C4), rebind
// (pick targets on the canvas) or, for a record that states a scale, restate it (n:m, C3) — and there is no
// confirm-all. Each decision names the field as the person saw it (C2) and stays pending until the save, where the
// server evaluates it: while edits are pending the panel says so instead of predicting the result.

import { AlertTriangle, CheckCircle2, Clock, Crosshair, Link2, PenLine, ThumbsDown, Undo2, UserCheck } from 'lucide-react';
import { useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  FIELD_KINDS,
  FIELD_STATUSES,
  pageConditions,
  recognitionCheck,
  TARGETED_TYPES,
  type DraftCommand,
  type FieldRecord,
  type FieldStatus,
  type PageLedgerEntry,
} from '../../api/drafting';
import { paths } from '../../app/nav';
import { CheckStatusChip } from '../../components/engineering/EngineeringChips';
import { Chip } from '../../components/ui/Badges';
import { hasKey } from '../../i18n/core';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { BindingChip, conditionText, FieldStatusChip, RecognitionStatusChip } from './chips';
import { Section, type PanelCtx } from './Panels';
import {
  annotationText,
  conditionKey,
  evidencePage,
  fieldActions,
  filterRecords,
  governedViews,
  isAccepted,
  isOpen,
  pendingDecisions,
  READER_FAILED,
  recordsOf,
  restatesByText,
  scaleStatementIssue,
  scaleTextIssue,
  signedBy,
  staleReason,
  statesScale,
  type FieldFilter,
  type PendingAction,
  type StatusFilter,
} from './recognition';

export interface RebindState {
  id: string;
  picked: string[];
}

export interface RecognitionPanelProps {
  ctx: PanelCtx;
  /** The unsaved commands: the decisions among them show as pending until the save evaluates them. */
  pending: DraftCommand[];
  /** Withdraw the pending decisions on these subjects (record keys, condition keys). */
  onWithdraw: (subjects: string[]) => void;
  /** Select the record's entity, centre the view on it and draw its evidence box. */
  onFocusRecord: (r: FieldRecord) => void;
  onFocusSheet: (sheetId: string) => void;
  /** Open the annotation editor of an entity (properties panel). */
  onOpenEditor: (entityId: string) => void;
  rebind: RebindState | null;
  /** Start picking targets for an entity, or stop (null). */
  onRebind: (entityId: string | null) => void;
}

/** A translated label for a server code when one exists, else the code itself. */
const label = (t: TFunction, key: string, code: string): string => (hasKey(key) ? t(key) : code);

/** One open issue of a page as the server states it (drafting.page_issues) in words. */
function issueText(t: TFunction, issue: string): string {
  const [what, ...rest] = issue.split(':');
  const scale = (code: string) => label(t, `dr.rec.scale.${code}`, code);
  if (what === 'paper_scale') return t('dr.rec.issue.paper_scale', { s: scale(rest[0]) });
  if (what === 'view_scale') return t('dr.rec.issue.view_scale', { view: rest[0], s: scale(rest[1]) });
  if (what === 'condition') return conditionText(t, rest.join(':'));
  return t('dr.rec.issue.status', { s: label(t, `dr.rec.status.${issue}`, issue) });
}

export function RecognitionPanel({ ctx, pending, onWithdraw, onFocusRecord, onFocusSheet, onOpenEditor, rebind, onRebind }: RecognitionPanelProps) {
  const { t, fmt } = useI18n();
  const c = ctx.content;
  const records = useMemo(() => recordsOf(c), [c]);
  const check = recognitionCheck(ctx.version);
  const decisions = useMemo(() => pendingDecisions(pending), [pending]);
  const blocking = useMemo(() => new Set((check?.open_items ?? []).map((i) => i.entity_id)), [check]);
  const byStatus = useMemo(() => {
    const out: Partial<Record<FieldStatus, number>> = {};
    for (const r of records) out[r.status] = (out[r.status] ?? 0) + 1;
    return out;
  }, [records]);
  const [filter, setFilter] = useState<FieldFilter>({ status: 'open', kind: 'all', criticalOnly: false });
  const [openId, setOpenId] = useState<string | null>(null);
  const shown = filterRecords(records, filter, blocking);
  const kinds = FIELD_KINDS.filter((k) => records.some((r) => r.kind === k));
  const ledger = [...(c.recognition_pages ?? [])].sort((a, b) => a.source_id.localeCompare(b.source_id) || a.page_index - b.page_index);
  const openPages = check?.pages.open ?? [];
  const pageIssues = (p: PageLedgerEntry) => openPages.find((o) => o.source_id === p.source_id && o.page_index === p.page_index)?.issues ?? [];

  // a single canvas selection that has a record opens that record
  const sel = ctx.selection.length === 1 ? ctx.selection[0] : null;
  useEffect(() => {
    if (sel && c.recognition?.[sel] && !rebind) setOpenId(sel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sel]);

  return (
    <div className="dr-panel-body">
      <Section title={t('dr.rec.summary')} extra={check ? <CheckStatusChip status={check.status as never} /> : null}>
        <div className="dr-row wrap">
          {pending.length > 0 ? (
            <Chip tone="pending" icon={<Clock aria-hidden />}>
              {t('dr.rec.onSave')}
            </Chip>
          ) : check?.status === 'passed' ? (
            <Chip tone="ok" icon={<CheckCircle2 aria-hidden />}>
              {t('dr.rec.exact')}
            </Chip>
          ) : (
            <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>
              {t('dr.rec.draft')}
            </Chip>
          )}
          <span className="small">{t('dr.rec.counts', { n: records.length, open: records.filter(isOpen).length, critical: check?.open_critical ?? '—' })}</span>
        </div>
        {pending.length > 0 && <p className="small">{t('dr.rec.onSave.hint', { n: pending.length })}</p>}
        {check && (
          <p className="small faint">
            {t('dr.rec.pageCounts', { selected: check.pages.selected, notSelected: check.pages.not_selected })}
            {' · '}
            {t('dr.rec.viewScales', check.view_scales)}
          </p>
        )}
        {check?.status !== 'passed' && (
          <ul className="dr-list small">
            {!check && <li>{t('dr.rec.why.unchecked')}</li>}
            {!!check?.open_critical && (
              <li>
                <button type="button" className="linkish" onClick={() => setFilter({ status: 'blocking', kind: 'all', criticalOnly: false })}>
                  {t('dr.rec.why.critical_open', { n: check.open_critical })}
                </button>
              </li>
            )}
            {openPages.map((p) => (
              <li key={`${p.source_id}:${p.page_index}`}>{t('dr.rec.why.page', { page: p.page_id, issues: p.issues.map((x) => issueText(t, x)).join('; ') })}</li>
            ))}
            {!!check?.open_conflicts && <li>{t('dr.rec.why.conflicts', { n: check.open_conflicts })}</li>}
            {check && !check.open_critical && !openPages.length && !check.open_conflicts && <li>{t('dr.rec.why.check')}</li>}
          </ul>
        )}
        <div className="dr-row wrap" role="group" aria-label={t('dr.rec.filter.status')}>
          {FIELD_STATUSES.filter((s) => byStatus[s]).map((s) => (
            <button key={s} type="button" className="linkish small" aria-pressed={filter.status === s} onClick={() => setFilter((f) => ({ ...f, status: f.status === s ? 'all' : s }))}>
              <FieldStatusChip status={s} /> {byStatus[s]}
            </button>
          ))}
        </div>
      </Section>

      <Section title={t('dr.rec.ledger', { n: ledger.length })}>
        {ledger.length === 0 ? (
          <p className="faint small">{t('dr.rec.ledger.none')}</p>
        ) : (
          <div className="dr-table-wrap">
            <table className="dr-table">
              <thead>
                <tr>
                  <th>{t('dr.rec.ledger.page')}</th>
                  <th>{t('dr.rec.ledger.status')}</th>
                  <th>{t('dr.rec.ledger.sheet')}</th>
                  <th>{t('dr.rec.ledger.scale')}</th>
                  <th>{t('dr.rec.ledger.issues')}</th>
                </tr>
              </thead>
              <tbody>
                {ledger.map((p) => (
                  <tr key={`${p.source_id}:${p.page_index}`} className={p.status === 'failed' || p.status === 'canceled' ? 'is-warn' : ''}>
                    <td className="mono">
                      {p.sheet_id ? (
                        <button type="button" className="linkish mono" title={t('dr.rec.ledger.show')} onClick={() => onFocusSheet(p.sheet_id!)}>
                          {p.page_id}
                        </button>
                      ) : (
                        p.page_id
                      )}
                      {p.error && <div className="small dr-rec-err">{p.error}</div>}
                    </td>
                    <td>
                      <RecognitionStatusChip status={p.status} />
                    </td>
                    <td className="mono">{p.sheet_id ?? '—'}</td>
                    <td>{p.paper_scale_status ? <Chip tone={pageIssues(p).some((x) => x.startsWith('paper_scale:')) ? 'warn' : 'ok'}>{label(t, `dr.rec.scale.${p.paper_scale_status}`, p.paper_scale_status)}</Chip> : '—'}</td>
                    <td className="small">
                      {pageIssues(p)
                        .filter((x) => !x.startsWith('paper_scale:') && !x.startsWith('condition:'))
                        .map((x, i) => (
                          <div key={i} className="dr-rec-err">
                            {issueText(t, x)}
                          </div>
                        ))}
                      {pageConditions(p.conditions).map((cond) => {
                        const key = conditionKey(p, cond);
                        const ack = cond.acknowledged;
                        return (
                          <div key={key} className={ack ? 'faint' : 'dr-rec-err'}>
                            {conditionText(t, cond.code)}
                            {ack ? (
                              ` · ${t('dr.rec.cond.acknowledged', { at: ack.at ? fmt.dateTime(ack.at) : '—' })}`
                            ) : decisions.has(key) ? (
                              <>
                                {` · ${t('dr.rec.pending.acknowledge')} `}
                                <button type="button" className="linkish small" onClick={() => onWithdraw([key])}>
                                  {t('dr.rec.pending.withdraw')}
                                </button>
                              </>
                            ) : (
                              <>
                                {ctx.canEdit && (
                                  <>
                                    {' · '}
                                    <button type="button" className="linkish small" onClick={() => ctx.push([{ op: 'acknowledge_condition', source_id: p.source_id, page_index: p.page_index, code: cond.code, bbox: cond.bbox }])}>
                                      {t('dr.rec.cond.acknowledge')}
                                    </button>
                                  </>
                                )}
                                {cond.code.startsWith(READER_FAILED) && p.run_id && (
                                  <>
                                    {' · '}
                                    <Link className="small" to={paths.drawingRecognition(p.run_id)}>
                                      {t('dr.rec.cond.retry')}
                                    </Link>
                                  </>
                                )}
                              </>
                            )}
                          </div>
                        );
                      })}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="faint small">{t('dr.rec.cond.hint')}</p>
          </div>
        )}
      </Section>

      <Section title={t('dr.rec.fields', { n: shown.length, total: records.length })}>
        <div className="dr-row wrap dr-rec-filters">
          <label className="field dr-field">
            <span>{t('dr.rec.filter.status')}</span>
            <select className="input sm" value={filter.status} onChange={(e) => setFilter((f) => ({ ...f, status: e.target.value as StatusFilter }))}>
              <option value="all">{t('dr.rec.filter.all')}</option>
              <option value="open">{t('dr.rec.filter.open')}</option>
              {blocking.size > 0 && <option value="blocking">{t('dr.rec.filter.blocking')}</option>}
              {FIELD_STATUSES.map((s) => (
                <option key={s} value={s}>
                  {t(`dr.rec.field.${s}`)}
                </option>
              ))}
            </select>
          </label>
          <label className="field dr-field">
            <span>{t('dr.rec.filter.kind')}</span>
            <select className="input sm" value={filter.kind} onChange={(e) => setFilter((f) => ({ ...f, kind: e.target.value as FieldFilter['kind'] }))}>
              <option value="all">{t('dr.rec.filter.all')}</option>
              {kinds.map((k) => (
                <option key={k} value={k}>
                  {t(`dr.rec.fk.${k}`)}
                </option>
              ))}
            </select>
          </label>
          <label className="check">
            <input type="checkbox" checked={filter.criticalOnly} onChange={(e) => setFilter((f) => ({ ...f, criticalOnly: e.target.checked }))} /> {t('dr.rec.filter.critical')}
          </label>
        </div>
        {shown.length === 0 ? (
          <p className="faint small">{t(records.length ? 'dr.rec.fields.noneMatch' : 'dr.rec.fields.none')}</p>
        ) : (
          <ul className="dr-rec-fields">
            {shown.map((r) => {
              const open = openId === r.entity_id;
              const decided = decisions.get(r.entity_id);
              return (
                <li key={r.entity_id} className={`dr-rec-row${open ? ' is-open' : ''}${r.critical ? ' is-critical' : ''}`}>
                  <button
                    type="button"
                    className="dr-rec-rowbtn"
                    aria-expanded={open}
                    onClick={() => {
                      setOpenId(open ? null : r.entity_id);
                      if (!open) onFocusRecord(r);
                    }}
                  >
                    <span className="mono faint">{r.field_id}</span>
                    <span className="small">{t(`dr.rec.fk.${r.kind}`)}</span>
                    <span className="mono dr-rec-raw">{r.raw ? `“${r.raw}”` : '—'}</span>
                    <FieldStatusChip status={r.status} />
                    {r.critical && <Chip tone={isAccepted(r.status) ? 'pending' : 'warn'}>{t('dr.rec.critical')}</Chip>}
                    {decided && <Chip tone="accent">{t(`dr.rec.pending.${decided}`)}</Chip>}
                  </button>
                  {open && <FieldDetail r={r} ctx={ctx} decided={decided ?? null} onWithdraw={onWithdraw} onFocusRecord={onFocusRecord} onOpenEditor={onOpenEditor} rebind={rebind} onRebind={onRebind} />}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </div>
  );
}

type DetailProps = Pick<RecognitionPanelProps, 'ctx' | 'onWithdraw' | 'onFocusRecord' | 'onOpenEditor' | 'rebind' | 'onRebind'> & { r: FieldRecord; decided: PendingAction | null };

function FieldDetail({ r, ctx, decided, onWithdraw, onFocusRecord, onOpenEditor, rebind, onRebind }: DetailProps) {
  const { t, fmt } = useI18n();
  const [reason, setReason] = useState('');
  const hintId = useId();
  const c = ctx.content;
  const entity = c.entities.find((e) => e.id === r.entity_id);
  const ids = new Set(c.entities.map((e) => e.id));
  const page = evidencePage(c, r);
  const can = fieldActions(c, r);
  const stale = r.status === 'stale' || r.binding === 'stale';
  const scaleText = (code: string) => label(t, `dr.rec.scale.${code}`, code);
  const rebinding = rebind?.id === r.entity_id;
  const decide = (action: 'confirm' | 'reject') => {
    ctx.push([{ op: 'review_fields', decisions: [{ id: r.entity_id, action, ...(reason.trim() ? { reason: reason.trim() } : {}), ...signedBy(c, r.entity_id) }] }]);
    setReason('');
  };
  const why = can.confirm !== 'ok' ? t(can.confirm === 'unbound' ? 'dr.rec.confirmBlocked' : 'dr.rec.confirmMissing') : null;
  const sr = staleReason(r);
  return (
    <div className="dr-rec-detail">
      <div className="dr-kv">
        <span>{t('dr.rec.raw')}</span>
        <b className="mono">{r.raw || '—'}</b>
        <span>{t('dr.rec.normalized')}</span>
        <b className="mono">{annotationText(r.kind, r.normalized, scaleText)}</b>
        {entity && (
          <>
            <span>{t('dr.rec.current')}</span>
            <b className="mono">{annotationText(r.kind, entity as unknown as Record<string, unknown>, scaleText)}</b>
          </>
        )}
        <span>{t('dr.rec.binding')}</span>
        <b>
          <BindingChip binding={r.binding} />
        </b>
        <span>{t('dr.rec.source')}</span>
        <b className="small">
          {r.evidence.page_id}
          {r.evidence.view_id ? ` · ${r.evidence.view_id}` : ''}
          {!page && <span className="dr-rec-err"> · {t('dr.rec.noPage')}</span>}
        </b>
      </div>

      {(r.evidence.readers ?? []).length > 0 && (
        <div className="dr-table-wrap">
          <table className="dr-table">
            <thead>
              <tr>
                <th>{t('dr.rec.reader')}</th>
                <th>{t('dr.rec.reading')}</th>
                <th>{t('dr.rec.score')}</th>
              </tr>
            </thead>
            <tbody>
              {r.evidence.readers!.map((rd, i) => (
                <tr key={i}>
                  <td>
                    {label(t, `dr.rec.reader.${rd.reader}`, rd.reader)}
                    {rd.version && <div className="faint small mono">{rd.version}</div>}
                  </td>
                  <td className="mono">{rd.text || '—'}</td>
                  <td className="mono">{rd.score != null ? fmt.number(rd.score) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="faint small">{t('dr.rec.scoreHint')}</p>
        </div>
      )}

      {r.candidates.length > 0 && (
        <div className="small">
          <b>{t('dr.rec.candidates')}</b>
          <ul className="dr-list">
            {r.candidates.map((cand, i) => (
              <li key={i} className="mono">
                {annotationText(r.kind, cand, scaleText)}
              </li>
            ))}
          </ul>
        </div>
      )}

      {((entity && TARGETED_TYPES.includes(entity.type)) || r.targets.length > 0) && (
        <div className="small">
          <b>{t('dr.rec.targets', { n: r.targets.length })}</b>{' '}
          {r.targets.length === 0 ? (
            <span className="faint">{t('dr.rec.targets.none')}</span>
          ) : (
            <>
              {r.targets.map((tg) => (
                <span key={`${tg.entity_id}:${tg.sub ?? ''}`} className={`mono${ids.has(tg.entity_id) ? '' : ' dr-rec-err'}`}>
                  {tg.entity_id}
                  {tg.sub ? `·${t(`dr.rec.sub.${tg.sub}`)}` : ''}
                  {ids.has(tg.entity_id) ? '' : ` (${t('dr.rec.targets.missing')})`}{' '}
                </span>
              ))}
              <button type="button" className="linkish small" onClick={() => ctx.setSelection(r.targets.map((tg) => tg.entity_id).filter((id) => ids.has(id)))}>
                {t('dr.rec.targets.select')}
              </button>
            </>
          )}
        </div>
      )}

      {r.reasons.length > 0 && (
        <div className="small">
          <b>{t('dr.rec.reasons')}</b>
          <ul className="dr-list">
            {r.reasons.map((code, i) => (
              <li key={i}>{label(t, `dr.rec.reason.${code}`, code)}</li>
            ))}
          </ul>
        </div>
      )}

      {stale && (
        <div className="callout small dr-rec-stale" role="note">
          <b>{t('dr.rec.stale.title')}</b> {t(`dr.rec.stale.${sr.code}`, { at: sr.at ? fmt.dateTime(sr.at) : '—' })}
        </div>
      )}

      {r.review.length > 0 && (
        <details className="small">
          <summary>{t('dr.rec.history', { n: r.review.length })}</summary>
          <ul className="dr-list">
            {r.review.map((ev, i) => (
              <li key={i}>
                <b>{t(`dr.rec.action.${ev.action}`)}</b> {ev.by ?? ''} {ev.at ? fmt.dateTime(ev.at) : ''}{' '}
                {/* an invalidation is the server's: said by its recorded state, never its English text */}
                {ev.action === 'invalidate' ? `— ${t(`dr.rec.invalidated.${staleReason({ review: [ev] }).code}`)}` : ev.reason ? `— ${ev.reason}` : ''}
                {(ev.old || ev.new) && (
                  <div className="faint mono">
                    {ev.old ? JSON.stringify(ev.old) : '—'} → {ev.new ? JSON.stringify(ev.new) : '—'}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}

      <div className="dr-row wrap">
        <button type="button" className="btn sm ghost" onClick={() => onFocusRecord(r)}>
          <Crosshair aria-hidden /> {t('dr.rec.locate')}
        </button>
      </div>

      {ctx.canEdit && r.status !== 'rejected' && (
        <div className="dr-rec-actions">
          {decided ? (
            <div className="callout small" role="status">
              <span>{t('dr.rec.pending.note', { action: t(`dr.rec.pending.${decided}`) })}</span>{' '}
              <button type="button" className="btn sm" onClick={() => onWithdraw([r.entity_id])}>
                <Undo2 aria-hidden /> {t('dr.rec.pending.withdraw')}
              </button>
            </div>
          ) : rebinding ? (
            <div className="callout small dr-rec-rebind" role="status">
              <span>{t('dr.rec.rebind.picking', { n: rebind.picked.length, ids: rebind.picked.join(', ') || '—' })}</span>
              <div className="dr-row wrap">
                <button
                  type="button"
                  className="btn sm primary"
                  disabled={!rebind.picked.length}
                  onClick={() => {
                    ctx.push([{ op: 'set_targets', id: r.entity_id, refs: rebind.picked, ...signedBy(c, r.entity_id) }]);
                    onRebind(null);
                  }}
                >
                  {t('dr.rec.rebind.apply', { n: rebind.picked.length })}
                </button>
                <button type="button" className="btn sm" onClick={() => onRebind(null)}>
                  {t('common.cancel')}
                </button>
              </div>
            </div>
          ) : (
            <>
              <label className="field dr-field">
                <span>{t('dr.rec.reason')}</span>
                <input className="input sm" value={reason} maxLength={500} placeholder={t('dr.rec.reasonPh')} onChange={(e) => setReason(e.target.value)} />
              </label>
              <div className="dr-row wrap">
                {can.offerConfirm && (
                  <button type="button" className="btn sm primary" disabled={can.confirm !== 'ok'} aria-describedby={why ? hintId : undefined} onClick={() => decide('confirm')}>
                    <UserCheck aria-hidden /> {t('dr.rec.confirm')}
                  </button>
                )}
                {can.correct && (
                  <button type="button" className="btn sm" onClick={() => onOpenEditor(r.entity_id)}>
                    <PenLine aria-hidden /> {t('dr.rec.correct')}
                  </button>
                )}
                {can.rebind && (
                  <button type="button" className="btn sm" onClick={() => onRebind(r.entity_id)}>
                    <Link2 aria-hidden /> {t('dr.rec.rebind')}
                  </button>
                )}
                {can.reject && (
                  <button type="button" className="btn sm danger" onClick={() => decide('reject')}>
                    <ThumbsDown aria-hidden /> {t('dr.rec.reject')}
                  </button>
                )}
              </div>
              {can.restate && <RestateScale r={r} ctx={ctx} />}
              {can.offerConfirm && why && (
                <p id={hintId} className="faint small">
                  {why}
                </p>
              )}
              {statesScale(r) && <p className="faint small">{t(can.restate ? 'dr.rec.scaleNoReject' : 'dr.rec.scaleNotPlaced')}</p>}
              <p className="faint small">{t('dr.rec.actionsHint')}</p>
            </>
          )}
        </div>
      )}
    </div>
  );
}

/** A person restates the scale a record states (n:m): `edit_annotation {value}` on the record, or, when its text does
 * not state one ratio (a misread), its corrected text (`edit_text`); the views it governs follow when the server
 * applies it (C3). What the server would refuse is said here, before it is sent. */
function RestateScale({ r, ctx }: { r: FieldRecord; ctx: PanelCtx }) {
  const { t } = useI18n();
  const id = useId();
  const [value, setValue] = useState('');
  const byText = restatesByText(ctx.content, r);
  const v = byText ? value.trim() : value.replace(/\s+/g, '');
  const issue = !v ? null : byText ? scaleTextIssue(ctx.content, r, v) : scaleStatementIssue(ctx.content, r, v);
  const shown = ctx.content.entities.find((e) => e.id === r.entity_id);
  return (
    <div className="dr-rec-scale">
      <div className="dr-row wrap">
        <label className="field dr-field">
          <span>{t('dr.rec.stateScale', { views: governedViews(ctx.content, r).join(', ') })}</span>
          <input
            className="input sm"
            value={value}
            maxLength={byText ? 200 : 20}
            placeholder={byText && shown && 'text' in shown ? String(shown.text) : t('dr.rec.stateScale.ph')}
            aria-invalid={!!issue || undefined}
            aria-describedby={`${id}-hint`}
            onChange={(e) => setValue(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="btn sm"
          disabled={!v || !!issue}
          onClick={() => {
            ctx.push([byText ? { op: 'edit_text', id: r.entity_id, text: v } : { op: 'edit_annotation', id: r.entity_id, fields: { value: v }, ...signedBy(ctx.content, r.entity_id) }]);
            setValue('');
          }}
        >
          <PenLine aria-hidden /> {t('dr.rec.stateScale.apply')}
        </button>
      </div>
      <p id={`${id}-hint`} className={issue ? 'small dr-rec-err' : 'faint small'}>
        {issue ? t(`dr.rec.stateScale.${issue}`) : t('dr.rec.stateScale.hint')}
      </p>
    </div>
  );
}
