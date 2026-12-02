import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ModifyReportPanel, type ModifyReport } from './ModifyReportPanel';

const render = (report: unknown) => renderToStaticMarkup(h(I18nProvider, null, h(ModifyReportPanel, { report })));

// a thicker plate (an AI change): its own envelope passed, the parent's two hole requirements no longer hold
const BURIED: ModifyReport = {
  schema: 'partroute.modify_report/1', status: 'failed',
  reasons: ['R2 (hole, Ø20 盲孔深 8, stated in R1) no longer holds: R2 hole Ø20: the opening starts inside the material'],
  requested_changes: {
    ops: { removed: [], changed: ['F-01'], added: [] },
    requirements: [{ requirement_id: 'R1', kind: 'envelope', label: '钢板 120 × 80 × 30', status: 'passed' }],
    restated: [{ id: 'R1', by: 'R1', source: { rev_no: 1, id: 'R1' } }],
  },
  kept: [
    { requirement_id: 'R4', source: { rev_no: 1, id: 'R4' }, kind: 'pocket', status: 'passed', affected: false },
    { requirement_id: 'R2', source: { rev_no: 1, id: 'R2' }, kind: 'hole', label: 'Ø20 盲孔深 8', status: 'failed', affected: true,
      problems: ['R2 hole Ø20: the opening starts inside the material'], may_be_intended: false },
  ],
  unexplained: [], recheck: { status: 'violations' },
};

describe('the modify report panel (RD-S10)', () => {
  it('separates requested changes, kept requirements with their verdict and unexplained differences', () => {
    const html = render(BURIED);
    expect(html).toContain('Change check');
    expect(html).toContain('Failed: a current requirement no longer holds');
    expect(html).toContain('<details class="as-modify-report" open=""');  // a failure is never collapsed
    expect(html).toContain('Changed F-01');
    expect(html).toContain('R1 of R1 restated as R1');
    const kept = html.slice(html.indexOf('data-part="kept"'), html.indexOf('data-part="unexplained"'));
    expect(kept.indexOf('R2 of R1 · hole')).toBeGreaterThan(-1);  // named by the revision and list it came from
    expect(kept.indexOf('R2 of R1 · hole')).toBeLessThan(kept.indexOf('R4 of R1 · pocket'));  // the ones the change touched first
    expect(kept).toContain('touched by this change');
    expect(kept).toContain('the opening starts inside the material');
    expect(kept).toContain('chip err');
    expect(kept).toContain('chip ok');
    expect(html.slice(html.indexOf('data-part="unexplained"'))).toContain('None');
  });

  it('keeps a passed change folded, says when nothing was owed, and ignores anything that is not a report', () => {
    const passed = render({ ...BURIED, status: 'passed', reasons: [], kept: [], recheck: null });
    expect(passed).toContain('<details class="as-modify-report" data-status="passed">');
    expect(passed).not.toContain('open=""');
    expect(passed).toContain('The previous version owes no checked requirement.');
    const review = render({ ...BURIED, status: 'needs_review', unexplained: ['unrequested recess: 4 vertical walls'] });
    expect(review).toContain('Needs review');
    expect(review).toContain('unrequested recess');
    for (const other of [undefined, null, {}, { status: 'passed' }, 'x']) expect(render(other)).toBe('');
  });

  it('shows the change contract, every parent requirement with its disposition and three groups named by their source', () => {
    // CAP-05: R1 owed an envelope (kept) and a loft (superseded by this change's R1); an inherited R3 of R1 is renumbered
    // R4 in the recheck and must still read as R3 of R1, this change's own requirement as "of this change"
    const report: ModifyReport = {
      ...BURIED, status: 'needs_review', reasons: ['1 difference(s) no requirement explains'],
      contract: { base: { rev_no: 1 }, change: { ops: { removed: [], changed: ['F-01'], added: [] }, follows: ['F-03'], requirements: ['R1'] },
        keep: { ops: ['F-02'], measures: ['extents', 'placement', 'material'] } },
      dispositions: [
        { requirement_id: 'R1', source: { rev_no: 1, id: 'R1' }, kind: 'envelope', disposition: 'kept' },
        { requirement_id: 'R2', source: { rev_no: 1, id: 'R2' }, kind: 'loft', label: 'hull', disposition: 'superseded', by: 'R1' },
        { requirement_id: 'R4', source: { rev_no: 1, id: 'R3' }, kind: 'hole', disposition: 'open', status: 'not_evaluated' },
      ],
      differences: {
        expected: [{ item: 'op', id: 'F-01', fate: 'changed' }, { item: 'requirement', source: { rev_no: null, id: 'R1' }, kind: 'loft', status: 'passed' },
          { item: 'requirement', source: { rev_no: 1, id: 'R2' }, kind: 'loft', by: 'R1' }],
        unexpected: [{ item: 'requirement', source: { rev_no: null, id: 'R1' }, detail: 'section area 4846.6 vs 5193.0 mm²' },
          { item: 'measure', measure: 'extents', status: 'changed', detail: 'overall size 100 → 110 mm' }],
        unchecked: [{ item: 'requirement', source: { rev_no: 1, id: 'R3' }, kind: 'hole', status: 'not_evaluated' }],
      },
    };
    const html = render(report);
    const part = (name: string, next: string) => html.slice(html.indexOf(`data-part="${name}"`), next ? html.indexOf(`data-part="${next}"`) : undefined);
    expect(part('contract', 'dispositions')).toContain('Base: R1');
    expect(part('contract', 'dispositions')).toContain('follow the change: F-03');
    expect(part('contract', 'dispositions')).toContain('features F-02 untouched · Overall size · Position · Material');
    expect(part('contract', 'dispositions')).toContain('Supersedes: R2 of R1 → R1 of this change');
    expect(part('contract', 'dispositions')).toContain('Uncertain: R3 of R1');
    const settled = part('dispositions', 'expected');
    expect(settled).toContain('Parent requirements: 2 of 3 settled');
    expect(settled).toContain('R3 of R1 · hole');
    expect(settled).not.toContain('R4');  // the recheck's number never stands for the parent's requirement
    expect(part('expected', 'unexpected')).toContain('by R1 of this change');
    expect(part('unexpected', 'unchecked')).toContain('R1 of this change');
    expect(part('unexpected', 'unchecked')).toContain('Overall size: overall size 100 → 110 mm');
    expect(part('unchecked', '')).toContain('R3 of R1 · hole');
    expect(html).not.toContain('data-part="kept"');
  });

  it('shows the contract frozen before the build, its later version and the rows not bound to it (RC-03)', () => {
    const html = render({
      ...BURIED, status: 'needs_review', reasons: ['change contract item outline was not checked'],
      contract: { base: { rev_no: 1 }, version: 2, sha256: 'abcdef0123456789', frozen_at: '2026-11-07T10:00:00+00:00',
        expected_head: { rev_no: 2 }, prev_sha256: '0123456789abcdef', diff: [{ field: 'superseded' }], reason: { repair: 'check' },
        change: { ops: { removed: [], changed: ['F-01'], added: [] }, follows: [], requirements: ['R1'] },
        keep: { ops: [], measures: ['features'], requirements: [{ item: 'R2', source: { rev_no: 1, id: 'R2' }, kind: 'hole' }] },
        unknown: [{ item: 'R3', source: { rev_no: 1, id: 'R3' }, kind: 'material', reason: 'not_geometric' }] },
      differences: { expected: [], unexpected: [],
        unchecked: [{ item: 'contract', source: null, id: 'outline', detail: 'change contract item outline was not checked' }] },
    } satisfies ModifyReport);
    const contract = html.slice(html.indexOf('data-part="contract"'), html.indexOf('data-part="expected"'));
    expect(contract).toContain('Contract v2 (abcdef012345), frozen before the build at');
    expect(contract).toContain('expects the head R2');
    expect(contract).toContain('Replaces version 0123456789ab: superseded changed after the check repair');
    expect(contract).toContain('Keeps: R2 of R1 · Round bores');
    expect(contract).toContain('Cannot judge: R3 of R1');
    expect(html.slice(html.indexOf('data-part="unchecked"'))).toContain('Change contract: change contract item outline was not checked');
  });
});
