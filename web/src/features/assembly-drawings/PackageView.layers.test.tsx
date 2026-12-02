// @vitest-environment jsdom
// AC07 (C08): a package shows its verification as four separate layers — its own drawing checks, the execution
// policy, the upstream assembly revision and human acceptance — never "Turbo skipped the checks" beside a passed check.
import { render, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AssemblyDrawingPackage, CheckRecord, PackageVerification } from '../../api/assemblyDrawings';
import { ToastProvider } from '../../components/ui/Toast';
import { I18nProvider } from '../../i18n/I18nProvider';
import { PackageView } from './PackageView';

const api = vi.hoisted(() => ({ pkg: null as unknown }));
vi.mock('../../api/assemblyDrawings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/assemblyDrawings')>()),
  getAssemblyDrawing: async () => api.pkg,
}));

const passed: Record<string, CheckRecord> = {
  'drawing.annotation': { check: 'drawing.annotation', status: 'passed', failed: 0 },
  'drawing.dwg_semantic': { check: 'drawing.dwg_semantic', status: 'passed' },
};
// The AD2 v1 record (add0c330…): own checks passed; the A2 revision it was drawn from failed its checks; Turbo; the
// package's own rule values (owner-less refs) still wait for a person.
const ad2Verification: PackageVerification = {
  execution_policy: 'turbo', check_status: 'passed', acceptance_status: 'not_requested', unverified: true,
  assumptions: [], pending_checks: [], drawing_unverified: true,
  unconfirmed_assumptions: [
    { id: 'A-01', subject: 'D-1', author: 'rule', owner: null },
    { id: 'A-02', subject: 'D-2', author: 'rule', owner: null },
    { id: 'R-01', subject: 'D-3', author: 'ai_turbo', owner: { type: 'assembly_revision', id: 'a2', rev_no: 2 } },
  ],
  upstream: { assembly_revision_id: 'a2', rev_no: 2, execution_policy: 'turbo', check_status: 'failed', unverified: true },
};

function pkg(patch: { verification?: Partial<PackageVerification>; checks?: Record<string, CheckRecord>; check_status?: string } = {}) {
  return {
    id: 'add0c330', project_id: 'p', assembly_id: 'asm', assembly_revision_id: 'a2', rev_no: 2, rev_label: 'A2', number: 2,
    version: 1, label: 'AD2', parent_id: null, superseded_by: null, execution_policy: 'turbo', completeness: 'complete',
    check_status: patch.check_status ?? 'passed', verification: { ...ad2Verification, ...patch.verification }, checks: patch.checks ?? passed,
    stale: false, stale_reasons: [], page_count: 0, pages: [], documents: [], errors: [], warnings: [],
    manifest_sha256: 'f'.repeat(64), bom_sha256: null, overlay: null, asset_version_id: null, node_run_id: null,
    resumed_from_id: null, coverage: null, created_by: 'u', created_at: '2026-11-12T09:46:00Z',
    config: { bom_view: 'flattened' }, assumptions: [], manifest: { pages: [] }, generation: {},
  } as unknown as AssemblyDrawingPackage;
}

async function show(lang: 'zh' | 'en', value: AssemblyDrawingPackage) {
  localStorage.setItem('partroute.lang', lang);
  api.pkg = value;
  const view = render(h(I18nProvider, null, h(ToastProvider, null,
    h(PackageView, { id: value.id, canDesign: false, stem: 'BHD1', onOpenRevision: () => {}, onSaved: () => {} }))));
  await waitFor(() => expect(view.container.querySelector('.asmd-pkg')).not.toBeNull());
  const layer = (name: string) => view.container.querySelector<HTMLElement>(`[data-verification-layer="${name}"]`);
  return { text: view.container.textContent ?? '', layer, layers: [...view.container.querySelectorAll<HTMLElement>('[data-verification-layer]')] };
}

afterEach(() => localStorage.clear());

describe('AC07 package verification layers', () => {
  it.each([true, false])('AD2 (drawing_unverified=%s): own checks passed, Turbo, upstream A2 failed, acceptance not requested', async (drawingUnverified) => {
    const { text, layer } = await show('zh', pkg({ verification: { drawing_unverified: drawingUnverified } }));
    // AC07-P2: never "Turbo skipped the drawing checks" when no check item is skipped_turbo
    expect(text).not.toContain('跳过了图纸检查');
    expect(text).toContain('图纸检查 · 通过');
    // AC07-P1: four separate layers
    expect(layer('own')?.dataset.state).toBe('passed');
    expect(layer('own')?.textContent).toContain('本图包图纸检查：通过');
    expect(layer('policy')?.dataset.state).toBe('turbo');
    expect(layer('policy')?.textContent).toContain('Turbo');
    expect(layer('upstream')?.dataset.state).toBe('failed');
    expect(layer('upstream')?.textContent).toContain('上游装配 A2：检查未通过');
    expect(layer('acceptance')?.dataset.state).toBe('not_requested');
    expect(layer('acceptance')?.textContent).toContain('人工验收：未申请');
    // drawing_unverified with passed checks = the package's own values still wait for a person (kept, not hidden)
    if (drawingUnverified) expect(layer('own')?.textContent).toContain('2 个设计取值尚未经人确认');
    else expect(layer('own')?.textContent).not.toContain('设计取值');
  });

  it('says "skipped" only for a check item that really is skipped_turbo', async () => {
    const { layer } = await show('zh', pkg({
      check_status: 'unknown',
      verification: { check_status: 'unknown', pending_checks: ['drawing.dwg_semantic'] },
      checks: { ...passed, 'drawing.dwg_semantic': { check: 'drawing.dwg_semantic', status: 'skipped_turbo' } },
    }));
    expect(layer('policy')?.textContent).toContain('跳过了图纸检查');
    expect(layer('policy')?.textContent).toContain('drawing.dwg_semantic');
    expect(layer('own')?.dataset.state).toBe('unknown');
  });

  it('negative: a failed own check comes first and reads failed, never skipped', async () => {
    const { text, layers } = await show('zh', pkg({
      check_status: 'failed',
      verification: { check_status: 'failed', pending_checks: ['drawing.annotation'] },
      checks: { ...passed, 'drawing.annotation': { check: 'drawing.annotation', status: 'failed', failed: 3 } },
    }));
    expect(layers[0]?.dataset.verificationLayer).toBe('own');
    expect(layers[0]?.dataset.state).toBe('failed');
    expect(layers[0]?.textContent).toContain('这个图包的图纸检查没有通过');
    expect(text).not.toContain('跳过了图纸检查');
  });

  it('has the same layers in English', async () => {
    const { layer } = await show('en', pkg());
    expect(layer('own')?.textContent).toContain("This package's drawing checks: passed");
    expect(layer('policy')?.textContent).toContain('Turbo');
    expect(layer('policy')?.textContent).not.toContain('skipped');
    expect(layer('upstream')?.textContent).toContain('Upstream assembly A2: checks failed');
    expect(layer('acceptance')?.textContent).toContain('Human acceptance: not requested');
  });
});

describe('WP09 balloons over every GA view sheet', () => {
  it('lists the balloons of all GA view sheets (the overflow chain put the section and its balloons on GA-2)', async () => {
    const page = (key: string, sheet: number, balloons: { item: string; view: string }[]) => ({
      index: sheet, key, document: 'GA', role: 'assembly', title: 'GENERAL ARRANGEMENT', sheet, sheets: 2, def_key: null, item: null,
      scale: 0.4, status: 'complete', files: [], errors: [], hatch_count: 0, dwg: null,
      balloons: balloons.map((b) => ({ ...b, id: `P${sheet}-B${b.item}`, def_key: `K${b.item}`, quantity: 1, occurrence: [`I-K${b.item}`] })),
      bom_rows: sheet === 1 ? ['1', '2'].map((item) => ({ item, def_key: `K${item}`, name: `Block ${item}`, shown_quantity: 1, procurement: 'make' })) : [],
    });
    const value = { ...pkg(), pages: [page('GA-1', 1, []), page('GA-2', 2, [{ item: '2', view: 'section_A' }, { item: '1', view: 'section_A' }])] };
    const { text } = await show('en', value as unknown as AssemblyDrawingPackage);
    expect(text).toContain('2 on the general arrangement');
    expect(text).toContain('Block 1');
    expect(text).toContain('view section_A');
  });
});
