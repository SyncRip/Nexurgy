// The models that take part in evaluation, per kind of task. Each kind is saved on its own as the whole desired list,
// naming the kind's version; the privacy notice (P20) stands above every list because ticking a model is the
// permission to send it this kind's request content.

import { AlertTriangle, Check, RefreshCw, Save, ShieldAlert } from 'lucide-react';
import { useState } from 'react';
import { isApiError } from '../../api/client';
import { getEvalKinds, putEvalKindModels, type EvalKind } from '../../api/evaluation';
import { Chip } from '../../components/ui/Badges';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { kindBody, kindDirty, kindDraft } from './model';

export function ModelsView() {
  const { t } = useI18n();
  const res = useResource((signal) => getEvalKinds({ signal }), []);
  if (!res.data) return res.error ? <ErrorState error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={4} cols={3} />;
  const replace = (next: EvalKind) => res.setData((list) => (list ?? []).map((k) => (k.kind === next.kind ? next : k)));
  return (
    <div className="stack">
      <p className="ev-note">{t('eval.models.intro')}</p>
      {res.data.map((k) => <KindPanel key={k.kind} kind={k} reloading={res.loading} onSaved={replace} onReload={res.reload} />)}
    </div>
  );
}

function KindPanel({ kind, reloading, onSaved, onReload }: { kind: EvalKind; reloading: boolean; onSaved: (k: EvalKind) => void; onReload: () => void }) {
  const { t } = useI18n();
  const labels = useEvalLabels();
  const [draft, setDraft] = useState(() => kindDraft(kind));
  // A kind's version changes with every save of its list (here or by someone else, seen on reload): a new version starts
  // a fresh draft for this kind only; a reload that finds the same version keeps what was ticked.
  const [draftVersion, setDraftVersion] = useState(kind.version);
  if (draftVersion !== kind.version) {
    setDraftVersion(kind.version);
    setDraft(kindDraft(kind));
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const dirty = kindDirty(kind, draft);
  const kindName = labels.taskKind(kind.kind);
  const save = async () => {
    if (!dirty || busy || conflict) return;
    setBusy(true);
    setError(null);
    try {
      const next = await putEvalKindModels(kind.kind, kindBody(kind, draft));
      setSaved(true);
      onSaved(next);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel" data-eval-kind={kind.kind}>
      <div className="panel-h">
        <h2>{kindName}</h2>
        <span className="grow" />
        <span className="faint small mono">{t('eval.models.version', { version: kind.version })}</span>
      </div>
      <div className="panel-b stack">
        <div className="ev-kind-meta">
          <div><span className="faint">{t('eval.models.roles')}</span><span className="tag-list">{kind.roles.map((r) => <span key={r} className="tag mono">{r}</span>)}</span></div>
          <div>
            <span className="faint">{t('eval.models.slots')}</span>
            {kind.slots.length ? <span className="tag-list">{kind.slots.map((s) => <span key={s} className="tag">{labels.slot(s)}</span>)}</span> : <span>{t('eval.models.noSlots')}</span>}
          </div>
        </div>
        <div className="callout warn" role="note" data-eval-notice>
          <ShieldAlert aria-hidden />
          <p>{t('eval.models.notice')}</p>
        </div>
        {kind.models.length === 0 ? <p className="faint" data-eval-list>{t('eval.models.empty')}</p> : (
          <ul className="ev-models" data-eval-list>
            {kind.models.map((m) => {
              const on = draft[m.config_id] ?? m.takes_part;
              return (
                <li key={m.config_id} className="ev-model">
                  <label className="check">
                    <input type="checkbox" checked={on} disabled={busy} aria-label={t('eval.models.takesPart', { label: m.label, kind: kindName })}
                      onChange={(e) => { setSaved(false); setDraft({ ...draft, [m.config_id]: e.target.checked }); }} />
                    <span>{m.label}</span>
                  </label>
                  <span className="faint small ev-wrap">{labels.provider(m.provider)} · <span className="mono">{m.model_id}</span></span>
                  <span className="tag-list">
                    {m.enabled ? <Chip tone="ok">{t('settings.models.enabled')}</Chip> : <Chip tone="pending">{t('settings.models.disabled')}</Chip>}
                    {kind.slots.map((s) => (
                      <Chip key={s} tone={m.ready[s] ? 'ok' : 'warn'}>{t(m.ready[s] ? 'eval.models.ready' : 'eval.models.notReady', { slot: labels.slot(s) })}</Chip>
                    ))}
                    {m.simulated && <Chip tone="stale">{t('eval.models.simulated')}</Chip>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
        {conflict ? (
          <div className="callout warn" role="alert">
            <AlertTriangle aria-hidden />
            <p className="grow">{t('eval.conflict')}</p>
            <button type="button" className="btn sm" disabled={reloading} onClick={() => { setError(null); onReload(); }}><RefreshCw /> {t('eval.reload')}</button>
          </div>
        ) : <ErrorNotice error={error} />}
        <div className="ev-actions">
          <button type="button" className="btn primary sm" disabled={!dirty || busy || conflict} onClick={() => void save()}><Save /> {t(busy ? 'common.saving' : 'eval.models.save')}</button>
          {dirty && <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>{t('eval.unsaved')}</Chip>}
          {saved && !dirty && <span className="faint small" role="status"><Check aria-hidden className="ev-ico" /> {t('eval.models.saved', { version: kind.version })}</span>}
          <span className="faint small">{t('eval.models.removeNote')}</span>
        </div>
      </div>
    </section>
  );
}
