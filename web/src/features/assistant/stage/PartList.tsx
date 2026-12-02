// B1 of task 11-27-ux-first-minutes: the part rows of an assembly request (partRows.ts) as a list — name × count, the
// state as icon + text, the time so far while modelling, a failed row's reason in words. It renders on the stage and in
// the chat card's header, so it imports no three.js (the stage is the lazy chunk). A selectable row (a built / reused
// part, when `onSelect` is given) is a button; the others are text.

import { CheckCircle2, CircleDashed, CircleHelp, Clock, Hammer, MinusCircle, Recycle, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { Chip, type Tone } from '../../../components/ui/Badges';
import { useI18n, type TFunction } from '../../../i18n/I18nProvider';
import { failureLabel, translated } from '../../progress/labels';
import { formatDuration } from '../../workflow/model';
import type { PartRow, PartRowState } from './partRows';
import './stage.css';

const TONE: Record<PartRowState, Tone> = {
  planned: 'pending', queued: 'pending', modelling: 'accent', built: 'ok', reused: 'ok', failed: 'err', not_started: 'warn', unknown: 'stale',
};
const ICON: Record<PartRowState, ReactNode> = {
  planned: <CircleDashed aria-hidden />, queued: <Clock aria-hidden />, modelling: <Hammer aria-hidden />, built: <CheckCircle2 aria-hidden />,
  reused: <Recycle aria-hidden />, failed: <XCircle aria-hidden />, not_started: <MinusCircle aria-hidden />, unknown: <CircleHelp aria-hidden />,
};

/** A failed row's reason in the person's language: its error (failure class, code), else its unit status in words. */
export function partReason(t: TFunction, row: PartRow): string | null {
  if (row.state !== 'failed') return null;
  return row.error ? failureLabel(t, row.error) : translated(t, `prog.unit.${row.status ?? ''}`, row.status ?? '');
}

/** The extra line of a row: the time so far while modelling, a failed row's reason. */
function rowMeta(t: TFunction, row: PartRow): string | null {
  if (row.state === 'modelling' && row.elapsedS != null) return t('fm.parts.elapsed', { d: formatDuration(row.elapsedS * 1000) });
  return partReason(t, row);
}

export function PartList({ rows, selected = null, onSelect, label, className = '' }: {
  rows: readonly PartRow[];
  /** The revision shown (its row reads pressed). */
  selected?: string | null;
  onSelect?: (row: PartRow) => void;
  label?: string;
  className?: string;
}) {
  const { t } = useI18n();
  return (
    <ul className={`pl ${className}`} aria-label={label}>
      {rows.map((row) => {
        const name = <>{row.name}{row.count != null && <>{' '}<span className="faint pl-count">×{row.count}</span></>}</>;
        const meta = rowMeta(t, row);
        const can = !!onSelect && !!row.revisionId;
        return (
          <li key={row.key} className={`pl-row pl-${row.state}`} data-part-key={row.key} data-state={row.state}>
            {can ? (
              <button type="button" className={`pl-name pl-open${selected === row.revisionId ? ' on' : ''}`} aria-pressed={selected === row.revisionId}
                title={t('ms.parts.open', { name: row.name })} onClick={() => onSelect!(row)}>{name}</button>
            ) : <span className="pl-name">{name}</span>}
            <Chip tone={TONE[row.state]} icon={ICON[row.state]} className="pl-state">{t(`fm.parts.state.${row.state}`)}</Chip>
            {meta && <span className={`pl-meta small ${row.state === 'failed' ? 'err-text' : 'faint'}`}>{meta}</span>}
          </li>
        );
      })}
    </ul>
  );
}
