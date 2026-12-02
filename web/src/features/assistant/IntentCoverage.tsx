// The intent-coverage table under a request's final reply (CAP-01, A01-10): every product, component and constraint the
// person named (scope/1 `named`, in their own words), where it went, and its status — satisfied / not satisfied /
// waived (with the reason) / not checked — with the evidence that decided it. The server builds the rows when the
// request ends (services/intent_coverage.py, stored as the root turn's `result.intent_coverage`); this only shows them.

import type { AiOperation } from '../../api/assistant';
import { Chip, type Tone } from '../../components/ui/Badges';
import { useI18n } from '../../i18n/I18nProvider';
import { evidenceText } from '../cad/ResultState';
import { tk } from './common';

export type IntentCoverageStatus = 'satisfied' | 'not_satisfied' | 'waived' | 'not_checked';

export interface IntentCoverageRow {
  kind: 'product' | 'component' | 'constraint';
  quote: string;
  /** A component's name, a scope field (`structure`, `topology`, `scale`, `fidelity`, `names`, `reuse`,
   * `deliverables.<item>`) or `omitted`. */
  to: string;
  status: IntentCoverageStatus;
  /** `candidate_only` (AC01): nothing formal was delivered; the evidence lists the useful models kept. */
  basis: 'check' | 'result' | 'omitted' | 'nothing_delivered' | 'candidate_only' | 'no_check';
  reason: string;
  /** RC08-A07: params = the item as code + params (absent on rows stored before them: shown as written, labelled). */
  evidence: IntentCoverageEvidence[];
  /** BHD1 WP02 C06 / C07 (absent on older rows): one sub-condition per target the words were mapped to, each decided on
   * the request's current revision; the row is the worst of them. */
  conditions?: { target: string; status: IntentCoverageStatus; basis: string; evidence: IntentCoverageEvidence[] }[];
  /** C06: deliverable nouns of the quote no target carries (the AI kept the mapping after the review asked once). */
  needs_split?: string[];
}

type IntentCoverageEvidence = { check: string; status: string; message: string; params?: Record<string, unknown> };

const TONE: Record<IntentCoverageStatus, Tone> = { satisfied: 'ok', not_satisfied: 'err', waived: 'pending', not_checked: 'warn' };
/** The scope fields a row may go to, labelled as the scope card labels them (`scope.<field>`); any other `to` is a
 * component's name. */
const FIELDS = new Set(['structure', 'topology', 'scale', 'fidelity', 'names', 'reuse', 'omitted', 'coverage', 'placement',
  'checks.interference', 'checks.dof', 'checks.placement_geometry']);

/** The coverage rows of a request's root turn (null before the request ended or when nothing was named). */
export function intentCoverage(root: Pick<AiOperation, 'result'> | undefined): IntentCoverageRow[] | null {
  const rows = (root?.result as { intent_coverage?: unknown } | null | undefined)?.intent_coverage;
  return Array.isArray(rows) && rows.length ? (rows as IntentCoverageRow[]) : null;
}

export function IntentCoverage({ rows }: { rows: IntentCoverageRow[] }) {
  const { t } = useI18n();
  const target = (to: string) => to.startsWith('deliverables.') ? tk(t, `scope.item.${to.slice(13)}`, to)
    : FIELDS.has(to) ? tk(t, `scope.${to}`, to) : to;
  const evidence = (row: IntentCoverageRow) => [row.basis === 'omitted' ? row.reason || t('scope.coverage.basis.noReason')
    : row.basis === 'nothing_delivered' || row.basis === 'no_check' ? t(`scope.coverage.basis.${row.basis}`)
      : (row.conditions?.length ? row.conditions.flatMap((c) => c.evidence) : row.evidence).map((e) => evidenceText(t, e)).join(t('cad.scope.fieldSep')),
  ...(row.needs_split?.length ? [t('scope.coverage.needsSplit', { nouns: row.needs_split.join('、') })] : [])].join(t('cad.scope.fieldSep'));
  // C06: a compound requirement lists each sub-condition with its own status
  const where = (row: IntentCoverageRow) => (row.conditions?.length ?? 0) > 1 ? (
    <ul className="plain stack-sm">
      {row.conditions!.map((c) => (
        <li key={c.target} data-condition={c.target} data-condition-status={c.status}>
          {target(c.target)} <Chip tone={TONE[c.status] ?? 'pending'}>{t(`scope.coverage.status.${c.status}`)}</Chip>
        </li>
      ))}
    </ul>
  ) : target(row.to);
  return (
    <section className="as-coverage stack-sm" data-intent-coverage>
      <h4 className="faint small">{t('scope.coverage.title')}</h4>
      <div className="table-wrap" tabIndex={0} role="region" aria-label={t('scope.coverage.title')}>
        <table className="t dense">
          <thead>
            <tr>
              <th>{t('scope.coverage.colNamed')}</th>
              <th>{t('scope.coverage.colTo')}</th>
              <th>{t('scope.coverage.colStatus')}</th>
              <th>{t('scope.coverage.colEvidence')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i} data-coverage-status={row.status}>
                <td><span className="faint small">{t(`scope.coverage.kind.${row.kind}`)}</span> {row.quote}</td>
                <td className="small">{where(row)}</td>
                <td><Chip tone={TONE[row.status] ?? 'pending'}>{t(`scope.coverage.status.${row.status}`)}</Chip></td>
                <td className="small">{evidence(row)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
