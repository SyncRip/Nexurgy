import { createElement as h, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { ModelRevision, ParentContractCheck, ParentContractNotice } from '../../api/types';
import { ToastProvider } from '../../components/ui/Toast';
import { DICTS, translate } from '../../i18n/core';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ParentContractChip, ParentRecheckBlock, ParentRecheckChip } from './ParentContract';
import { RevisionChecksPanel } from './RevisionChecks';

const render = (el: ReactElement) => renderToStaticMarkup(h(I18nProvider, null, h(ToastProvider, null, el)));

const notice = (over: Partial<ParentContractNotice> = {}): ParentContractNotice => ({
  parent_revision_id: 'p1', parent_rev_no: 1, parent_requirement_count: 3, parent_check_status: 'passed', requirement_count: 0,
  carried: 0, restated: 0, status: 'dropped', contract_from: [1], inherited: false, ...over,
});

// a thicker plate (manual save): the parent's envelope and both hole requirements no longer hold
const BURIED: ParentContractCheck = {
  schema: 'partroute.parent_contract_check/1', advisory: true, parent_revision_id: 'p1', parent_rev_no: 1, status: 'violations', mode: 'create',
  checked: ['R1', 'R2', 'R3'], superseded: [{ id: 'R1', by: 'R1', rule: 'envelope' }],
  violations: [
    { requirement_id: 'R2', kind: 'hole', label: 'Ø20 盲孔深 8', problems: ['R2 hole Ø20 at (0, 0, 15): the opening starts -0.01 mm along the axis'],
      ops: [{ id: 'F-02', fate: 'removed' }], may_be_intended: false, related: [] },
    { requirement_id: 'R3', kind: 'hole', label: '4 × Ø9 通孔', problems: ['R3 hole Ø9 #4 at (48, 28, 15): diameter measured 16.49 mm'],
      ops: [{ id: 'F-03', fate: 'kept' }], may_be_intended: true, related: ['R2'] },
  ],
  unexplained: ['unrequested recess: 4 vertical walls (960.0 mm² at X 38.00..58.00)'], other: [], not_evaluated: [],
  validator_version: 'partroute-conformance-2/ocp-7.9.3',
};

describe('a revision that left its parent\'s requirement list behind says so (review §4.3)', () => {
  it('shows the dropped / partial notice next to the "no requirement contract" chip, nothing when carried', () => {
    expect(render(h(ParentContractChip, { notice: notice() }))).toContain('Parent R1 requirements not carried (3)');
    const partial = render(h(ParentContractChip, { notice: notice({ status: 'partial', requirement_count: 1, carried: 0, restated: 1 }) }));
    expect(partial).toContain('Parent R1 requirements partly carried (1 of 3)');
    expect(partial).toContain('chip warn');
    expect(partial).toContain('Information only: nothing was blocked');
    expect(render(h(ParentContractChip, { notice: notice({ status: 'carried', carried: 3 }) }))).toBe('');
    expect(render(h(ParentContractChip, { notice: null }))).toBe('');
    // a stored list that could not be compared counts what has the same content only
    expect(render(h(ParentContractChip, { notice: notice({ status: 'partial', carried: 1, restated: null }) }))).toContain('(1 of 3)');
  });

  it('lists the parent requirements the new geometry no longer meets, as advice that blocked nothing', () => {
    const html = render(h(ParentRecheckBlock, { check: BURIED, label: 'R2' }));
    expect(html).toContain('Parent requirement recheck (advisory)');
    expect(html).toContain('2 parent requirement(s) no longer met on the new geometry');
    expect(html).toContain('F-02 removed');
    expect(html).toContain('F-03 unchanged');
    expect(html).toContain('may be intended: this revision states R2');
    expect(html).toContain('diameter measured 16.49 mm');
    expect(html).toContain('Geometry neither requirement list explains');
    expect(html).toContain('Restated by this revision, not rechecked: R1 → R1 (overall size)');
    expect(html).toContain('Advisory only: the change may be intended. Nothing was blocked');
    expect(render(h(ParentRecheckChip, { check: BURIED }))).toContain('Parent recheck: 2 no longer met');
    const met = render(h(ParentRecheckBlock, { check: { ...BURIED, status: 'met', violations: [], unexplained: [] }, label: 'R2' }));
    expect(met).toContain('Every parent requirement checked is still met on the new geometry');
    expect(render(h(ParentRecheckChip, { check: { ...BURIED, status: 'met' } }))).toBe('');
    expect(render(h(ParentRecheckBlock, { check: { ...BURIED, status: 'unknown', violations: [], error: 'RuntimeError: boom' }, label: 'R2' })))
      .toContain('The recheck did not complete: RuntimeError: boom');
    expect(render(h(ParentRecheckBlock, { check: undefined, label: 'R2' }))).toBe('');
  });

  it('shows both in the revision checks panel without changing the revision\'s own verdict', () => {
    const rev = {
      id: 'r2', part_id: 'p', rev_no: 2, label: 'R2', parent_id: 'p1', source: 'manual', status: 'ready', base: null, ops: [], build_key: null,
      kernel_version: null, metrics: {}, features: [], holes: [], detected_holes: [], warnings: [], step_sha: null, glb_sha: null, mesh_sha: null,
      mesh_only: false, editable: true, material: 'steel', request_text: null, ai_summary: null, requirements: null, check_status: null,
      checks: { parent_contract_check: BURIED }, parent_contract: notice(), note: '', source_revision_id: null, source_file_version_id: null,
      node_run_id: null,
    } as unknown as ModelRevision;
    const html = render(h(RevisionChecksPanel, { rev }));
    expect(html).toContain('No requirement contract');
    expect(html).toContain('Parent R1 requirements not carried (3)');
    expect(html).toContain('Parent requirement recheck (advisory)');
    expect(html).not.toContain('Geometry check: failed');
  });

  it('never says "0 no longer met" when only new geometry is unexplained (a hole added by hand)', () => {
    // the backend probe: a manual save of the AI plate that only adds a Ø6 through hole in empty space
    const added: ParentContractCheck = {
      ...BURIED, superseded: [], violations: [], other: [],
      unexplained: ['unrequested Ø6.00 hole: through, 1 instance(s) at (30, 0, 15)'],
    };
    const chip = render(h(ParentRecheckChip, { check: added }));
    expect(chip).toContain('Parent recheck: 1 unexplained');
    expect(chip).not.toContain('0 no longer met');
    const html = render(h(ParentRecheckBlock, { check: added, label: 'R2' }));
    expect(html).toContain('No checked parent requirement failed, but 1 piece(s) of geometry are explained by neither requirement list');
    expect(html).not.toContain('0 parent requirement');
    expect(html).toContain('unrequested Ø6.00 hole');
    // both kinds of finding: the chip counts each
    expect(render(h(ParentRecheckChip, { check: BURIED }))).toContain('Parent recheck: 2 no longer met · 1 unexplained');
    expect(render(h(ParentRecheckChip, { check: { ...added, unexplained: [], other: ['R4 hole Ø6: diameter measured 5.00 mm'] } })))
      .toContain('Parent recheck: 1 other problem(s)');
    expect(translate(DICTS.zh, 'cad.parent.recheckShort', { list: translate(DICTS.zh, 'cad.parent.count.unexplained', { n: 1 }) }))
      .toBe('父版本要求复检：1 处几何未说明');
    expect(translate(DICTS.zh, 'cad.parent.unexplainedOnly', { n: 1 })).toBe('没有父版本要求不再满足，但有 1 处几何两份要求清单都未说明');
  });

  it('says every parent requirement was restated instead of "could not be evaluated"', () => {
    const restated: ParentContractCheck = {
      ...BURIED, status: 'not_evaluated', mode: 'modify', checked: [], violations: [], unexplained: [], other: [],
      superseded: [{ id: 'R1', by: 'R1', rule: 'envelope' }], reason: 'every parent requirement is restated by this revision',
    };
    const html = render(h(ParentRecheckBlock, { check: restated, label: 'R3' }));
    expect(html).toContain('Every parent requirement is restated by this revision; nothing was left to recheck');
    expect(html).not.toContain('could not be evaluated');
    expect(translate(DICTS.zh, 'cad.parent.allRestated')).toBe('父版本要求均已由本版本重新声明，无需复检');
    // any other unevaluated recheck says why
    const other = render(h(ParentRecheckBlock, { check: { ...restated, checked: ['R2'], superseded: [], reason: 'no geometric requirement left to check' }, label: 'R3' }));
    expect(other).toContain('The parent requirements could not be evaluated on the new geometry');
    expect(other).toContain('no geometric requirement left to check');
  });

  it('maps the recheck\'s own numbering back to this revision\'s requirement ids', () => {
    const html = render(h(ParentRecheckBlock, { check: { ...BURIED, renumbered: { R4: 'R1', R5: 'R2' } }, label: 'R2' }));
    expect(html).toContain('Numbering in this recheck: R4 = this revision&#x27;s R1, R5 = this revision&#x27;s R2');
    expect(render(h(ParentRecheckBlock, { check: { ...BURIED, renumbered: {} }, label: 'R2' }))).not.toContain('Numbering in this recheck');
    expect(translate(DICTS.zh, 'cad.parent.renumbered', { list: translate(DICTS.zh, 'cad.parent.renumberedItem', { id: 'R4', own: 'R1' }) }))
      .toBe('本次复检的编号：R4 = 本版本 R1');
  });

  it('says where an inherited contract came from and which revision each broken requirement belongs to', () => {
    const chip = render(h(ParentContractChip, { notice: notice({ parent_rev_no: 3, inherited: true }) }));
    expect(chip).toContain('Requirements from R1 (inherited through parent R3) not carried (3)');
    const inherited: ParentContractCheck = {
      ...BURIED, parent_rev_no: 3, contract_from: [1, 2], inherited: true,
      superseded: [{ id: 'R3', by: 'R1', rule: 'envelope', source: { rev_no: 2, id: 'R1' } }],
      violations: BURIED.violations!.map((v) => ({ ...v, source: { rev_no: 1, id: v.requirement_id } })),
    };
    const html = render(h(ParentRecheckBlock, { check: inherited, label: 'R4' }));
    expect(html).toContain('The geometry of R4 checked against the requirements from R1, R2, inherited through parent R3');
    expect(html).toContain('Ø20 盲孔深 8<span class="faint"> · R2 of R1</span>');
    expect(html).toContain('Restated by this revision, not rechecked: R1 of R2 → R1 (overall size)');
    // the parent's own list as numbered there needs no source, and a record made before sources were kept has none
    const own = { ...BURIED, contract_from: [1], inherited: false, violations: inherited.violations };
    for (const check of [own, BURIED]) expect(render(h(ParentRecheckBlock, { check, label: 'R2' }))).not.toContain('R2 of R1');
    expect(translate(DICTS.zh, 'cad.parent.droppedVia', { from: 'R1', parent: 'R2', n: 3 })).toBe('未带入来自 R1（经父版本 R2 继承）的要求（3 项）');
    expect(translate(DICTS.zh, 'cad.parent.source', { rev: 'R1', id: 'R2' })).toBe('R1 的 R2');
  });

  it('tells the parent\'s own list from what it inherited, and names a later revision that may restate a requirement', () => {
    // an AI-modify parent R2: its own list plus what it inherited from R1
    const chip = render(h(ParentContractChip, { notice: notice({ parent_rev_no: 2, contract_from: [1, 2], inherited: true }) }));
    expect(chip).toContain('Requirements of parent R2 and those it inherited from R1 not carried (3)');
    expect(chip).not.toContain('through parent R2');
    const moved: ParentContractCheck = {
      ...BURIED, parent_rev_no: 3, contract_from: [1, 2, 3], inherited: true,
      violations: [{ ...BURIED.violations![0], requirement_id: 'R4', kind: 'pocket', label: '20 × 12 通槽', ops: [], may_be_intended: true,
        related: [], related_earlier: [{ rev_no: 3, id: 'R1' }], source: { rev_no: 2, id: 'R1' } }],
    };
    const html = render(h(ParentRecheckBlock, { check: moved, label: 'R4' }));
    expect(html).toContain('checked against the requirements of parent R3 and those it inherited from R1, R2 (check mode');
    expect(html).toContain('may be intended: a later revision states R1 of R3');
    expect(html).toContain('20 × 12 通槽<span class="faint"> · R1 of R2</span>');
    expect(translate(DICTS.zh, 'cad.parent.droppedWith', { parent: 'R2', from: 'R1', n: 3 })).toBe('未带入父版本 R2 的要求及其继承自 R1 的要求（3 项）');
    expect(translate(DICTS.zh, 'cad.parent.mayBeIntendedEarlier', { ids: 'R3 的 R1' })).toBe('可能是有意修改：之后的版本声明了 R3 的 R1');
    // an owed requirement that could not be read was not restated: the recheck says why it was not evaluated
    const unread: ParentContractCheck = {
      ...BURIED, status: 'not_evaluated', checked: [], violations: [], unexplained: [], other: [], not_evaluated: ['R1'],
      superseded: [{ id: 'R2', by: 'R1', rule: 'envelope' }], reason: '1 owed requirement(s) stored in an older shape could not be read',
    };
    const block = render(h(ParentRecheckBlock, { check: unread, label: 'R3' }));
    expect(block).not.toContain('Every parent requirement is restated');
    expect(block).toContain('stored in an older shape could not be read');
    expect(block).toContain('Not evaluated: R1');
  });

  it('has the same words in Chinese', () => {
    expect(translate(DICTS.zh, 'cad.parent.title')).toBe('父版本要求复检（参考）');
    expect(translate(DICTS.zh, 'cad.parent.violations', { n: 2 })).toBe('2 项在新几何上不再满足');
    expect(translate(DICTS.zh, 'cad.parent.dropped', { parent: 'R1', n: 3 })).toBe('未带入父版本 R1 的要求（3 项）');
    expect(translate(DICTS.zh, 'cad.parent.note')).toContain('没有阻止任何保存');
    expect(translate(DICTS.zh, 'cad.parent.mayBeIntended', { ids: 'R2' })).toBe('可能是有意修改：本版本声明了 R2');
  });

  it('counts what an AI change settled and names its own requirement by its own id (CAP-05)', () => {
    // every owed requirement kept, superseded or not applicable: carried, so no chip; one still open: partly carried
    expect(render(h(ParentContractChip, { notice: notice({ status: 'carried', carried: 0, restated: 0, dispositioned: 3 }) }))).toBe('');
    expect(render(h(ParentContractChip, { notice: notice({ status: 'partial', requirement_count: 1, dispositioned: 2 }) })))
      .toContain('partly carried (2 of 3)');
    const html = render(h(ParentRecheckBlock, { check: { ...BURIED, violations: [], unexplained: [], other: ['R4 loft: section area 4846.6 vs 5193.0 mm²'],
      other_sources: [{ rev_no: null, id: 'R1' }] }, label: 'R2' }));
    expect(html).toContain('R1 of this change: </span>R4 loft');
  });
});
