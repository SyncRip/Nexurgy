// B1 of task 11-27-ux-first-minutes: the chat's assembly card header over the part rows (partRows.ts) — "Parts n/N ·
// phase · updated s ago", or, once no server event changed the request for 60 s, "still <phase>, m min" — with the
// part list collapsible under it. It ticks on the server clock while the request runs (the line refreshes every second).
// Never a percentage.

import type { RunProgress } from '../../api/progress';
import { useI18n } from '../../i18n/I18nProvider';
import { PartList } from '../assistant/stage/PartList';
import { partRows, type PlannedPart } from '../assistant/stage/partRows';
import { useServerNow } from './useServerNow';
import './progress.css';

/** The quiet time after which the header says the request is still in its phase. */
export const QUIET_MS = 60_000;

export function PartHeader({ planned, progress, running, since = [] }: {
  planned: readonly PlannedPart[] | null;
  progress: RunProgress | null;
  /** The request works now (not terminal, not waiting for the person): the time parts tick. */
  running: boolean;
  /** Other server event times (the request activity's `since`, the operation's `updated_at`). */
  since?: readonly (string | null | undefined)[];
}) {
  const { t } = useI18n();
  const now = useServerNow(running);
  const view = partRows(planned, progress, now, since);
  if (!progress && !view.total) return null;
  const phase = t(`fm.parts.phase.${view.phase}`);
  const quiet = running && view.quietFor != null ? view.quietFor : null;
  const bits = [
    view.total ? t('fm.parts.count', { done: view.done, total: view.total }) : t('fm.parts.none'),
    quiet != null && quiet >= QUIET_MS ? t('fm.parts.quiet', { phase, m: Math.floor(quiet / 60_000) }) : phase,
    quiet != null && quiet < QUIET_MS ? t('fm.parts.updated', { s: Math.floor(quiet / 1000) }) : null,
  ].filter((b): b is string => !!b);
  return (
    <section className="part-head" data-phase={view.phase}>
      <p className="part-head-line small" aria-live="off">{bits.join(' · ')}</p>
      {view.total > 0 && (
        <details className="part-head-list">
          <summary className="small">{t('fm.parts.list', { n: view.total })}</summary>
          <PartList rows={view.rows} label={t('fm.parts.list', { n: view.total })} />
        </details>
      )}
    </section>
  );
}
