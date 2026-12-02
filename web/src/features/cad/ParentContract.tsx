// A saved revision and the requirement contract its parent owes (the parent's own passed list and what it inherited
// from earlier revisions): whether it carried that contract (a chip next to the geometry check) and the advisory
// recheck of its geometry against it, made when it was saved. Information only: neither is a verdict of the revision,
// and nothing here blocks, re-judges or changes what the revision is checked against.

import { AlertTriangle, CheckCircle2, CircleDashed, GitBranch } from 'lucide-react';
import type { ParentContractCheck, ParentContractNotice, ParentContractSource } from '../../api/types';
import { Chip } from '../../components/ui/Badges';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { dyn } from './Verdicts';
import './cad.css';

/** Whether the revision left (some of) the contract its parent owes behind. */
export function parentContractDropped(notice: ParentContractNotice | null | undefined): boolean {
  return notice?.status === 'dropped' || notice?.status === 'partial';
}

/** "R1, R2": the revisions a contract comes from. */
function revLabels(revNos: number[] | undefined): string {
  return (revNos ?? []).map((n) => `R${n}`).join(', ');
}

/** For a contract with requirements from before the parent: those revisions ("R1, R2") and whether the parent's own
 * list is part of it too (an AI parent); null when it is the parent's own list (or a record from before inheritance). */
function inheritedFrom(contractFrom: number[] | undefined, parentRevNo: number, inherited: boolean | undefined) {
  if (!inherited) return null;
  const from = contractFrom ?? [];
  return { from: revLabels(from.filter((n) => n !== parentRevNo)), withParent: from.includes(parentRevNo) };
}

/** "R2 of R1" for an owed requirement whose recheck id does not say where it came from (inherited from a revision
 * before the parent, or numbered differently in the recheck); null otherwise and on records that kept no source. */
function sourceOf(t: TFunction, check: ParentContractCheck, id: string, source: ParentContractSource | undefined): string | null {
  if (!source || (!check.inherited && source.id === id)) return null;
  return t('cad.parent.source', { id: source.id, rev: `R${source.rev_no}` });
}

/** "Parent R1 requirements not carried (3)" / "… partly carried (1 of 3)"; for an inherited contract "Requirements
 * from R1 (inherited through parent R2) …", or "Requirements of parent R2 and those it inherited from R1 …" when the
 * parent's own list is part of it; nothing when the contract was carried or absent. */
export function ParentContractChip({ notice }: { notice: ParentContractNotice | null | undefined }) {
  const { t } = useI18n();
  if (!notice || !parentContractDropped(notice)) return null;
  const via = inheritedFrom(notice.contract_from, notice.parent_rev_no, notice.inherited);
  // an AI change counts every owed requirement it settled (kept after its recheck, superseded, not applicable)
  const vars = { parent: `R${notice.parent_rev_no}`, from: via?.from ?? '', n: notice.parent_requirement_count,
    kept: notice.dispositioned ?? notice.carried + (notice.restated ?? 0) };
  const text =
    notice.status === 'dropped'
      ? t(!via ? 'cad.parent.dropped' : via.withParent ? 'cad.parent.droppedWith' : 'cad.parent.droppedVia', vars)
      : t(!via ? 'cad.parent.partial' : via.withParent ? 'cad.parent.partialWith' : 'cad.parent.partialVia', vars);
  return (
    <Chip tone="warn" icon={<GitBranch aria-hidden />} title={t('cad.parent.hint')}>
      {text}
    </Chip>
  );
}

/** What a `violations` recheck found: broken parent requirements, geometry neither list explains (status is
 * `violations` with none broken when only that is found, e.g. a hole added by hand) and other failed items. */
function findings(check: ParentContractCheck) {
  return { broken: check.violations?.length ?? 0, unexplained: check.unexplained?.length ?? 0, other: check.other?.length ?? 0 };
}

/** Every parent requirement was restated by this revision, so nothing of the parent's list was left to recheck (none
 * left unevaluated either, e.g. one stored in a shape that could not be read). */
export function parentAllRestated(check: ParentContractCheck): boolean {
  return check.status === 'not_evaluated' && !check.checked?.length && !!check.superseded?.length && !check.violations?.length &&
    !check.not_evaluated?.length;
}

/** Short chip of an advisory recheck with findings ("2 no longer met · 1 unexplained"; nothing otherwise). */
export function ParentRecheckChip({ check }: { check: ParentContractCheck | null | undefined }) {
  const { t } = useI18n();
  if (check?.status !== 'violations') return null;
  const f = findings(check);
  const parts = [
    f.broken > 0 && t('cad.parent.count.violations', { n: f.broken }),
    f.unexplained > 0 && t('cad.parent.count.unexplained', { n: f.unexplained }),
    f.other > 0 && t('cad.parent.count.other', { n: f.other }),
  ].filter((x): x is string => !!x);
  return (
    <Chip tone="warn" icon={<AlertTriangle aria-hidden />} title={t('cad.parent.note')}>
      {t('cad.parent.recheckShort', { list: parts.length ? parts.join(' · ') : t('cad.parent.count.violations', { n: 0 }) })}
    </Chip>
  );
}

/** "父版本要求复检（参考）": what the contract the parent owes says about the new geometry, item by item, each broken
 * requirement named with the revision it came from when that is not the parent's own list as numbered. */
export function ParentRecheckBlock({ check, label }: { check: ParentContractCheck | null | undefined; label: string }) {
  const { t } = useI18n();
  if (!check) return null;
  const parent = `R${check.parent_rev_no}`;
  const via = inheritedFrom(check.contract_from, check.parent_rev_no, check.inherited);
  const mode = check.mode ? dyn(t, `cad.scope.mode.${check.mode}`, check.mode) : '—';
  const violations = check.violations ?? [];
  const superseded = check.superseded ?? [];
  const renumbered = Object.entries(check.renumbered ?? {});
  const f = findings(check);
  const restated = parentAllRestated(check);
  const tone = check.status === 'met' ? 'ok' : check.status === 'violations' ? 'warn' : 'pending';
  const headline =
    check.status === 'violations'
      ? f.broken > 0 || (!f.unexplained && !f.other)
        ? t('cad.parent.violations', { n: f.broken })
        : f.unexplained > 0
          ? t('cad.parent.unexplainedOnly', { n: f.unexplained })
          : t('cad.parent.otherOnly', { n: f.other })
      : check.status === 'met'
        ? t('cad.parent.met')
        : check.status === 'unknown'
          ? t('cad.parent.unknown', { error: check.error ?? '' })
          : restated
            ? t('cad.parent.allRestated')
            : t('cad.parent.not_evaluated');
  return (
    <div className="cad-block" data-parent-recheck={check.status}>
      <div className="cad-block-h">
        <GitBranch aria-hidden /> {t('cad.parent.title')}
      </div>
      <p className="faint small">
        {t(!via ? 'cad.parent.sub' : via.withParent ? 'cad.parent.subWith' : 'cad.parent.subVia', { rev: label, from: via?.from ?? '', parent, mode })}
      </p>
      <div className={`cad-item ${tone}`}>
        {tone === 'ok' ? <CheckCircle2 aria-hidden /> : tone === 'warn' ? <AlertTriangle aria-hidden /> : <CircleDashed aria-hidden />}
        <span className="strong">{headline}</span>
      </div>
      {check.status === 'not_evaluated' && !restated && check.reason && <p className="faint small">{check.reason}</p>}
      {violations.length > 0 && (
        <ul className="cad-list small">
          {violations.map((v) => {
            const from = sourceOf(t, check, v.requirement_id, v.source);
            // what might restate it: this revision's own requirements, or ones a revision since its source stated
            const hints = [
              v.related.length > 0 && t('cad.parent.mayBeIntended', { ids: v.related.join(', ') }),
              !!v.related_earlier?.length &&
                t('cad.parent.mayBeIntendedEarlier', {
                  ids: v.related_earlier.map((s) => t('cad.parent.source', { id: s.id, rev: `R${s.rev_no}` })).join(', '),
                }),
            ].filter((x): x is string => !!x);
            return (
              <li key={v.requirement_id}>
                <span className="mono strong">{v.requirement_id}</span> {dyn(t, `cad.kind.${v.kind}`, v.kind)} · {v.label}
                {from && <span className="faint"> · {from}</span>}
                {v.ops.length > 0 && <span className="faint"> · {v.ops.map((o) => t(`cad.parent.op.${o.fate}`, { op: o.id })).join(', ')}</span>}
                {v.may_be_intended && hints.length > 0 && (
                  <>
                    {' '}
                    <Chip tone="pending" className="sm">
                      {hints.join('; ')}
                    </Chip>
                  </>
                )}
                {v.problems.length > 0 && <span className="cad-quote">{v.problems.slice(0, 3).join('; ')}</span>}
              </li>
            );
          })}
        </ul>
      )}
      {!!check.unexplained?.length && (
        <div className="small">
          <div className="cad-sub">{t('cad.parent.unexplained')}</div>
          <ul className="cad-list">
            {check.unexplained.map((u, i) => (
              <li key={i}>{u}</li>
            ))}
          </ul>
        </div>
      )}
      {!!check.other?.length && (
        <div className="small">
          <div className="cad-sub">{t('cad.parent.other')}</div>
          <ul className="cad-list">
            {check.other.map((u, i) => {
              // a failed item of this revision's own requirement names it as numbered in its own list, never the id
              // it was renumbered to in the recheck (which reads like a requirement of the parent)
              const own = check.other_sources?.[i];
              return <li key={i}>{own && <span className="mono strong">{t('modrep.thisChange', { id: own.id })}: </span>}{u}</li>;
            })}
          </ul>
        </div>
      )}
      {!!check.not_evaluated?.length && <p className="faint small">{t('cad.parent.notEvaluatedIds', { ids: check.not_evaluated.join(', ') })}</p>}
      {superseded.length > 0 && (
        <p className="faint small">
          {t('cad.parent.superseded', {
            list: superseded
              .map((s) => {
                const id = sourceOf(t, check, s.id, s.source) ?? s.id;
                return dyn(t, `cad.parent.rule.${s.rule}`, `${id} → ${s.by}`, { id, by: s.by, op: s.op ?? '' });
              })
              .join(', '),
          })}
        </p>
      )}
      {renumbered.length > 0 && (
        <p className="faint small">
          {t('cad.parent.renumbered', { list: renumbered.map(([id, own]) => t('cad.parent.renumberedItem', { id, own })).join(', ') })}
        </p>
      )}
      <p className="small">{t('cad.parent.note')}</p>
      {check.validator_version && <p className="faint small mono">{t('cad.sum.validator', { v: check.validator_version })}</p>}
    </div>
  );
}
