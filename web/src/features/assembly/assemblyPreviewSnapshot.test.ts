import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AssemblyAppearanceView } from '../../api/appearance';
import type { Scene, SceneDefinition } from '../../api/assemblies';
import { ApiError } from '../../api/client';
import type { MeshDoc } from '../../three/viewer';
import {
  loadSavedAssemblyGeometry, PREVIEW_MESH_CONCURRENCY, renderSavedAssembly, type PreviewCache, type PreviewProgress,
} from './assemblyPreviewSnapshot';

const mocks = vi.hoisted(() => ({
  revision: vi.fn(), scene: vi.fn(), mesh: vi.fn(), blob: vi.fn(), glb: vi.fn(), viewer: vi.fn(), occurrences: vi.fn(),
  snapshot: vi.fn(), dispose: vi.fn(), grid: vi.fn(), appearance: vi.fn(),
}));
vi.mock('../../api/assemblies', () => ({ getAssemblyRevision: mocks.revision, getScene: mocks.scene }));
vi.mock('../../api/endpoints', () => ({ getBlob: mocks.blob }));
vi.mock('../part/model/hooks', () => ({ loadMeshDoc: mocks.mesh }));
vi.mock('./glbMesh', () => ({ glbMeshDoc: mocks.glb }));
vi.mock('./AssemblyViewer', () => ({ AssemblyViewer: class {
  constructor(...args: unknown[]) { mocks.viewer(...args); }
  setOccurrences(...args: unknown[]) { mocks.occurrences(...args); }
  setGridVisible(value: boolean) { mocks.grid(value); }
  setAppearance(view: unknown) { mocks.appearance(view); }
  snapshot() { return mocks.snapshot(); }
  dispose() { mocks.dispose(); }
} }));

const world = [[1, 0, 0, 20], [0, 1, 0, -30], [0, 0, 1, 5], [0, 0, 0, 1]];
const target = { assemblyId: 'cart', revisionId: 'saved-a1' };
const mesh: MeshDoc = { bbox: {}, edges: [], faces: [
  { id: 1, surface: 'plane', center: [0, 0, 0], area: 1, positions: [0, 0, 0, 1, 0, 0, 0, 1, 0], indices: [0, 1, 2] },
] };
const definition = (sha: string | null, glb: string | null = null): SceneDefinition => ({
  part_id: 'part-1', number: 'P1', name: 'wheel', rev_no: 1, label: 'R1',
  glb_sha: glb, mesh_sha: sha, bbox: null, material: null,
});
const occurrence = (path: string[], part_key = 'wheel-r1') => ({ path, part_key, names: path, world });
const scene = (): Scene => ({
  revision_id: 'saved-a1', tree: [], definitions: { 'wheel-r1': definition('mesh-1'), unused: definition('unused') },
  occurrences: [occurrence(['left', 'wheel']), occurrence(['right', 'wheel'])],
});
const fresh = (): PreviewCache => ({ docs: new Map() });
const load = (signal = new AbortController().signal, cache = fresh(), onProgress?: (p: PreviewProgress) => void) =>
  loadSavedAssemblyGeometry(target, { signal, cache, onProgress });
const outcome = async (signal?: AbortSignal) => {
  const g = await load(signal);
  return { total: g.total, missing: g.missing, retryable: g.retryable, drawn: g.occurrences.length };
};

beforeEach(() => {
  vi.resetAllMocks();
  mocks.revision.mockResolvedValue({ id: 'saved-a1', assembly_id: 'cart' });
  mocks.scene.mockResolvedValue(scene());
  mocks.mesh.mockResolvedValue(mesh);
  mocks.snapshot.mockReturnValue('data:image/png,saved-scene');
});

describe('saved assembly preview', () => {
  it('loads the exact revision and each used mesh once, retaining every occurrence transform', async () => {
    const progress: PreviewProgress[] = [];
    const g = await load(undefined, undefined, (p) => progress.push(p));
    expect(mocks.revision).toHaveBeenCalledWith('saved-a1', { signal: expect.any(AbortSignal) });
    expect(mocks.scene).toHaveBeenCalledWith('saved-a1', { signal: expect.any(AbortSignal) });
    expect(mocks.mesh).toHaveBeenCalledTimes(1);
    expect(mocks.mesh).toHaveBeenCalledWith('mesh-1', expect.any(AbortSignal));
    expect([g.total, g.missing, g.docs]).toEqual([2, 0, new Map([['wheel-r1', mesh]])]);
    expect(progress.map((p) => [p.phase, p.done, p.total])).toEqual([['revision', 0, 0], ['scene', 0, 0], ['meshes', 0, 1], ['meshes', 0, 1], ['meshes', 1, 1]]);
    expect(progress[3].waiting_on).toBe('P1 wheel');
    expect(await renderSavedAssembly(g, {} as HTMLElement, 'light', null)).toBe('data:image/png,saved-scene');
    expect(mocks.occurrences).toHaveBeenCalledWith(new Map([['wheel-r1', mesh]]), [
      { key: 'left/wheel', partKey: 'wheel-r1', world }, { key: 'right/wheel', partKey: 'wheel-r1', world },
    ], { fit: true });
    expect(mocks.dispose).toHaveBeenCalledTimes(1);
  });

  it('paints the saved appearance before the occurrences are drawn', async () => {
    const view = { subject: { kind: 'assembly_revision', id: 'saved-a1' } } as AssemblyAppearanceView;
    await renderSavedAssembly(await load(), {} as HTMLElement, 'light', view);
    expect(mocks.appearance).toHaveBeenCalledWith(view);
    expect(mocks.appearance.mock.invocationCallOrder[0]).toBeLessThan(mocks.occurrences.mock.invocationCallOrder[0]);
  });

  it.each([{ id: 'latest-a2', assembly_id: 'cart' }, { id: 'saved-a1', assembly_id: 'different-cart' }])(
    'rejects a mismatched saved identity: %j', async (revision) => {
      mocks.revision.mockResolvedValue(revision);
      await expect(load()).rejects.toThrow('identity mismatch');
      expect(mocks.scene).not.toHaveBeenCalled();
    },
  );

  it('rejects a scene for another revision without requesting its meshes', async () => {
    mocks.scene.mockResolvedValue({ ...scene(), revision_id: 'latest-a2' });
    await expect(load()).rejects.toThrow('scene mismatch');
    expect(mocks.mesh).not.toHaveBeenCalled();
  });

  it('reports an empty scene without requesting meshes', async () => {
    mocks.scene.mockResolvedValue({ ...scene(), occurrences: [] });
    expect(await outcome()).toEqual({ total: 0, missing: 0, retryable: false, drawn: 0 });
    expect(mocks.mesh).not.toHaveBeenCalled();
  });

  it('labels partial previews by missing instance count, including unavailable definitions', async () => {
    mocks.scene.mockResolvedValue({ ...scene(), occurrences: [...scene().occurrences, occurrence(['unknown'], 'absent')] });
    expect(await outcome()).toEqual({ total: 3, missing: 1, retryable: false, drawn: 2 });
  });

  it.each([['missing-sha', false], ['not-found', false], ['empty-mesh', false], ['invalid-mesh', false], ['server-error', true]] as const)(
    'reports unavailable geometry: %s (retryable: %s)', async (kind, retryable) => {
      if (kind === 'missing-sha') mocks.scene.mockResolvedValue({ ...scene(), definitions: { 'wheel-r1': definition(null) } });
      if (kind === 'not-found') mocks.mesh.mockRejectedValue(new ApiError(404, 'not_found', 'gone'));
      if (kind === 'server-error') mocks.mesh.mockRejectedValue(new ApiError(503, 'server_error', 'busy'));
      if (kind === 'empty-mesh') mocks.mesh.mockResolvedValue({ ...mesh, faces: [] });
      if (kind === 'invalid-mesh') mocks.mesh.mockResolvedValue({ ...mesh, faces: [{ ...mesh.faces[0], indices: [0, 1, 99] }] });
      expect(await outcome()).toEqual({ total: 2, missing: 2, retryable, drawn: 0 });
    },
  );

  it('AC39-P6: draws a definition whose mesh_json is gone from its GLB', async () => {
    mocks.scene.mockResolvedValue({ ...scene(), definitions: { 'wheel-r1': definition(null, 'glb-1') } });
    const buffer = new ArrayBuffer(8);
    mocks.blob.mockResolvedValue({ arrayBuffer: async () => buffer });
    mocks.glb.mockResolvedValue(mesh);
    expect(await outcome()).toEqual({ total: 2, missing: 0, retryable: false, drawn: 2 });
    expect(mocks.blob).toHaveBeenCalledWith('glb-1', { signal: expect.any(AbortSignal) });
    expect(mocks.glb).toHaveBeenCalledWith(buffer);
    mocks.scene.mockResolvedValue({ ...scene(), definitions: { 'wheel-r1': definition('mesh-1', 'glb-1') } });
    mocks.mesh.mockRejectedValue(new ApiError(404, 'not_found', 'gone'));
    expect((await outcome()).drawn, 'an unreadable mesh_json falls back too').toBe(2);
  });

  it(`AC39-P6: fetches at most ${PREVIEW_MESH_CONCURRENCY} meshes at once`, async () => {
    const keys = Array.from({ length: 20 }, (_, i) => `d${i}`);
    mocks.scene.mockResolvedValue({ revision_id: 'saved-a1', tree: [],
      definitions: Object.fromEntries(keys.map((k) => [k, definition(`mesh-${k}`)])), occurrences: keys.map((k) => occurrence([k], k)) });
    let open = 0;
    let peak = 0;
    mocks.mesh.mockImplementation(async () => {
      peak = Math.max(peak, ++open);
      await new Promise((r) => setTimeout(r, 1));
      open -= 1;
      return mesh;
    });
    expect((await outcome()).drawn).toBe(20);
    expect(peak).toBe(PREVIEW_MESH_CONCURRENCY);
  });

  it('aborts before network access and drops a late mesh after cancellation', async () => {
    const early = new AbortController(); early.abort();
    await expect(load(early.signal)).rejects.toMatchObject({ name: 'AbortError' });
    expect(mocks.revision).not.toHaveBeenCalled();
    const controller = new AbortController();
    mocks.mesh.mockImplementation(async () => { controller.abort(); return mesh; });
    await expect(load(controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('releases WebGL resources when rendering a snapshot fails', async () => {
    mocks.snapshot.mockImplementation(() => { throw new Error('context lost'); });
    await expect(renderSavedAssembly(await load(), {} as HTMLElement, 'light', null)).rejects.toThrow('context lost');
    expect(mocks.dispose).toHaveBeenCalledTimes(1);
  });
});
