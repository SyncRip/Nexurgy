// @vitest-environment jsdom
// BHD1 WP05 AC19 (C21): the checks tab of a saved revision lets a person review what its checks measured, item by item —
// every interference pair visible, the motion objects paged to the end, one disposition / approval recorded per
// submission with its basis, a changed revision (409) and an object that cannot be approved (422) said so, and the
// arranged-only instances with their cause and recovery. Shapes follow GET/POST /assembly-revisions/{id}/engineering-review.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssemblyRevision } from '../../api/assemblies';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import { ChecksTab } from './ChecksTab';

const api = vi.hoisted(() => ({ sheet: vi.fn(), submit: vi.fn() }));
vi.mock('../../api/assemblies', async (original) => ({
  ...await original<typeof import('../../api/assemblies')>(), getEngineeringWorksheet: api.sheet, submitEngineeringReview: api.submit,
}));
vi.mock('./AssumptionsPanel', () => ({ AssemblyAssumptionsPanel: () => null }));

const PAIRS = 62; // A2 (2026-11-12): 62 measured interferences, 104 motion objects awaiting approval
const OBJECTS = 104;
const pair = (i: number) => ({ key: `I-${i}a | I-${i}b`, a: { path: [`I-${i}a`], names: [`plate ${i}`] }, b: { path: [`I-${i}b`], names: [`bolt ${i}`] },
  volume_mm3: 17.09, level: '', decision: null });
const object = (i: number) => ({ instance: `S-${i}`, names: [`washer ${i}`], level: '', positioning: 'under_constrained',
  free: [{ motion: 'rotate', axis: [0, 0, 1] }], decision: null });

function sheet(offset = 0) {
  return {
    assembly_revision_id: 'rev', fingerprint: 'f', current: true, measured_fingerprint: 'f', reviews: 0, dispositions: ['false_positive', 'intended_fit', 'real_conflict'],
    interference: { status: 'failed', count: PAIRS, listed: PAIRS, pairs: { total: PAIRS, offset, limit: 100, items: offset ? [] : Array.from({ length: PAIRS }, (_, i) => pair(i)) } },
    contacts: { count: 139, listed: [] },
    motion: { levels: [{ path: '', status: 'passed', counts: { under_constrained: 30, auto_placed: 6 } }, { path: 'I-0007', status: 'passed', counts: { under_constrained: 74 } }],
      objects: { total: OBJECTS, offset, limit: 100, items: Array.from({ length: Math.min(100, OBJECTS - offset) }, (_, i) => object(offset + i)) } },
    placement: { status: 'failed', binding: 'saved_revision', fingerprint: 'f', findings: [] },
    arranged: [{ instance: 'I-55', definition: 'D-38', cause: 'host_part_missing', recovery: 'wait_for_definition', depends_on: ['D-27'] },
      { instance: 'I-69', definition: 'D-43', cause: 'quantity_exceeds_positions', recovery: 'needs_decision',
        question: { id: 'placement:D-43', kind: 'replace_existing', name: 'M12×30', replaces: ['I-109', 'I-110'], replaces_names: ['M12×25'], text: '' } }],
    engineering: { verdict: 'fail', open: ['not_installed', 'undispositioned_conflicts'] },
  };
}

const rev = {
  id: 'rev', assembly_id: 'asm', rev_no: 2, label: 'A2', execution_policy: 'turbo', status: 'ready', check_status: 'failed', check_history: {},
  verification: null, notes: [], solve: {}, checks: {
    'assembly.interference': { check: 'assembly.interference', status: 'failed', interference_count: PAIRS, contact_count: 139,
      interferences: Array.from({ length: PAIRS }, (_, i) => ({ ...pair(i), volume_mm3: 17.09 })) },
  },
} as unknown as AssemblyRevision;

function show() {
  vi.stubGlobal('localStorage', { getItem: () => 'en', setItem: () => {}, removeItem: () => {} });
  return render(<I18nProvider><ChecksTab rev={rev} projectId="project" canRun onUpdated={() => {}} /></I18nProvider>);
}

beforeEach(() => {
  vi.resetAllMocks();
  api.sheet.mockImplementation(async (_rid: string, page: { offset?: number } = {}) => sheet(page.offset ?? 0));
  api.submit.mockResolvedValue(rev);
});
afterEach(() => vi.unstubAllGlobals());

describe('engineering review on the checks tab (AC19)', () => {
  it('lists every measured pair and pages the motion objects to the end', async () => {
    show();
    const pairs = await screen.findByRole('list', { name: `Interference pairs (${PAIRS})` }).catch(() => null);
    expect(pairs, 'AC19-P1').not.toBeNull();
    expect(within(pairs!).getAllByRole('listitem')).toHaveLength(PAIRS);
    expect(screen.getByText('139 contacts measured (touching, no overlap: nothing to decide)')).toBeTruthy();
    const objects = screen.getByRole('list', { name: `Motion objects awaiting approval (${OBJECTS})` });
    expect(within(objects).getAllByRole('listitem'), 'AC19-P2').toHaveLength(100);
    expect(screen.getByText('root: 30 · I-0007: 74'), 'AC19-P2').toBeTruthy(); // the levels add up to the 104 listed
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => expect(api.sheet).toHaveBeenLastCalledWith('rev', { offset: 100, limit: 100 }, expect.anything()));
    await waitFor(() => expect(within(screen.getByRole('list', { name: `Motion objects awaiting approval (${OBJECTS})` })).getAllByRole('listitem')).toHaveLength(4));
    expect(screen.getByText('I-55').closest('li')?.textContent).toContain('waits for D-27');
    expect(screen.getByText(/do the M12×30 replace the existing I-109, I-110/)).toBeTruthy();
  });

  it('records one disposition with its basis and says when the revision changed or an object cannot be approved', async () => {
    show();
    const pairs = await screen.findByRole('list', { name: `Interference pairs (${PAIRS})` }).catch(() => null);
    expect(pairs, 'AC19-P3').not.toBeNull();
    const row = within(pairs!).getAllByRole('listitem')[0];
    const record = within(row).getByRole('button', { name: 'Record' }) as HTMLButtonElement;
    expect(record.disabled).toBe(true); // a fit or a false positive needs its basis
    fireEvent.change(within(row).getByRole('textbox', { name: 'Basis' }), { target: { value: 'press fit of the plate' } });
    fireEvent.click(record);
    await waitFor(() => expect(api.submit).toHaveBeenCalledWith('rev', {
      dispositions: [{ a: ['I-0a'], b: ['I-0b'], disposition: 'intended_fit', basis: 'press fit of the plate' }] }));
    await waitFor(() => expect(api.sheet).toHaveBeenCalledTimes(2)); // reloaded from the record, never kept only on the page

    api.submit.mockRejectedValueOnce(new ApiError(409, 'checks_stale', 'stale'));
    fireEvent.click(within(within(pairs!).getAllByRole('listitem')[1]).getByRole('combobox', { name: 'Disposition' }));
    fireEvent.change(within(within(pairs!).getAllByRole('listitem')[1]).getByRole('combobox', { name: 'Disposition' }), { target: { value: 'real_conflict' } });
    fireEvent.click(within(within(pairs!).getAllByRole('listitem')[1]).getByRole('button', { name: 'Record' }));
    expect((await screen.findByRole('alert')).textContent, 'AC19-P4').toContain('run the checks again');

    const objects = screen.getByRole('list', { name: `Motion objects awaiting approval (${OBJECTS})` });
    const arranged = screen.getByText('I-55').closest('li')!; // only arranged: listed with its cause, never approvable
    expect(within(arranged).queryByRole('button', { name: 'Approve' }), 'AC19-P6').toBeNull();
    expect(screen.getByText('Engineering verdict: fail'), 'AC19-P6').toBeTruthy();
    api.submit.mockRejectedValueOnce(new ApiError(422, 'invalid_engineering_review', 'refused', { errors: [{ code: 'not_approvable' }] }));
    const second = within(objects).getAllByRole('listitem')[0];
    fireEvent.change(within(second).getByRole('textbox', { name: 'Basis' }), { target: { value: 'turns in its bearing' } });
    fireEvent.click(within(second).getByRole('button', { name: 'Approve' }));
    await waitFor(() => expect(screen.getAllByRole('alert').map((a) => a.textContent).join(' '), 'AC19-P5').toContain('not_approvable'));
  });
});
