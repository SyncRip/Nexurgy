// @vitest-environment jsdom
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssemblyAppearanceView, ExportResult, PartAppearanceView } from '../../api/appearance';
import type { Scene } from '../../api/assemblies';
import { FEATURE_NAMES, loadCapabilities, setCapabilitiesIdentity } from '../../api/capabilities';
import { ToastProvider } from '../../components/ui/Toast';
import { DICTS, translate } from '../../i18n/core';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { OperationEvent } from '../assistant/AssistantProvider';
import { AssemblyAppearancePanel, PartAppearancePanel, roleLabel } from './AppearancePanel';
import { StepExportDialog } from './ExportDialog';
import { shownAppearance, useAssemblyAppearance, usePartAppearance } from './hooks';

// The assistant's operation events, as AssistantProvider broadcasts them.
const bus = vi.hoisted(() => {
  const listeners = new Set<(e: unknown) => void>();
  const onOperationEvent = (cb: (e: unknown) => void) => {
    listeners.add(cb);
    return () => void listeners.delete(cb);
  };
  return { listeners, onOperationEvent };
});
vi.mock('../assistant/AssistantProvider', () => ({ useAssistant: () => ({ onOperationEvent: bus.onOperationEvent }) }));
vi.mock('../../api/appearance', async (actual) => ({ ...(await actual<object>()), downloadDerivedExport: vi.fn(async () => {}) }));
const emit = (e: OperationEvent) => act(() => bus.listeners.forEach((cb) => cb(e)));

const neutral = { srgb: '#A0A0A0', alpha: null, source: 'neutral', scope: 'definition-body', role: 'unknown_role', layer: 'part', index: 0 } as const;
const view = (seq: number, id = 'rev-1'): PartAppearanceView => ({
  subject: { kind: 'part_revision', id, geometry_fingerprint: 'g1' },
  current: {
    id: `a${seq}`, seq, appearance_sha: 'sha', intent: { op: 'auto' }, created_at: '2026-10-27T08:00:00Z', created_by: null,
    assignments: [
      { target: { scope: 'definition-body', part_id: 'part-1' }, source: 'neutral', srgb: '#A0A0A0', role: 'unknown_role', intent_id: 'i1', merge_mode: 'merge', binding: { state: 'resolved' } },
      { target: { scope: 'definition-face', part_id: 'part-1', region: 'op:F-02' }, source: 'manual', srgb: '#C62828', intent_id: 'i0', merge_mode: 'merge', binding: { state: 'stale', detail: 'region op:F-02 is not in this geometry' } },
    ],
  },
  history: [
    { id: `a${seq}`, seq, appearance_sha: 'sha', intent: { op: 'auto' }, created_at: '2026-10-27T08:00:00Z', created_by: null, count: 2 },
    { id: 'a1', seq: 1, appearance_sha: 'src', intent: { op: 'import', source: 'source' }, created_at: '2026-10-27T07:00:00Z', created_by: null, count: 1 },
  ],
  profile: { version: 'ac-core/1', rule_version: 'roles/1', map_version: 'face_regions/1', neutral: '#A0A0A0' },
  settings: { auto_color: null, auto_color_effective: true },
  regions: [{ id: 'op:F-01', label: 'plate', face_ids: [0, 1] }, { id: 'op:F-01.top', label: 'plate top', face_ids: [0] }],
  resolved: { body: neutral, faces: [], diagnostics: [] },
});
const tire = { target: { scope: 'definition-body', part_id: 'part-w' }, source: 'auto', srgb: '#202020', role: 'tire', intent_id: 'roles/1', merge_mode: 'merge', binding: { state: 'resolved' } } as const;
const lost = { target: { scope: 'definition-face', part_id: 'part-w', region: 'op:F-03' }, source: 'manual', srgb: '#1E4D8A', intent_id: 'i2', merge_mode: 'merge', binding: { state: 'stale', detail: 'region op:F-03 is gone' } } as const;
// An assembly whose colors all live on its one part revision, wheel-r1.
const asmView = (): AssemblyAppearanceView => ({
  subject: { kind: 'assembly_revision', id: 'asm-r1', geometry_fingerprint: 'c1' }, current: null, history: [],
  profile: view(3).profile, settings: view(3).settings,
  definitions: { 'wheel-r1': { part_id: 'part-w', regions: [], resolved: { body: { ...neutral, srgb: '#202020', source: 'auto', role: 'tire' }, faces: [], diagnostics: [] } } },
  occurrences: {},
  part_layers: { 'wheel-r1': { id: 'pa2', seq: 2, appearance_sha: 'p2', assignments: [tire, lost] } },
  diagnostics: [{ code: 'appearance_target_stale', state: 'stale', target: lost.target, detail: 'region op:F-03 is gone', layer: 'part', index: 1 }],
});
// An assistant turn whose step 2 saved (or undid) an appearance.
const turn = (status: string, refs: Record<string, string>): OperationEvent => ({ type: 'result', operation: {
  id: 'turn-1', kind: 'ask', request: { runtime: 'orchestrator' },
  result: { kind: 'orchestrator', steps: [{ index: 2, tool: 'set_appearance', status, refs }] },
} as unknown as OperationEvent['operation'] });

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
let served = 3;
let post: (body: Record<string, unknown>) => Response | Promise<Response>;
// The deployment switches: undefined = a server from before the appearance switch (appearance writable).
let features: Record<string, boolean> | undefined;
const fetchMock = vi.fn(async (url: string, init: RequestInit) =>
  url.includes('/system/capabilities') ? json(200, { features })
    : init.method === 'POST' ? post(JSON.parse(String(init.body)))
    : url.includes('/assembly-revisions/') ? json(200, asmView()) : json(200, view(served, /revisions\/(rev-\d)/.exec(url)![1])));
const posts = () => fetchMock.mock.calls.filter(([, init]) => init.method === 'POST').map(([url, init]) => ({ url, body: JSON.parse(String(init.body)) }));
const gets = () => fetchMock.mock.calls.filter(([url, init]) => init.method === 'GET' && url.includes('/appearance')).length;

// As ModelTab: the resource follows the shown revision, the panel is keyed by it.
function Harness({ face, revisionId = 'rev-1' }: { face: { id: number } | null; revisionId?: string }) {
  const res = usePartAppearance(revisionId);
  return <PartAppearancePanel key={revisionId} partId="part-1" revisionId={revisionId} res={res} face={face} canEdit />;
}
const wrap = (ui: React.ReactNode) => <MemoryRouter><I18nProvider><ToastProvider>{ui}</ToastProvider></I18nProvider></MemoryRouter>;

const renderPanel = async (face: { id: number } | null) => {
  const r = render(wrap(<Harness face={face} />));
  await screen.findByText('Appearance A3');
  return r;
};

beforeEach(async () => {
  localStorage.setItem('partroute.lang', 'en');
  fetchMock.mockClear();
  served = 3;
  post = () => json(201, view(4));
  features = undefined;
  vi.stubGlobal('fetch', fetchMock);
  setCapabilitiesIdentity('panel-user');
  await loadCapabilities();
});
afterEach(() => {
  setCapabilitiesIdentity(null);
  vi.unstubAllGlobals();
});

describe('part appearance panel', () => {
  it('colors the picked face region with replace and sends the seq it was made against; stale stays visible', async () => {
    const user = userEvent.setup();
    await renderPanel({ id: 0 });
    expect(screen.getByText('region op:F-02 is not in this geometry')).toBeTruthy();
    expect(screen.getByText('Assignments not painting: 1. They stay listed until changed.')).toBeTruthy();
    expect(screen.getByText('Imported from the file')).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Face region plate top' })).toHaveProperty('checked', true);
    const hex = screen.getByRole('textbox', { name: 'sRGB hex' });
    await user.clear(hex);
    await user.type(hex, '#1e4d8a');
    await user.click(screen.getByRole('radio', { name: /Replace, including details/ }));
    await user.click(screen.getByRole('button', { name: 'Apply color' }));
    await screen.findByText('Appearance A4');
    expect(posts()).toEqual([{
      url: expect.stringMatching(/\/revisions\/rev-1\/appearance$/),
      body: { expected_seq: 3, op: 'assign', mode: 'replace', assignments: [{ target: { scope: 'definition-face', part_id: 'part-1', region: 'op:F-01.top' }, srgb: '#1E4D8A' }] },
    }]);
  });

  it('reloads and says so when another write got there first', async () => {
    const user = userEvent.setup();
    post = () => json(409, { error: { code: 'appearance_conflict', message: 'stale expected_seq' } });
    await renderPanel(null);
    await user.click(screen.getByRole('button', { name: 'Auto color' }));
    expect(await screen.findByText(/Someone changed the appearance in the meantime/)).toBeTruthy();
    expect(posts()[0].body).toEqual({ expected_seq: 3, op: 'auto' });
    await waitFor(() => expect(gets()).toBe(2));
  });

  it('does not offer a face that belongs to no region; the body stays colorable', async () => {
    const user = userEvent.setup();
    await renderPanel({ id: 7 });
    expect(screen.getByRole('radio', { name: 'Selected face' })).toHaveProperty('disabled', true);
    expect(screen.getByText(/belongs to no face region/)).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Body' })).toHaveProperty('checked', true);
    await user.click(screen.getByRole('button', { name: 'Apply color' }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0].body.assignments).toEqual([{ target: { scope: 'definition-body', part_id: 'part-1' }, srgb: '#A0A0A0' }]);
    expect(posts()[0].body.mode).toBe('merge');
  });

  it("reloads once per state of an assistant step that saved this revision's appearance (done, then undone)", async () => {
    await renderPanel(null);
    served = 4;
    emit(turn('ok', { appearance_id: 'a4', revision_id: 'rev-1' }));
    await screen.findByText('Appearance A4');
    emit(turn('ok', { appearance_id: 'a4', revision_id: 'rev-1' }));
    emit(turn('ok', { appearance_id: 'b9', revision_id: 'rev-9' }));
    expect(gets()).toBe(2);
    served = 3;
    emit(turn('undone', { appearance_id: 'a4', revision_id: 'rev-1' }));
    await screen.findByText('Appearance A3');
    expect(gets()).toBe(3);
  });

  it('turns read-only with a clear message when a write finds appearance turned off on the server', async () => {
    const user = userEvent.setup();
    await renderPanel(null);
    features = { ...Object.fromEntries(FEATURE_NAMES.map((name) => [name, true])), appearance: false };
    post = () => json(409, { error: { code: 'feature_disabled', message: 'this feature is disabled', details: { feature: 'appearance' } } });
    await user.click(screen.getByRole('button', { name: 'Auto color' }));
    expect(await screen.findByText(/colored exports are turned off on this server, so nothing was saved/)).toBeTruthy();
    expect(await screen.findByText(/Appearance editing is turned off on this server/)).toBeTruthy();
    for (const name of ['Apply color', 'Auto color', 'Clear auto colors', 'Restore']) expect(screen.queryByRole('button', { name: new RegExp(name) })).toBeNull();
    expect(screen.getByText('region op:F-02 is not in this geometry')).toBeTruthy();
    expect(screen.queryByText(/Auto color on/)).toBeNull();
  });

  it("drops a write's answer that arrives after another revision is shown", async () => {
    const user = userEvent.setup();
    let release: (r: Response) => void = () => {};
    post = () => new Promise<Response>((r) => { release = r; });
    const { rerender } = await renderPanel(null);
    await user.click(screen.getByRole('button', { name: 'Auto color' }));
    served = 7;
    rerender(wrap(<Harness face={null} revisionId="rev-2" />));
    await screen.findByText('Appearance A7');
    await act(async () => release(json(201, view(4))));
    expect(screen.getByText('Appearance A7')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Auto color' })).toHaveProperty('disabled', false);
  });
});

describe('assembly appearance resource', () => {
  it('reloads for a step that recolored a part revision it draws, and keeps what viewers paint when nothing changed', async () => {
    const seen: { view?: AssemblyAppearanceView; shown?: AssemblyAppearanceView | null }[] = [];
    function Probe() {
      const res = useAssemblyAppearance('asm-r1');
      seen.push({ view: res.view, shown: res.shown });
      return null;
    }
    render(wrap(<Probe />));
    await waitFor(() => expect(seen.at(-1)?.view).toBeTruthy());
    emit(turn('ok', { appearance_id: 'b9', revision_id: 'rev-9' }));
    emit(turn('ok', { appearance_id: 'pa3', revision_id: 'wheel-r1' }));
    await waitFor(() => expect(new Set(seen.map((s) => s.view).filter(Boolean)).size).toBe(2));
    expect(gets()).toBe(2);
    expect(new Set(seen.map((s) => s.shown).filter(Boolean)).size).toBe(1);
  });
});

describe('role names', () => {
  it.each([['en', 'car body', 'unknown (neutral color)'], ['zh', '车身', '未知（中性色）']] as const)('%s names roles; a role without a name shows its key', (lang, body, unknown) => {
    const t = (key: Parameters<typeof translate>[1], vars?: Record<string, string | number>) => translate(DICTS[lang], key, vars);
    expect([roleLabel(t, 'car_body'), roleLabel(t, 'unknown_role'), roleLabel(t, 'hood_scoop')]).toEqual([body, unknown, 'hood_scoop']);
  });
});

describe('assembly appearance panel', () => {
  it('shows the colors that live on the parts, read only and linked to the part, with the diagnostics', () => {
    const shown = asmView();
    const scene = { revision_id: 'asm-r1', tree: [], occurrences: [],
      definitions: { 'wheel-r1': { part_id: 'part-w', number: 'P-002', name: 'Wheel', rev_no: 1, label: 'R1', glb_sha: null, mesh_sha: null, bbox: null, material: null } } } as Scene;
    render(wrap(<AssemblyAppearancePanel revisionId="asm-r1" scene={scene} selected={null} canEdit
      res={{ view: shown, shown, error: null, loading: false, reload: vi.fn(), set: vi.fn() }} />));
    expect(screen.getByText('No assembly colors yet: the parts show their own colors.')).toBeTruthy();
    expect(screen.queryByText(/No appearance yet/)).toBeNull();
    expect(screen.getByRole('link', { name: 'P-002 Wheel' }).getAttribute('href')).toBe('/parts/part-w/model?rev=wheel-r1');
    expect(screen.getByText('Automatic')).toBeTruthy();
    expect(screen.getByText('Assignments not painting: 1. They stay listed until changed.')).toBeTruthy();
    expect(screen.getByText(/Part P-002 Wheel · region op:F-03 · part layer/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Clear auto colors' }).getAttribute('title')).toMatch(/assembly and of its parts/);
  });
});

describe('derived export', () => {
  it('writes exactly the shown appearance; with none, the latest only when something still paints', () => {
    const bare = { ...view(3), current: null, resolved: { body: null, faces: [], diagnostics: [] } };
    expect([shownAppearance(undefined), shownAppearance(view(3)), shownAppearance(bare), shownAppearance({ ...bare, resolved: view(3).resolved })])
      .toEqual(['current', 'a3', 'none', 'current']);
  });

  it('sends the chosen loss policy, no path for a part set, and says which appearance and geometry were written', async () => {
    const user = userEvent.setup();
    const result: ExportResult = { export_id: 'e1', blob_sha: 'b'.repeat(64), filename: 'ASM_parts.zip', cached: true, manifest: {
      kind: 'parts_zip', requested_protocol: 'AP203', actual_protocol: 'AP203', file_schema: ['CONFIG_CONTROL_DESIGN'], units: 'mm',
      geometry: { kind: 'assembly_revision', id: 'asm-r1', fingerprint: 'f00dfeed0123456789' }, appearance: { id: 'a3', seq: 3, sha: 'abcdef0123456789' },
      part_appearances: [{ revision_id: 'wheel-r1', id: 'pa2', seq: 2, sha: 'p2' }], color: { written: [], losses: [] }, files: [] } };
    const create = vi.fn(async () => result);
    render(wrap(<StepExportDialog title="Export" assembly={{ scopePath: 'I-0001' }} create={create} onClose={() => {}} />));
    await user.click(screen.getByRole('checkbox', { name: /Only the selected instance/ }));
    await user.click(screen.getByRole('radio', { name: 'Part STEP set (zip)' }));
    expect(screen.queryByRole('checkbox', { name: /Only the selected instance/ })).toBeNull();
    await user.click(screen.getByRole('radio', { name: /AP203/ }));
    await user.click(screen.getByRole('button', { name: 'Export and download' }));
    await screen.findByText('Appearance A3 · abcdef012345');
    expect(create).toHaveBeenCalledWith({ kind: 'parts_zip', protocol: 'AP203', on_color_loss: 'reject' });
    expect(screen.getByText('Part appearances: 1')).toBeTruthy();
    expect(screen.getByText('Geometry f00dfeed0123')).toBeTruthy();
    expect(screen.getByText(/its stored file was reused/)).toBeTruthy();
  });
});
