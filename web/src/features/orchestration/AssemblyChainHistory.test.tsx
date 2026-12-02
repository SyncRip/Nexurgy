// @vitest-environment jsdom
// AC04 (BHD1 WP01, C02 / C05; component level — the real-browser and download-sha checks are the integrator's): after a
// Continue whose drawings and delivery steps failed again, the chain card states what the current revision A2 has (from
// its asset ledger) and lists the earlier products AD1 and DL-7 apart, as history bound to A1, each delivery still
// downloadable; each revision of A2's tree is listed with its canonical STEP state (WP04 AC13-P5). The history is the
// result items that are not current (its one source, never a chain step's superseded value), so it stays when the Continue
// saved nothing at all (no result state, no ledger), when a step's current attempt holds a value of its own and when a
// step was retried more than once (fbr browser report, product finding 1). Fixture: the G2 state of the 2026-11-12 BHD1
// test (server/tests/fixtures/bhd1_fbr).
import { render } from '@testing-library/react';
import { createElement as h } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AiAssemblyChain, AiResultItem } from '../../api/assistant';
import type { ResultState } from '../../api/types';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { AssemblyChainView } from './AssemblyOps';

afterEach(() => vi.unstubAllGlobals());

const A1 = '00fc5d82-d7ca-4a65-a9c4-6ebe43109d0a';
const A2 = 'fb64df87-6312-4c99-b73f-e564258dfd32';
const AD1 = '7270b322-9428-4a7c-91f6-fa6f5f6afc1c';
const DL7 = 'b418a26e-cd8d-41a4-9c8f-ba416bbfb539';
const DL8 = '0d2b6f9a-0000-4000-8000-0000000000d8';
const lost = { code: 'control_unavailable', message: 'the server could not read its cancel state (TimeoutError)' };
const dl7 = { type: 'delivery', delivery_id: DL7, number: 'DL-7', assembly_revision_id: A1, completeness: 'partial', state: 'partial',
              check_status: 'failed', files: 40, missing: [], verification: {} };

const chain = {
  steps: [
    { node_id: 'assembly', node_type: 'assembly_from_spec', status: 'failed', attempt: 2, outputs_attempt: 2, value: null,
      error: { code: 'assembly_partial', message: 'partial assembly A2: 146 of 156 part instances installed' } },
    { node_id: 'drawings', node_type: 'assembly_drawing', status: 'failed', attempt: 2, outputs_attempt: 1, value: null, error: lost,
      superseded: { attempt: 1, assembly_revision_id: A1, value: { type: 'drawing_package', package_id: AD1, completeness: 'complete', pages: 8, files: 24 } } },
    { node_id: 'delivery', node_type: 'delivery_package', status: 'failed', attempt: 2, outputs_attempt: 1, value: null, error: lost,
      superseded: { attempt: 1, assembly_revision_id: A1, value: dl7 } },
  ],
  assumptions: [], questions: [], execution_policy: 'turbo', run_status: 'partial',
  // WP04 AC13-P5: the canonical STEP stage report the delivery step left for A2's tree
  assembly_step: { assembly_revision_id: A2, status: 'failed', revisions: [
    { assembly_revision_id: A2, number: 'BHD1-200', name: 'BHD1', rev_no: 2, state: 'not_exported' },
    { assembly_revision_id: 'sub-a', number: 'SUB-A', name: 'SUB-A', rev_no: 1, state: 'exported' },
    { assembly_revision_id: 'sub-b', number: 'SUB-B', name: 'SUB-B', rev_no: 1, state: 'failed',
      error: { code: 'step_writer_failed', message: 'the writer stopped on this revision' } },
  ] },
} as unknown as AiAssemblyChain;

/** A result item as ``assistant._result`` lists it (``current: false``: history). */
function item(label: string, assetType: string, rowId: string, attempt: number, current: boolean, bound = A1): AiResultItem {
  return {
    ref: { key: `asset_version:${rowId}`, kind: 'asset_version', project_id: 'p', object_id: `v-${rowId}`, title: `D07.00-3 ${assetType}`,
           version_label: label, source_path: `/assets/a-${rowId}?version=v-${rowId}` },
    asset_version_id: `v-${rowId}`, asset_id: `a-${rowId}`, asset_type: assetType, label, base: null, run_id: 'run', node_id: null,
    availability: 'ready', publish_state: 'draft', actions: ['view'], attempt, row_id: rowId, bound_revision_id: bound,
    bound_revision_label: bound === A1 ? 'A1' : 'A2', current,
  } as unknown as AiResultItem;
}

const g1 = [item('A1', 'assembly_model', A1, 1, false), item('AD1v1', 'assembly_drawing', AD1, 1, false), item('DL-7', 'delivery_manifest', DL7, 1, false)];
const items = [...g1, item('A2', 'assembly_model', A2, 2, true, A2)];

const state = {
  v: 1, subject: { type: 'assembly_revision', id: A2, label: 'A2' }, policy: 'turbo', status: 'generated_with_failures', stages: [],
  skipped: [], failures: [], summary: { lines: [], facts: null },
  asset_ledger: {
    v: 1, structure: 'saved', step: { state: 'missing' }, derived: [], drawings: [], delivery: { state: 'none' },
    revision: { id: A2, label: 'A2', coverage: { status: 'partial', target: 156, installed: 146, arranged_only: 7, without_geometry: 3 },
                checks: { 'assembly.interference': 'failed', 'assembly.placement_geometry': 'unknown' }, interference_count: 62 },
  },
} as unknown as ResultState;

type Props = { chain: AiAssemblyChain; items: AiResultItem[]; resultState: ResultState | null };

function card(lang: string, props: Props = { chain, items, resultState: state }) {
  vi.stubGlobal('localStorage', { getItem: () => lang, setItem: () => undefined });
  return render(h(MemoryRouter, null, h(I18nProvider, null, h(ToastProvider, null, h(AssemblyChainView, props)))));
}

const historyRows = (container: HTMLElement) =>
  [...container.querySelectorAll('[data-chain-history] [data-history-item]')].map((row) => row.textContent ?? '');

describe('AC04 current and history display', () => {
  it('states what A2 has now and keeps AD1 / DL-7 apart as history bound to A1 (zh)', () => {
    const { container } = card('zh');
    const current = container.querySelector('[data-chain-current]');
    const history = container.querySelector('[data-chain-history]');
    // AC04-P3: the current area says A2's structure is saved, its STEP is not exported, no package / delivery of A2
    expect(current?.textContent ?? '').toContain('A2');
    for (const text of ['结构已保存', 'STEP 未导出', '本修订图包：无', '本修订交付：无', '本地控制读取超时']) {
      expect(current?.textContent ?? '', text).toContain(text);
    }
    // AC13-P5: each revision of the saved tree with its STEP state, a failed export with its reason
    const revisions = [...(current?.querySelectorAll('[data-step-revision]') ?? [])].map((row) => row.textContent ?? '');
    expect(revisions).toEqual(['BHD1-200 A2 · 结构已保存，STEP 未导出', 'SUB-A A1 · 结构已保存，STEP 已导出',
      'SUB-B A1 · 结构已保存，STEP 导出失败 (the writer stopped on this revision)']);
    // AC04-P1: the current area holds neither AD1 nor DL-7; the history area lists both, bound to A1 (never the current A2)
    expect(current?.textContent).not.toMatch(/AD1|DL-7/);
    const rows = historyRows(container);
    expect(rows.find((r) => r.includes('AD1v1'))).toMatch(/绑定 A1.*第 1 次尝试/);
    expect(rows.find((r) => r.includes('DL-7'))).toMatch(/绑定 A1.*第 1 次尝试/);
    expect(rows.some((r) => r.startsWith('A2'))).toBe(false);
    // AC04-P2 (component part): the historical delivery keeps its download, each product its view link
    expect(history?.querySelector(`[data-history-item="${DL7}"] button`)?.textContent).toContain('下载');
    expect(history?.querySelector(`[data-history-item="${AD1}"] a`)?.getAttribute('href')).toBe(`/assets/a-${AD1}?version=v-${AD1}`);
    // negative: nothing claims a delivery of this round can be downloaded
    expect(container.textContent).not.toContain('本轮交付包可下载');
  });

  it('words the same layers in English', () => {
    const { container } = card('en');
    expect(container.querySelector('[data-chain-current]')?.textContent ?? '').toContain('STEP not exported');
    expect(container.querySelector('[data-chain-history]')?.textContent ?? '').toMatch(/DL-7.*bound to A1/);
  });

  it('keeps the G1 products as history when the Continue saved nothing (no result state, no ledger)', () => {
    const { container } = card('zh', { chain, items: g1, resultState: null });
    expect(container.querySelector('[data-chain-current]')).toBeNull();
    const rows = historyRows(container);
    expect(rows).toHaveLength(3);
    for (const name of ['A1', 'AD1v1', 'DL-7']) expect(rows.find((r) => r.startsWith(name))).toMatch(/绑定 A1.*第 1 次尝试/);
    expect(container.querySelector(`[data-history-item="${DL7}"] button`)?.textContent).toContain('下载');
  });

  it('lists every earlier product when the drawings step holds its own value and the delivery was retried twice (browser G2)', () => {
    // the drawings attempt recorded its root not_started value (no superseded value); the delivery step keeps DL-8 only
    const browser = { ...chain, steps: [
      chain.steps[0],
      { ...chain.steps[1], outputs_attempt: 2, superseded: undefined,
        value: { type: 'drawing_package', package_id: null, completeness: 'not_started', pages: 0, files: 0, error: lost } },
      { ...chain.steps[2], attempt: 3, outputs_attempt: 2,
        superseded: { attempt: 2, assembly_revision_id: A1, value: { ...dl7, delivery_id: DL8, number: 'DL-8', completeness: 'complete', state: 'complete' } } },
    ] } as unknown as AiAssemblyChain;
    const { container } = card('zh', { chain: browser, items: [...items, item('DL-8', 'delivery_manifest', DL8, 2, false)], resultState: state });
    const rows = historyRows(container);
    expect(rows).toHaveLength(4);
    for (const [name, attempt] of [['A1', 1], ['AD1v1', 1], ['DL-7', 1], ['DL-8', 2]] as const) {
      expect(rows.find((r) => r.startsWith(name)), name).toMatch(new RegExp(`绑定 A1.*第 ${attempt} 次尝试`));
    }
    for (const id of [DL7, DL8]) expect(container.querySelector(`[data-history-item="${id}"] button`)?.textContent).toContain('下载');
  });
});
