// @vitest-environment jsdom
// AC39 (BHD1-030): the saved assembly preview says what it is loading and for how long, gives up after the total
// timeout with a retry that fetches only what is missing, never waits for the saved colors to draw, and tells a version
// the server does not have apart from one that is slow.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssemblyAppearanceView } from '../../api/appearance';
import type { Scene, SceneDefinition } from '../../api/assemblies';
import { ApiError } from '../../api/client';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { MeshDoc } from '../../three/viewer';
import SavedAssemblyPreview from './SavedAssemblyPreview';

const mocks = vi.hoisted(() => ({
  revision: vi.fn(), scene: vi.fn(), mesh: vi.fn(), appearance: vi.fn(), occurrences: vi.fn(),
  look: { shown: undefined as unknown },
}));
vi.mock('../../api/assemblies', () => ({ getAssemblyRevision: mocks.revision, getScene: mocks.scene }));
vi.mock('../part/model/hooks', () => ({ loadMeshDoc: mocks.mesh }));
vi.mock('../appearance/hooks', () => ({ useAssemblyAppearance: () => mocks.look }));
vi.mock('../../prefs/ThemeProvider', () => ({ useTheme: () => ({ resolved: 'light' }) }));
vi.mock('./AssemblyViewer', () => ({ AssemblyViewer: class {
  setGridVisible() {}
  setAppearance(view: unknown) { mocks.appearance(view); }
  setOccurrences(...args: unknown[]) { mocks.occurrences(...args); }
  snapshot() { return 'data:image/png;base64,saved'; }
  dispose() {}
} }));

const mesh: MeshDoc = { bbox: {}, edges: [], faces: [
  { id: 1, surface: 'plane', center: [0, 0, 0], area: 1, positions: [0, 0, 0, 1, 0, 0, 0, 1, 0], indices: [0, 1, 2] },
] };
const world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];
const definition = (name: string): SceneDefinition => ({ part_id: name, number: name, name, rev_no: 1, label: 'R1',
  glb_sha: null, mesh_sha: `mesh-${name}`, bbox: null, material: null });
const scene: Scene = { revision_id: 'a2', tree: [], definitions: { A: definition('A'), B: definition('B') },
  occurrences: [{ path: ['a'], names: ['a'], part_key: 'A', world }, { path: ['b'], names: ['b'], part_key: 'B', world }] };
const hung = (signal: AbortSignal) => new Promise<MeshDoc>((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));

const status = () => document.querySelector('.as-assembly-preview [role="status"]')?.textContent ?? '';
const image = () => document.querySelector('.as-assembly-preview img');
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const mount = () => render(h(I18nProvider, null, h(SavedAssemblyPreview, { assemblyId: 'asm', revisionId: 'a2', label: 'A2' })));

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.setItem('partroute.lang', 'en');
  vi.resetAllMocks();
  mocks.look.shown = null;
  mocks.revision.mockResolvedValue({ id: 'a2', assembly_id: 'asm' });
  mocks.scene.mockResolvedValue(scene);
  mocks.mesh.mockResolvedValue(mesh);
});
afterEach(() => vi.useRealTimers());

describe('saved assembly preview loading (AC39)', () => {
  it('shows phase, count and waiting time at once, times out to a retry that fetches only what is missing', async () => {
    let hang = true;
    mocks.mesh.mockImplementation((sha: string, signal: AbortSignal) => (sha === 'mesh-B' && hang ? hung(signal) : Promise.resolve(mesh)));
    mount();
    await advance(900);
    expect(status(), 'AC39-P1: within 1 s the phase, done/total and the time waited').toMatch(/part meshes 1\/2 · 0 s/);
    expect(status(), 'AC39-P1: names what it waits on').toContain('B');
    await advance(5000);
    expect(status(), 'AC39-P1: the waiting time keeps counting').toMatch(/1\/2 · 5 s/);
    await advance(55_000);
    expect(status(), 'AC39-P2: the total timeout ends in a failure state').toMatch(/did not finish within 60 s/);
    const retry = screen.queryByRole('button', { name: 'Retry' });
    expect(retry, 'AC39-P2: the failure offers a retry').toBeTruthy();
    hang = false;
    fireEvent.click(retry!);
    await advance(10);
    expect(image()?.getAttribute('src'), 'AC39-P2: the retry shows the picture').toBe('data:image/png;base64,saved');
    expect([mocks.revision.mock.calls.length, mocks.scene.mock.calls.length], 'AC39-P2: the retry reads no saved record again').toEqual([1, 1]);
    expect(mocks.mesh.mock.calls.map(([sha]) => sha), 'AC39-P2: only the missing mesh is fetched again')
      .toEqual(['mesh-A', 'mesh-B', 'mesh-B']);
  });

  it('draws in display colors before the saved colors arrive and repaints without fetching again', async () => {
    mocks.look.shown = undefined;
    const view = mount();
    await advance(10);
    expect(image(), 'AC39-P3: the first frame does not wait for the saved colors').toBeTruthy();
    expect(mocks.appearance).toHaveBeenLastCalledWith(null);
    const look = { subject: { kind: 'assembly_revision', id: 'a2' }, definitions: {} } as unknown as AssemblyAppearanceView;
    mocks.look.shown = look;
    view.rerender(h(I18nProvider, null, h(SavedAssemblyPreview, { assemblyId: 'asm', revisionId: 'a2', label: 'A2' })));
    await advance(10);
    expect(mocks.appearance, 'AC39-P3: repainted in the saved colors').toHaveBeenLastCalledWith(look);
    expect(mocks.mesh, 'AC39-P3: a new appearance never restarts the mesh fetches').toHaveBeenCalledTimes(2);
  });

  it.each(['empty', 'unavailable'] as const)(
    'draws no picture of %s geometry (no occurrences / every mesh gone): never a blank successful snapshot', async (state) => {
      if (state === 'empty') mocks.scene.mockResolvedValue({ ...scene, occurrences: [] });
      else mocks.mesh.mockRejectedValue(new ApiError(404, 'not_found', 'gone'));
      mount();
      await advance(10);
      expect(document.querySelector('.as-assembly-preview')?.getAttribute('data-state')).toBe(state);
      expect(image()).toBeNull();
      expect(mocks.occurrences).not.toHaveBeenCalled();
    },
  );

  it('tells a saved version the server does not have apart from a slow one, and never retries it', async () => {
    mocks.scene.mockRejectedValue(new ApiError(404, 'not_found', 'scene not found'));
    mount();
    await advance(10);
    expect(status(), 'AC39 negative: a real 404 says the preview is unavailable and why').toMatch(/not found \(HTTP 404\)/);
    expect(screen.queryByRole('button', { name: 'Retry' }), 'AC39 negative: no retry of a missing version').toBeNull();
    await advance(120_000);
    expect(mocks.scene).toHaveBeenCalledTimes(1);
  });
});
