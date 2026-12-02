// Evaluation settings: one versioned form. A save names the version it was made from; a 409 `version_conflict` keeps the
// draft and offers a reload. The expiry dry run (scoring E6) is a checkbox of the form, sent only when changed; turning it
// off asks first, in words (the next pass then deletes expired evaluation details for good), and after a confirmed save
// focus goes to the result line. Under it, the expiry report: counts and times only, never a key, a text or a person.

import { AlertTriangle, Check, RefreshCw, Save } from 'lucide-react';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { isApiError } from '../../api/client';
import { EVAL_MODES, getEvalExpiry, getEvalSettings, putEvalSettings, type EvalExpiryReport, type EvalMode, type EvalSettings } from '../../api/evaluation';
import { Chip } from '../../components/ui/Badges';
import { Button } from '../../components/ui/Button';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource, type Resource } from '../../hooks/useResource';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { parseWhole, SETTINGS_BOUNDS, settingsBody, settingsDirty, settingsDraft, settingsInvalid, type SettingsDraft, type SettingsNumberField } from './model';

const FIELD_LABELS: Record<SettingsNumberField, MessageKey> = {
  parallel_limit: 'eval.limit',
  max_wait_redo_s: 'eval.maxWaitRedo',
  max_wait_review_s: 'eval.maxWaitReview',
  reviewers_per_result: 'eval.reviewers',
  detail_days: 'eval.detailDays',
};
const FOCUS_WITH_RING: FocusOptions & { focusVisible?: boolean } = { focusVisible: true };

export function SettingsView() {
  const { t } = useI18n();
  const res = useResource((signal) => getEvalSettings({ signal }), []);
  const report = useResource((signal) => getEvalExpiry({ signal }), []);
  const [draft, setDraft] = useState<SettingsDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [savedVersion, setSavedVersion] = useState<number | null>(null);
  const [confirming, setConfirming] = useState(false);
  const outcome = useRef<HTMLDivElement>(null);
  const sent = useRef(false);
  // Every load (first, reload, the saved answer) replaces the draft; a refused save leaves it as typed.
  useEffect(() => { if (res.data) setDraft(settingsDraft(res.data)); }, [res.data]);
  // A confirmed save closes the dialog without returning focus (`finalFocus`); the result line takes it after the commit.
  useEffect(() => {
    if (confirming || !sent.current) return;
    sent.current = false;
    outcome.current?.focus(FOCUS_WITH_RING);
  }, [confirming]);

  if (!res.data || !draft) return res.error ? <ErrorState error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={4} cols={2} />;
  const saved = res.data;
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const dirty = settingsDirty(saved, draft);
  const invalid = settingsInvalid(draft);
  const body = settingsBody(draft, saved);
  const send = async () => {
    if (!body || busy) return;
    setBusy(true);
    setError(null);
    setSavedVersion(null);
    try {
      const next = await putEvalSettings(body);
      res.setData(next);
      setSavedVersion(next.version);
      report.reload();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  };
  const save = () => {
    if (!body || !dirty || busy || conflict) return;
    // Turning the dry run off turns deletion on: asked first; a dismiss sends nothing and keeps the draft.
    if (body.expiry_dry_run === false) {
      sent.current = false;
      setConfirming(true);
      return;
    }
    void send();
  };
  const reload = () => { setError(null); setSavedVersion(null); res.reload(); };
  const edit = (patch: Partial<SettingsDraft>) => { setSavedVersion(null); setDraft({ ...draft, ...patch }); };

  return (
    <section className="panel" data-eval-settings-version={saved.version}>
      <div className="panel-h">
        <h2>{t('eval.settings.title')}</h2>
        <span className="grow" />
        {dirty ? <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>{t('eval.unsaved')}</Chip> : null}
      </div>
      <div className="panel-b stack">
        <SettingsMeta settings={saved} />
        {(conflict || error !== null || savedVersion !== null) && (
          <div ref={outcome} tabIndex={-1} className="stack-sm ev-outcome" data-eval-settings-outcome>
            {conflict ? (
              <div className="callout warn" role="alert">
                <AlertTriangle aria-hidden />
                <p className="grow">{t('eval.conflict')}</p>
                <button type="button" className="btn sm" onClick={reload} disabled={res.loading}><RefreshCw /> {t('eval.reload')}</button>
              </div>
            ) : <ErrorNotice error={error} />}
            {savedVersion !== null && !dirty && <p className="callout ok slim" role="status"><Check aria-hidden /> {t('eval.settings.saved', { version: savedVersion })}</p>}
          </div>
        )}
        <form className="form-grid" onSubmit={(e) => { e.preventDefault(); save(); }}>
          <ModeField value={draft.mode} disabled={busy} onChange={(mode) => edit({ mode })} />
          <NumberField field="parallel_limit" draft={draft} invalid={invalid} disabled={busy} onChange={edit}>
            <CeilingNote settings={saved} />
          </NumberField>
          <NumberField field="max_wait_redo_s" draft={draft} invalid={invalid} disabled={busy} onChange={edit} duration />
          <NumberField field="max_wait_review_s" draft={draft} invalid={invalid} disabled={busy} onChange={edit} duration />
          <NumberField field="reviewers_per_result" draft={draft} invalid={invalid} disabled={busy} onChange={edit} />
          <NumberField field="detail_days" draft={draft} invalid={invalid} disabled={busy} onChange={edit} />
          <DryRunField checked={draft.expiry_dry_run} disabled={busy} onChange={(on) => edit({ expiry_dry_run: on })} />
          <ExpiryReportNote report={report} />
          <div className="ev-actions span-2">
            <button type="submit" className="btn primary" disabled={!dirty || !body || busy || conflict}><Save /> {t(busy ? 'common.saving' : 'eval.settings.save')}</button>
          </div>
        </form>
      </div>
      {confirming && (
        <ConfirmDialog
          title={t('eval.expiryDryRun.confirmTitle')}
          body={t('eval.expiryDryRun.confirmBody')}
          confirmLabel={t('eval.expiryDryRun.confirm')}
          danger
          busy={busy}
          finalFocus={() => !sent.current}
          onConfirm={() => { sent.current = true; void send(); }}
          onClose={() => { if (!busy) setConfirming(false); }}
        />
      )}
    </section>
  );
}

function SettingsMeta({ settings }: { settings: EvalSettings }) {
  const { t, fmt } = useI18n();
  const author = settings.author;
  return (
    <p className="ev-meta">
      <strong>{t('eval.settings.version', { version: settings.version })}</strong>
      <span>{author === null ? t('eval.settings.seed') : author.name ? t('eval.settings.by', { name: author.name }) : t('eval.settings.byRemoved')}</span>
      {settings.created_at && <time dateTime={settings.created_at}>{fmt.dateTime(settings.created_at)}</time>}
    </p>
  );
}

function ModeField({ value, disabled, onChange }: { value: EvalMode; disabled: boolean; onChange: (mode: EvalMode) => void }) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="field span-2">
      <label htmlFor={id}>{t('eval.mode')}</label>
      <select id={id} className="select" value={value} disabled={disabled} aria-describedby={`${id}-hint`} onChange={(e) => onChange(e.target.value as EvalMode)}>
        {EVAL_MODES.map((m) => <option key={m} value={m}>{t(`eval.mode.${m}`)}</option>)}
      </select>
      <span id={`${id}-hint`} className="field-hint">{t(`eval.mode.hint.${value}`)}</span>
    </div>
  );
}

function NumberField({ field, draft, invalid, disabled, onChange, duration, children }: {
  field: SettingsNumberField;
  draft: SettingsDraft;
  invalid: SettingsNumberField[];
  disabled: boolean;
  onChange: (patch: Partial<SettingsDraft>) => void;
  duration?: boolean;
  children?: ReactNode;
}) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const id = useId();
  const [min, max] = SETTINGS_BOUNDS[field];
  const bad = invalid.includes(field);
  const value = draft[field];
  const parsed = parseWhole(value, min, max);
  const range = { min: fmt.number(min), max: fmt.number(max) };
  return (
    <div className={`field${field === 'parallel_limit' ? ' span-2' : ''}`}>
      <label htmlFor={id} className="ev-label">{t(FIELD_LABELS[field])}</label>
      <input id={id} className="input" inputMode="numeric" autoComplete="off" value={value} disabled={disabled} aria-invalid={bad || undefined}
        aria-describedby={`${id}-hint`} data-eval-field={field} onChange={(e) => onChange({ [field]: e.target.value } as Partial<SettingsDraft>)} />
      <span id={`${id}-hint`} className={bad ? 'field-error' : 'field-hint'}>
        {bad ? t('eval.range', range)
          : duration ? t('eval.maxWait.hint', { duration: labels.duration(parsed) })
            : field === 'parallel_limit' ? t('eval.limit.zero')
              : field === 'detail_days' ? t('eval.detailDays.hint', range) : t('eval.range', range)}
      </span>
      {children}
    </div>
  );
}

/** The parallel limit is a deployment-wide ceiling: one worker runs at most its thread count and its CAD slots. */
function CeilingNote({ settings }: { settings: EvalSettings }) {
  const { t, tn, fmt } = useI18n();
  const labels = useEvalLabels();
  const w = settings.worker;
  const note = w === null ? t('eval.limit.ceilingUnseen')
    : w.cad_slots === 1 ? tn('eval.limit.ceiling', w.threads)
      : tn('eval.limit.ceilingSlots', w.threads, { cad: fmt.number(w.cad_slots) });
  return (
    <div className="ev-note" role="note" data-eval-ceiling>
      <p>{note}</p>
      <p className="faint">{w === null ? t('eval.worker.none') : t('eval.worker.seen', { ago: labels.duration(w.seen_s), threads: fmt.number(w.threads), cad: fmt.number(w.cad_slots) })}</p>
    </div>
  );
}

/** The dry run as a checkbox of the form; its hint says what the ticked state does. */
function DryRunField({ checked, disabled, onChange }: { checked: boolean; disabled: boolean; onChange: (on: boolean) => void }) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="field span-2">
      <label className="check ev-check">
        <input type="checkbox" checked={checked} disabled={disabled} aria-describedby={`${id}-hint`} data-eval-field="expiry_dry_run"
          onChange={(e) => onChange(e.target.checked)} />
        {t('eval.expiryDryRun')}
      </label>
      <span id={`${id}-hint`} className="field-hint">{t(checked ? 'eval.expiryDryRun.on' : 'eval.expiryDryRun.off')}</span>
    </div>
  );
}

/** The expiry report (`GET /expiry`) under the lifetime: due requests by reason, what a deleting pass removes by detail
 * kind, the expired count and the newest orphan sweep. Counts and times only; a reason or kind a newer server sends is
 * shown raw. Refresh is the shared `Button` (focus stays while it reloads). */
function ExpiryReportNote({ report }: { report: Resource<EvalExpiryReport> }) {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const r = report.data;
  const items = (entries: [string, number][], label: (code: string) => string) =>
    entries.map(([code, n]) => t('eval.expiry.item', { label: label(code), n: fmt.number(n) })).join(t('eval.expiry.sep'));
  let lines: ReactNode = null;
  if (r) {
    const { subjects, oldest_expire_at: oldest, ...byReason } = r.due;
    const reasons = items(Object.entries(byReason), labels.expiryReason);
    const details = r.would_remove.details;
    const o = r.orphans;
    lines = (
      <>
        <p data-eval-expiry-mode>{t(r.dry_run ? 'eval.expiry.dryOn' : 'eval.expiry.dryOff')}</p>
        <p data-eval-expiry-due>
          {subjects === 0 ? t('eval.expiry.dueNone')
            : oldest ? t('eval.expiry.dueOldest', { count: fmt.number(subjects), reasons, time: fmt.dateTime(oldest) })
              : t('eval.expiry.due', { count: fmt.number(subjects), reasons })}
        </p>
        {subjects > 0 && (
          <p data-eval-expiry-remove>
            {t('eval.expiry.remove', {
              details: fmt.number(Object.values(details).reduce((a, b) => a + b, 0)), kinds: items(Object.entries(details), labels.detailKind),
              bodies: fmt.number(r.would_remove.call_bodies), jobs: fmt.number(r.would_remove.open_jobs),
            })}
          </p>
        )}
        <p data-eval-expiry-expired>
          {r.expired.subjects === 0 || !r.expired.last_at ? t('eval.expiry.expiredNone')
            : t('eval.expiry.expired', { count: fmt.number(r.expired.subjects), time: fmt.dateTime(r.expired.last_at) })}
        </p>
        <p data-eval-expiry-orphans>
          {o === null ? t('eval.expiry.orphansNone') : t(o.dry_run ? 'eval.expiry.orphansDry' : 'eval.expiry.orphans', {
            time: fmt.dateTime(o.at), folders: fmt.number(o.folders), keys: fmt.number(o.keys), young: fmt.number(o.young),
            unexpired: fmt.number(o.unexpired), other: fmt.number(o.not_subject),
          })}
          {o?.cut ? ` ${t('eval.expiry.orphansCut')}` : null}
        </p>
      </>
    );
  }
  return (
    <div className="span-2 stack-sm" data-eval-expiry>
      <div className="ev-toolbar">
        <strong className="small">{t('eval.expiry.title')}</strong>
        {r && <time className="faint small" dateTime={r.as_of}>{t('eval.expiry.asOf', { time: fmt.dateTime(r.as_of) })}</time>}
        <span className="grow" />
        <Button size="sm" icon={<RefreshCw />} loading={report.loading} onClick={report.reload}>{t('eval.queue.refresh')}</Button>
      </div>
      <ErrorNotice error={report.error} onRetry={report.reload} />
      {r ? <div className="ev-note ev-wrap">{lines}</div> : !report.error && <SkeletonRows rows={2} cols={1} />}
    </div>
  );
}
