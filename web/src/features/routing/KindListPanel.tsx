// One routed kind's ordered allowed list: its slots and what the list sets, the privacy notice above the list, the draft
// (move up / down, remove, add; unusable models are offered disabled with their codes), each entry's position role and
// readiness as the server checked it, the chain preview of the saved list with its skip reasons and route warning, a
// reason and save naming the version the draft was made from, and the history with undo. Whether a model may serve the
// kind is the server's answer: the view shows it and never recomputes it.

import { AlertTriangle, ArrowDown, ArrowUp, Check, History, Plus, Save, ShieldAlert, X } from 'lucide-react';
import { useId, useState } from 'react';
import { isApiError } from '../../api/client';
import type { EvalSlot } from '../../api/evaluation';
import {
  getRoutingKindHistory, putRoutingList, ROUTING_MAX_ENTRIES, undoRoutingList,
  type RoutedKind, type RoutingKindView, type RoutingListVersion, type RoutingModel, type RoutingSlotLock,
} from '../../api/routing';
import { Chip } from '../../components/ui/Badges';
import { useI18n } from '../../i18n/I18nProvider';
import { HistoryPanel } from './HistoryPanel';
import { useRoutingLabels } from './labels';
import { addable, addEntry, listBody, listDirty, listDraft, moveEntry, positionRole, removeEntry, type ListDraft } from './model';
import { ReasonField, RoutingError, VersionMeta } from './parts';

// With takeover off, a kind that owns no slot uses each slot's default: set by the owner kind's list when that list holds a
// model, else in Model management. The form is picked by the number of slots, never by `tn` (one plural form in Chinese).
const OFF_KEYS = {
  list: { one: 'routing.kind.offList.one', many: 'routing.kind.offList.many' },
  default: { one: 'routing.kind.offDefault.one', many: 'routing.kind.offDefault.many' },
} as const;

export function KindListPanel({ view, models, owners, listed, lock, reloading, onSaved, onReload }: {
  view: RoutingKindView;
  models: RoutingModel[];
  /** slot → the kind whose list sets its default. */
  owners: Partial<Record<EvalSlot, RoutedKind>>;
  /** The kinds whose saved list holds a model. */
  listed: ReadonlySet<RoutedKind>;
  /** The slot this list sets while another model holds it (save again to apply), else null. */
  lock: RoutingSlotLock | null;
  reloading: boolean;
  onSaved: (next: RoutingKindView) => void;
  onReload: () => void;
}) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  const addId = useId();
  const [draft, setDraft] = useState<ListDraft>(() => listDraft(view));
  const [reason, setReason] = useState('');
  // A new version (saved here, undone, or found by a reload) starts a fresh draft for this kind only; a reload that finds
  // the same version keeps the draft as edited.
  const [draftVersion, setDraftVersion] = useState(view.version);
  if (draftVersion !== view.version) {
    setDraftVersion(view.version);
    setDraft(listDraft(view));
    setReason('');
  }
  const [pick, setPick] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const [history, setHistory] = useState(false);
  const kindName = labels.kind(view.kind);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const dirty = listDirty(view, draft);
  const body = listBody(draft, view.version, reason);
  const savable = (dirty || lock !== null) && body !== null && !busy && !conflict;
  const options = addable(models, view.kind, draft);
  const full = draft.length >= ROUTING_MAX_ENTRIES;
  const byId = new Map(models.map((m) => [m.config_id, m]));
  const edit = (next: ListDraft) => { setSaved(null); setDraft(next); };

  const save = async () => {
    if (!savable || !body) return;
    setBusy(true);
    setError(null);
    setSaved(null);
    try {
      const next = await putRoutingList(view.kind, body);
      setSaved(next.version);
      onSaved(next);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  const reload = () => { setError(null); setSaved(null); onReload(); };

  const names = (list: string[]) => list.map((name) => t('routing.quote', { name })).join(t('routing.listSep'));
  const off = (['list', 'default'] as const).flatMap((by) => {
    const slots = view.slots.filter((s) => { const o = owners[s]; return !!o && o !== view.kind && listed.has(o) === (by === 'list'); });
    return slots.length ? [t(OFF_KEYS[by][slots.length === 1 ? 'one' : 'many'], { slots: names(slots.map(labels.slot)), owners: names(slots.map((s) => labels.kind(owners[s]!))) })] : [];
  });
  const effect = view.owns_slot
    ? t('routing.kind.setsDefault', { slot: labels.slot(view.owns_slot) })
    : off.length ? t('routing.kind.afterTakeover', { off: off.join(t('routing.kind.offAnd')) }) : null;

  return (
    <section className="panel" data-rt-kind={view.kind} data-rt-list-version={view.version}>
      <div className="panel-h">
        <h2>{kindName}</h2>
        <span className="grow" />
        <span className="faint small mono">{t('routing.kind.version', { version: view.version })}</span>
      </div>
      <div className="panel-b stack">
        <div className="ev-kind-meta">
          <div>
            <span className="faint">{t('routing.kind.slots')}</span>
            <span className="tag-list">{view.slots.map((s) => <span key={s} className="tag">{labels.slot(s)}</span>)}</span>
          </div>
        </div>
        {effect && <p className="ev-note" data-rt-effect={view.effect}>{effect}</p>}
        <VersionMeta meta={view} />
        {lock && (
          <div className="callout warn" role="note" data-rt-reapply>
            <AlertTriangle aria-hidden />
            <p>{t('routing.kind.reapply', { slot: labels.slot(view.owns_slot ?? ''), label: lock.label ?? '' })}</p>
          </div>
        )}
        <div className="callout warn" role="note" data-rt-notice>
          <ShieldAlert aria-hidden />
          <p>{t('routing.kind.notice')}</p>
        </div>
        {draft.length === 0 ? <p className="faint" data-rt-list>{t('routing.kind.empty')}</p> : (
          <ol className="rt-entries" data-rt-list aria-label={t('routing.kind.list', { kind: kindName })}>
            {draft.map((id, index) => (
              <EntryRow key={id} id={id} index={index} count={draft.length} view={view} model={byId.get(id)} busy={busy}
                onMove={(by) => edit(moveEntry(draft, index, by))} onRemove={() => edit(removeEntry(draft, index))} />
            ))}
          </ol>
        )}
        <div className="rt-add">
          <label htmlFor={addId} className="faint small">{t('routing.kind.add')}</label>
          <select id={addId} className="select" value={pick} disabled={busy || full || options.length === 0} onChange={(e) => setPick(e.target.value)}>
            <option value="">{t('routing.kind.addPlaceholder')}</option>
            {options.map(({ model, usable, codes }) => (
              <option key={model.config_id} value={model.config_id} disabled={!usable}>
                {usable ? `${model.label} · ${model.model_id}` : t('routing.kind.optionUnusable', { label: model.label, codes: labels.codes(codes) })}
              </option>
            ))}
          </select>
          <button type="button" className="btn sm" disabled={!pick || busy || full} onClick={() => { edit(addEntry(draft, pick)); setPick(''); }}><Plus /> {t('routing.kind.addButton')}</button>
          {full && <span className="faint small">{t('routing.kind.full', { max: ROUTING_MAX_ENTRIES })}</span>}
          {models.length === 0 && <span className="faint small">{t('routing.kind.noModels')}</span>}
        </div>
        <ChainPreview view={view} />
        <ReasonField value={reason} onChange={(text) => { setSaved(null); setReason(text); }} disabled={busy} showInvalid={dirty || lock !== null} />
        <RoutingError error={error} onReload={reload} reloading={reloading} />
        <div className="ev-actions">
          <button type="button" className="btn primary sm" disabled={!savable} onClick={() => void save()}><Save /> {t(busy ? 'common.saving' : 'routing.kind.save')}</button>
          {dirty && <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>{t('eval.unsaved')}</Chip>}
          {saved !== null && !dirty && <span className="faint small" role="status"><Check aria-hidden className="ev-ico" /> {t('routing.kind.saved', { version: saved })}</span>}
          <span className="grow" />
          <button type="button" className="btn sm" aria-expanded={history} onClick={() => setHistory(!history)}><History /> {t(history ? 'routing.history.hide' : 'routing.history.show')}</button>
        </div>
        {history && (
          <HistoryPanel<RoutingListVersion, RoutingKindView>
            subject={kindName}
            version={view.version}
            load={(q, o) => getRoutingKindHistory(view.kind, q, o)}
            describe={(item) => (item.entries.length
              ? <ol className="rt-history-entries">{item.entries.map((e) => <li key={e.config_id}>{e.label} · <span className="mono">{e.model_id}</span></li>)}</ol>
              : t('routing.history.noEntries'))}
            undoText={(previous, next, previousVersion) => (previous?.entries.length
              ? t('routing.undo.bodyList', { next, previous: previousVersion, models: previous.entries.map((e) => e.label).join(t('routing.listSep')) })
              : t('routing.undo.bodyNoList', { next }))}
            undo={(b) => undoRoutingList(view.kind, b)}
            onUndone={onSaved}
            onReload={reload}
          />
        )}
      </div>
    </section>
  );
}

/** One model of the draft: position and its role, name, route, and its readiness as the server checked it (saved entries:
 * per slot; a model added in this draft: whether it can serve the kind). */
function EntryRow({ id, index, count, view, model, busy, onMove, onRemove }: {
  id: string;
  index: number;
  count: number;
  view: RoutingKindView;
  model: RoutingModel | undefined;
  busy: boolean;
  onMove: (by: -1 | 1) => void;
  onRemove: () => void;
}) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  const saved = view.entries.find((e) => e.config_id === id);
  const label = model?.label ?? saved?.label ?? id.slice(0, 8);
  const provider = model?.provider ?? saved?.provider ?? '';
  const modelId = model?.model_id ?? saved?.model_id ?? '';
  const role = positionRole(index);
  const usable = saved ? saved.usable : model?.usable_for[view.kind] === true;
  const codes = saved ? saved.issue_codes : model?.issue_codes_for[view.kind] ?? [];
  return (
    <li className="ev-model rt-entry" data-rt-entry={id} data-rt-position={index + 1} data-rt-role={role}>
      <span className="rt-pos mono">{index + 1}</span>
      <Chip tone={role === 'allowed' ? 'pending' : 'accent'}>{t(`routing.position.${role}`)}</Chip>
      <strong className="ev-wrap">{label}</strong>
      <span className="faint small ev-wrap">{provider && labels.provider(provider)} · <span className="mono">{modelId}</span></span>
      <span className="tag mono" title={t('routing.route.title')}>{labels.route(model?.route_id ?? saved?.route_id)}</span>
      <span className="tag-list">
        {saved ? view.slots.map((s) => {
          const r = saved.slots[s];
          return (
            <Chip key={s} tone={r?.ready ? 'ok' : 'warn'} title={r && !r.ready && r.issue_codes.length ? labels.codes(r.issue_codes) : undefined}>
              {t(r?.ready ? 'routing.entry.ready' : 'routing.entry.notReady', { slot: labels.slot(s) })}
            </Chip>
          );
        }) : <Chip tone="pending">{t('routing.entry.new')}</Chip>}
        {(saved?.simulated ?? model?.simulated) && <Chip tone="stale">{t('routing.entry.simulated')}</Chip>}
        {(saved || model) && <Chip tone={usable ? 'ok' : 'err'}>{t(usable ? 'routing.entry.usable' : 'routing.entry.unusable')}</Chip>}
      </span>
      {!usable && codes.length > 0 && <p className="rt-codes small" data-rt-codes>{labels.codes(codes)}</p>}
      {saved?.warnings.map((w) => (
        <p key={w} className="rt-entry-warning small" data-rt-warning={w}><AlertTriangle aria-hidden className="ev-ico" /> {labels.warning(w)}</p>
      ))}
      <span className="rt-entry-actions">
        <button type="button" className="btn ghost icon sm" aria-label={t('routing.kind.moveUp', { label })} disabled={busy || index === 0} onClick={() => onMove(-1)}><ArrowUp /></button>
        <button type="button" className="btn ghost icon sm" aria-label={t('routing.kind.moveDown', { label })} disabled={busy || index === count - 1} onClick={() => onMove(1)}><ArrowDown /></button>
        <button type="button" className="btn ghost icon sm" aria-label={t('routing.kind.remove', { label })} disabled={busy} onClick={onRemove}><X /></button>
      </span>
    </li>
  );
}

/** The chains built from the saved list, one per slot of the kind, each step with why it would be skipped, and the route
 * warning of each chain. */
function ChainPreview({ view }: { view: RoutingKindView }) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  const multi = view.slots.length > 1;
  return (
    <div className="rt-chains" data-rt-chains>
      <p className="faint small">{t('routing.chain.hint')}</p>
      {view.slots.map((slot) => {
        const steps = view.chains[slot] ?? [];
        const warning = view.route_warnings[slot] ?? null;
        return (
          <div key={slot} className="rt-chain" data-rt-chain={slot}>
            <h3>{multi ? t('routing.chain.slot', { slot: labels.slot(slot) }) : t('routing.chain.title')}</h3>
            <ol className="rt-steps">
              {steps.map((step) => (
                <li key={step.step} className="rt-step" data-rt-step={step.step} data-rt-skip={step.skip ?? 'none'}>
                  <span className="rt-step-n">{t('routing.chain.step', { n: step.step })}</span>
                  <span className="faint small">{labels.stepSource(step.source)}</span>
                  {step.config_id && (
                    <>
                      <strong className="ev-wrap">{step.label ?? step.config_id.slice(0, 8)}</strong>
                      {step.model_id && <span className="mono small ev-wrap">{step.model_id}</span>}
                      <span className="tag mono" title={t('routing.route.title')}>{labels.route(step.route_id)}</span>
                    </>
                  )}
                  {step.skip === null ? <Chip tone="ok">{t('routing.chain.serves')}</Chip>
                    : step.skip === 'absent' ? <Chip tone="pending">{labels.skip(step.skip)}</Chip>
                      : <Chip tone="warn">{t('routing.chain.skipped', { reason: labels.skip(step.skip) })}</Chip>}
                  {step.issue_codes.length > 0 && (
                    <span className="tag-list">{step.issue_codes.map((c) => <span key={c} className="tag" title={c} data-rt-code={c}>{labels.code(c)}</span>)}</span>
                  )}
                </li>
              ))}
            </ol>
            {warning && (
              <div className="callout warn slim" role="note" data-rt-route-warning={warning}>
                <AlertTriangle aria-hidden />
                <span>{labels.warning(warning)}</span>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
