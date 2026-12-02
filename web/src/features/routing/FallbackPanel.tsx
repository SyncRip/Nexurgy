// The final fallback: step 3 of every kind's chain, and the takeover switch (routing R2). One versioned setting: the current
// model with its fit per kind, a select of every configuration with whether it can serve any kind, the privacy notice (it
// may receive every kind's request content), the takeover switch with its own notice (P20: with it on, a request's content
// can go to the second model of its kind and to the final fallback), a reason, save with the version it was made from,
// history with undo (which restores the switch of the version before); the hang-cover switch (R2 part B) beside it, with
// its own notice (a slow first model is cut sooner and part of the time is kept for the next model); the proposal switch
// and the quiet period (routing R4: the hourly check proposes a new first model only while the switch is on; the quiet
// period, in whole hours, empty for the kind's window, follows an approval or a decline). A save sends a switch only when
// the draft changes it.

import { AlertTriangle, Check, History, Save, ShieldAlert } from 'lucide-react';
import { useId, useState } from 'react';
import { isApiError } from '../../api/client';
import {
  getRoutingSettingsHistory, putRoutingSettings, ROUTED_KINDS, undoRoutingSettings,
  type RoutingModel, type RoutingSettings, type RoutingSettingsVersion,
} from '../../api/routing';
import { Chip } from '../../components/ui/Badges';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from '../evaluation/labels';
import { HistoryPanel } from './HistoryPanel';
import { useRoutingLabels } from './labels';
import { fallbackBody, fallbackDraft, QUIET_HOURS, quietDraft, quietValue, usableKinds } from './model';
import { ReasonField, RoutingError, VersionMeta } from './parts';

export function FallbackPanel({ settings, models, reloading, onSaved, onReload }: {
  settings: RoutingSettings;
  models: RoutingModel[];
  reloading: boolean;
  onSaved: (next: RoutingSettings) => void;
  onReload: () => void;
}) {
  const { t, tn } = useI18n();
  const labels = useRoutingLabels();
  const evalLabels = useEvalLabels();
  const selectId = useId();
  const takeoverNoticeId = useId();
  const hangCoverNoticeId = useId();
  const quietId = useId();
  const [selected, setSelected] = useState(() => fallbackDraft(settings));
  const [takeover, setTakeover] = useState(settings.takeover_enabled);
  const [hangCover, setHangCover] = useState(settings.hang_cover_enabled);
  const [proposals, setProposals] = useState(settings.proposals_enabled);
  const [quiet, setQuiet] = useState(() => quietDraft(settings.quiet_period_s));
  const [reason, setReason] = useState('');
  // A new version (saved here, undone, or found by a reload) starts a fresh draft; a reload of the same version keeps it.
  const [draftVersion, setDraftVersion] = useState(settings.version);
  if (draftVersion !== settings.version) {
    setDraftVersion(settings.version);
    setSelected(fallbackDraft(settings));
    setTakeover(settings.takeover_enabled);
    setHangCover(settings.hang_cover_enabled);
    setProposals(settings.proposals_enabled);
    setQuiet(quietDraft(settings.quiet_period_s));
    setReason('');
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const [history, setHistory] = useState(false);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const takeoverChanged = takeover !== settings.takeover_enabled;
  const hangCoverChanged = hangCover !== settings.hang_cover_enabled;
  const proposalsChanged = proposals !== settings.proposals_enabled;
  const quietChanged = quiet.trim() !== quietDraft(settings.quiet_period_s);
  const quietSent = quietChanged ? quietValue(quiet) : undefined;
  const quietBad = quietChanged && quietSent === undefined;
  const dirty = selected !== fallbackDraft(settings) || takeoverChanged || hangCoverChanged || proposalsChanged || quietChanged;
  const body = quietBad ? null : fallbackBody(selected, settings.version, reason, takeoverChanged ? takeover : undefined,
    hangCoverChanged ? hangCover : undefined, { proposals_enabled: proposalsChanged ? proposals : undefined, quiet_period_s: quietSent });
  const quietSaved = settings.quiet_period_s === null ? t('routing.quiet.window') : evalLabels.duration(settings.quiet_period_s);
  const current = settings.final_fallback;
  const save = async () => {
    if (!dirty || !body || busy || conflict) return;
    setBusy(true);
    setError(null);
    setSaved(null);
    try {
      const next = await putRoutingSettings(body);
      setSaved(next.version);
      onSaved(next);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  const reload = () => { setError(null); setSaved(null); onReload(); };

  return (
    <section className="panel" data-rt-fallback data-rt-settings-version={settings.version}>
      <div className="panel-h">
        <h2>{t('routing.fallback.title')}</h2>
        <span className="grow" />
        <span className="faint small mono">{t('routing.fallback.version', { version: settings.version })}</span>
      </div>
      <div className="panel-b stack">
        <p className="ev-note">{t('routing.fallback.intro')}</p>
        <VersionMeta meta={settings} />
        {current ? (
          <div className="rt-current" data-rt-fallback-current>
            <div className="ev-model">
              <strong className="ev-wrap">{current.entry.label}</strong>
              <span className="faint small ev-wrap">{labels.provider(current.entry.provider)} · <span className="mono">{current.entry.model_id}</span></span>
              <span className="tag mono" title={t('routing.route.title')}>{labels.route(current.entry.route_id)}</span>
              {!current.exists && <Chip tone="err">{t('routing.fallback.gone')}</Chip>}
              {current.exists && !current.usable && <Chip tone="warn">{t('routing.fallback.usableNone')}</Chip>}
            </div>
            <div className="rt-fit">
              <span className="faint small">{t('routing.fallback.fit')}</span>
              <ul className="tag-list rt-fit-list">
                {ROUTED_KINDS.map((kind) => {
                  const fit = current.fit[kind];
                  if (!fit) return null;
                  return (
                    <li key={kind} data-rt-fit={kind}>
                      <Chip tone={fit.usable ? 'ok' : 'warn'} title={fit.usable ? undefined : labels.codes(fit.issue_codes)}>
                        {t(fit.usable ? 'routing.fallback.fitOk' : 'routing.fallback.fitNo', { kind: labels.kind(kind) })}
                      </Chip>
                    </li>
                  );
                })}
              </ul>
            </div>
          </div>
        ) : <p className="faint" data-rt-fallback-current>{t('routing.fallback.none')}</p>}
        <div className="callout warn" role="note" data-rt-notice>
          <ShieldAlert aria-hidden />
          <p>{t('routing.fallback.notice')}</p>
        </div>
        <form className="stack-sm" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <div className="field">
            <label htmlFor={selectId}>{t('routing.fallback.select')}</label>
            <select id={selectId} className="select" value={selected} disabled={busy} onChange={(e) => { setSaved(null); setSelected(e.target.value); }}>
              <option value="">{t('routing.fallback.optionNone')}</option>
              {current && !models.some((m) => m.config_id === current.entry.config_id) && (
                <option value={current.entry.config_id} disabled>{t('routing.fallback.optionGone', { label: current.entry.label })}</option>
              )}
              {models.map((m) => {
                const n = usableKinds(m).length;
                const isCurrent = m.config_id === current?.entry.config_id;
                return (
                  <option key={m.config_id} value={m.config_id} disabled={n === 0 && !isCurrent}>
                    {n > 0 ? tn('routing.fallback.optionUsable', n, { label: m.label }) : t('routing.fallback.optionUnusable', { label: m.label })}
                  </option>
                );
              })}
            </select>
          </div>
          <div className="stack-sm rt-takeover" data-rt-takeover>
            <label className="check">
              <input type="checkbox" checked={takeover} disabled={busy} aria-describedby={takeoverNoticeId}
                onChange={(e) => { setSaved(null); setTakeover(e.target.checked); }} />
              <span>{t('routing.takeover.label')}</span>
            </label>
            <span className="faint small" data-rt-takeover-saved>{t(settings.takeover_enabled ? 'routing.takeover.savedOn' : 'routing.takeover.savedOff')}</span>
            <div className="callout warn" role="note" id={takeoverNoticeId} data-rt-takeover-notice>
              <ShieldAlert aria-hidden />
              <p>{t('routing.takeover.notice')}</p>
            </div>
          </div>
          <div className="stack-sm rt-takeover" data-rt-hang-cover>
            <label className="check">
              <input type="checkbox" checked={hangCover} disabled={busy} aria-describedby={hangCoverNoticeId}
                onChange={(e) => { setSaved(null); setHangCover(e.target.checked); }} />
              <span>{t('routing.hangCover.label')}</span>
            </label>
            <span className="faint small" data-rt-hang-cover-saved>{t(settings.hang_cover_enabled ? 'routing.hangCover.savedOn' : 'routing.hangCover.savedOff')}</span>
            <div className="callout warn" role="note" id={hangCoverNoticeId} data-rt-hang-cover-notice>
              <AlertTriangle aria-hidden />
              <p>{t('routing.hangCover.notice')}</p>
            </div>
          </div>
          <div className="stack-sm rt-takeover" data-rt-proposals>
            <label className="check">
              <input type="checkbox" checked={proposals} disabled={busy}
                onChange={(e) => { setSaved(null); setProposals(e.target.checked); }} />
              <span>{t('routing.proposals.label')}</span>
            </label>
            <span className="faint small" data-rt-proposals-saved>{t(settings.proposals_enabled ? 'routing.proposals.savedOn' : 'routing.proposals.savedOff')}</span>
          </div>
          <div className="field rt-quiet" data-rt-quiet>
            <label htmlFor={quietId}>{t('routing.quiet.label')}</label>
            <input id={quietId} className="input" value={quiet} inputMode="numeric" autoComplete="off" disabled={busy}
              placeholder={t('routing.quiet.window')} aria-invalid={quietBad || undefined} aria-describedby={`${quietId}-hint`}
              onChange={(e) => { setSaved(null); setQuiet(e.target.value); }} />
            <span id={`${quietId}-hint`} className={quietBad ? 'field-error' : 'field-hint'}>
              {quietBad ? t('routing.quiet.invalid', { min: QUIET_HOURS.min, max: QUIET_HOURS.max }) : t('routing.quiet.hint', { saved: quietSaved })}
            </span>
          </div>
          <ReasonField value={reason} onChange={(text) => { setSaved(null); setReason(text); }} disabled={busy} showInvalid={dirty} />
          <RoutingError error={error} onReload={reload} reloading={reloading} />
          <div className="ev-actions">
            <button type="submit" className="btn primary sm" disabled={!dirty || !body || busy || conflict}><Save /> {t(busy ? 'common.saving' : 'routing.fallback.save')}</button>
            {dirty && <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>{t('eval.unsaved')}</Chip>}
            {saved !== null && !dirty && <span className="faint small" role="status"><Check aria-hidden className="ev-ico" /> {t('routing.fallback.saved', { version: saved })}</span>}
          </div>
        </form>
        <div className="ev-actions">
          <button type="button" className="btn sm" aria-expanded={history} onClick={() => setHistory(!history)}><History /> {t(history ? 'routing.history.hide' : 'routing.history.show')}</button>
        </div>
        {history && (
          <HistoryPanel<RoutingSettingsVersion, RoutingSettings>
            subject={t('routing.history.settings')}
            version={settings.version}
            load={(q, o) => getRoutingSettingsHistory(q, o)}
            describe={(item) => [
              item.final_fallback ? t('routing.history.fallback', { label: item.final_fallback.label }) : t('routing.history.noFallback'),
              ...(item.takeover_enabled ? [t('routing.history.takeoverOn')] : []),
              ...(item.hang_cover_enabled ? [t('routing.history.hangCoverOn')] : []),
              ...(item.proposals_enabled ? [t('routing.history.proposalsOn')] : []),
              ...(item.quiet_period_s != null ? [t('routing.history.quiet', { value: evalLabels.duration(item.quiet_period_s) })] : []),
            ].join(t('routing.listSep'))}
            undoText={(previous, next, previousVersion) => {
              const fallback = previous?.final_fallback
                ? t('routing.undo.bodyFallback', { next, previous: previousVersion, model: previous.final_fallback.label })
                : t('routing.undo.bodyNoFallback', { next });
              const restored = previous?.takeover_enabled ?? false;  // version 0: off
              const restoredCover = previous?.hang_cover_enabled ?? false;
              const restoredProposals = previous?.proposals_enabled ?? false;
              const restoredQuiet = previous?.quiet_period_s ?? null;
              return [
                fallback,
                ...(restored === settings.takeover_enabled ? [] : [t(restored ? 'routing.undo.takeoverOn' : 'routing.undo.takeoverOff')]),
                ...(restoredCover === settings.hang_cover_enabled ? []
                  : [t(restoredCover ? 'routing.undo.hangCoverOn' : 'routing.undo.hangCoverOff')]),
                ...(restoredProposals === settings.proposals_enabled ? []
                  : [t(restoredProposals ? 'routing.undo.proposalsOn' : 'routing.undo.proposalsOff')]),
                ...(restoredQuiet === settings.quiet_period_s ? [] : [t('routing.undo.quiet', {
                  value: restoredQuiet === null ? t('routing.quiet.window') : evalLabels.duration(restoredQuiet) })]),
              ].join(' ');
            }}
            undo={(b) => undoRoutingSettings(b)}
            onUndone={onSaved}
            onReload={reload}
          />
        )}
      </div>
    </section>
  );
}
