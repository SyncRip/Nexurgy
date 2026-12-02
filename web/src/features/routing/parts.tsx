// Pieces shared by the panels of the "Lists and order" view: a version's meta line, the reason field, and the error
// area (a version conflict keeps the draft and offers a reload; a refusal names every model the server refused).

import { AlertTriangle, RefreshCw } from 'lucide-react';
import { useId } from 'react';
import { isApiError } from '../../api/client';
import type { EvalAuthor } from '../../api/evaluation';
import { ROUTING_REASON_MAX } from '../../api/routing';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { useRoutingLabels } from './labels';
import { reasonValue } from './model';

interface Meta {
  version: number;
  source: string | null;
  undo_of_version: number | null;
  reason: string | null;
  author: EvalAuthor | null;
  created_at: string | null;
}

/** Version, where it came from, its author, time and reason; version 0 says nothing was saved. */
export function VersionMeta({ meta }: { meta: Meta }) {
  const { t, fmt } = useI18n();
  const labels = useRoutingLabels();
  if (meta.version === 0) return <p className="ev-meta" data-rt-version={0}><strong>{t('routing.version.none')}</strong></p>;
  const author = meta.author;
  return (
    <div className="rt-meta" data-rt-version={meta.version}>
      <p className="ev-meta">
        <strong>{t('routing.version', { version: meta.version })}</strong>
        {meta.source && <span>{meta.undo_of_version !== null ? t('routing.undoOf', { version: meta.undo_of_version }) : labels.source(meta.source)}</span>}
        {author && <span>{author.name ? t('routing.by', { name: author.name }) : t('routing.byRemoved')}</span>}
        {meta.created_at && <time dateTime={meta.created_at}>{fmt.dateTime(meta.created_at)}</time>}
      </p>
      {meta.reason && <p className="rt-reason ev-wrap">{t('routing.reasonShown', { reason: meta.reason })}</p>}
    </div>
  );
}

/** The administrator's reason, required by every write (1-500 characters once trimmed). */
export function ReasonField({ value, onChange, disabled, showInvalid }: { value: string; onChange: (text: string) => void; disabled?: boolean; showInvalid?: boolean }) {
  const { t } = useI18n();
  const id = useId();
  const bad = !!showInvalid && value !== '' && reasonValue(value) === null;
  return (
    <div className="field rt-reason-field">
      <label htmlFor={id}>{t('routing.reason')}</label>
      <input id={id} className="input" value={value} maxLength={ROUTING_REASON_MAX} autoComplete="off" disabled={disabled}
        aria-invalid={bad || undefined} aria-describedby={`${id}-hint`} onChange={(e) => onChange(e.target.value)} />
      <span id={`${id}-hint`} className={bad ? 'field-error' : 'field-hint'}>{t(bad ? 'routing.reason.invalid' : 'routing.reason.hint')}</span>
    </div>
  );
}

interface RefusedEntry { config_id?: unknown; label?: unknown; issue_codes?: unknown }

/** The models a refusal names (`model_not_usable`, `undo_model_unusable`): label (or the id's start) and its codes. */
function refusedEntries(error: unknown): { id: string; label: string; codes: string[] }[] {
  if (!isApiError(error) || (error.code !== 'model_not_usable' && error.code !== 'undo_model_unusable')) return [];
  const entries = (error.details as { entries?: unknown }).entries;
  if (!Array.isArray(entries)) return [];
  return (entries as RefusedEntry[]).map((e) => {
    const id = typeof e.config_id === 'string' ? e.config_id : '';
    return {
      id,
      label: typeof e.label === 'string' && e.label ? e.label : id.slice(0, 8),
      codes: Array.isArray(e.issue_codes) ? e.issue_codes.filter((c): c is string => typeof c === 'string') : [],
    };
  });
}

/** A write's error: the conflict message with a reload (the draft stays), or the error with the refused models. */
export function RoutingError({ error, onReload, reloading }: { error: unknown; onReload: () => void; reloading?: boolean }) {
  const { t } = useI18n();
  const labels = useRoutingLabels();
  if (!error) return null;
  if (isApiError(error) && error.code === 'version_conflict') {
    return (
      <div className="callout warn" role="alert">
        <AlertTriangle aria-hidden />
        <p className="grow">{t('eval.conflict')}</p>
        <button type="button" className="btn sm" onClick={onReload} disabled={reloading}><RefreshCw /> {t('eval.reload')}</button>
      </div>
    );
  }
  const refused = refusedEntries(error);
  return (
    <div className="stack-sm">
      <ErrorNotice error={error} />
      {refused.length > 0 && (
        <ul className="rt-refused" data-rt-refused>
          {refused.map((e) => <li key={e.id || e.label}>{t('routing.refused.entry', { label: e.label, codes: labels.codes(e.codes) })}</li>)}
        </ul>
      )}
    </div>
  );
}
