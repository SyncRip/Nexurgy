// @vitest-environment jsdom
// 11-27-ux-first-minutes AC13 / AC14 (拆解视图): the assembly viewport's 拆解 toggle and range show only with 2 or more
// occurrences, start at 0, set 40 from the button, return to 0 on a new revision, fit the camera to the union of the
// f = 0 and f = 1 boxes once per drag and on the button (never while dragging), and send no request while dragging.
// The viewer is a recording fake (three.js needs WebGL); its math is explode.test.ts.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import * as THREE from 'three';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Scene, SceneDefinition } from '../../api/assemblies';
import { I18nProvider } from '../../i18n/I18nProvider';
import type { MeshDoc } from '../../three/viewer';
import { AssemblyViewport } from './AssemblyViewport';

const ASSEMBLED = new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(10, 10, 10));
const EXPLODED = new THREE.Box3(new THREE.Vector3(-5, 0, 0), new THREE.Vector3(15, 10, 30));

type Fake = Record<'setTheme' | 'setGridVisible' | 'setEdgesVisible' | 'setAppearance' | 'setOccurrences' | 'setSelected' | 'setHidden'
  | 'setIsolated' | 'setExplode' | 'fitTo' | 'fit' | 'setView' | 'dispose', ReturnType<typeof vi.fn>> & { explodedBounds: ReturnType<typeof vi.fn> };
const mocks = vi.hoisted(() => ({ viewers: [] as unknown[], mesh: vi.fn() }));
vi.mock('../part/model/hooks', () => ({ loadMeshDoc: mocks.mesh }));
vi.mock('../../prefs/ThemeProvider', () => ({ useTheme: () => ({ resolved: 'light' }) }));
vi.mock('./AssemblyViewer', async () => {
  const { vi: v } = await import('vitest');
  return { AssemblyViewer: class {
    onPick = () => {};
    setTheme = v.fn(); setGridVisible = v.fn(); setEdgesVisible = v.fn(); setAppearance = v.fn(); setOccurrences = v.fn();
    setSelected = v.fn(); setHidden = v.fn(); setIsolated = v.fn(); setExplode = v.fn(); fitTo = v.fn(); fit = v.fn();
    setView = v.fn(); dispose = v.fn();
    explodedBounds = v.fn((f: number) => (f === 0 ? ASSEMBLED : EXPLODED).clone());
    constructor() { mocks.viewers.push(this); }
  } };
});

const mesh: MeshDoc = { bbox: {}, edges: [], faces: [
  { id: 1, surface: 'plane', center: [0, 0, 0], area: 1, positions: [0, 0, 0, 1, 0, 0, 0, 1, 0], indices: [0, 1, 2] },
] };
const at = (x: number) => [[1, 0, 0, x], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]];
const definition = (name: string): SceneDefinition => ({ part_id: name, number: name, name, rev_no: 1, label: 'R1',
  glb_sha: null, mesh_sha: `mesh-${name}`, bbox: { min: [0, 0, 0], max: [10, 10, 10], size: [10, 10, 10] }, material: null });
const node = (id: string, x: number) => ({ id, name: id, path: [id], world: at(x), children: [] }) as unknown as Scene['tree'][number];
function sceneOf(revision: string, n: number): Scene {
  const ids = ['base', 'cap', 'pin'].slice(0, n);
  return { revision_id: revision, tree: ids.map((id, i) => node(id, i * 20)), definitions: { A: definition('A') },
    occurrences: ids.map((id, i) => ({ path: [id], names: [id], part_key: 'A', world: at(i * 20) })) };
}

const viewer = () => mocks.viewers[mocks.viewers.length - 1] as Fake;
const slider = () => screen.queryByRole('slider', { name: 'Exploded view distance' }) as HTMLInputElement | null;
const button = () => screen.queryByRole('button', { name: 'Explode' });
const view = (scene: Scene) => h(I18nProvider, null,
  h(AssemblyViewport, { scene, appearance: null, selected: null, hidden: new Set<string>(), isolated: null, onPick: () => {} }));
async function mount(scene: Scene) {
  const out = render(view(scene));
  await waitFor(() => expect(viewer().setOccurrences).toHaveBeenCalled());
  return out;
}
const lastExplode = () => viewer().setExplode.mock.calls.at(-1)?.[0];
const fitBox = (i: number) => {
  const box = viewer().fitTo.mock.calls[i][0] as THREE.Box3;
  return [box.min.toArray(), box.max.toArray()];
};
const UNION = [[-5, 0, 0], [15, 10, 30]];

beforeEach(() => {
  localStorage.setItem('partroute.lang', 'en');
  mocks.viewers.length = 0;
  mocks.mesh.mockReset();
  mocks.mesh.mockResolvedValue(mesh);
});
afterEach(() => vi.restoreAllMocks());

describe('拆解视图 controls (AC13)', () => {
  it('hides the toggle and range for one occurrence and shows them, at 0, for two', async () => {
    const one = await mount(sceneOf('r1', 1));
    expect(slider()).toBeNull();
    expect(button()).toBeNull();
    one.unmount();

    await mount(sceneOf('r1', 2));
    expect(slider()?.value).toBe('0');
    expect([slider()?.min, slider()?.max, slider()?.step]).toEqual(['0', '100', '5']);
    expect(button()?.getAttribute('aria-pressed')).toBe('false');
    expect(lastExplode()).toBe(0);
    // the scene and its layout reach the viewer: the offsets come from the scene's tree
    const [, occurrences, opts] = viewer().setOccurrences.mock.calls[0];
    expect((occurrences as unknown[]).length).toBe(2);
    expect(opts).toMatchObject({ fit: true, layout: { revision_id: 'r1' } });
  });

  it('sets 40 from the 拆解 button with the union fit, and back to 0 with the assembled fit', async () => {
    await mount(sceneOf('r1', 3));
    fireEvent.click(button()!);
    expect(slider()?.value).toBe('40');
    expect(button()?.getAttribute('aria-pressed')).toBe('true');
    expect(lastExplode()).toBe(0.4);
    expect(viewer().fitTo).toHaveBeenCalledTimes(1);
    expect(fitBox(0)).toEqual(UNION);

    fireEvent.click(button()!);
    expect(slider()?.value).toBe('0');
    expect(lastExplode()).toBe(0);
    expect(viewer().fitTo).toHaveBeenCalledTimes(2);
    expect(fitBox(1)).toEqual([[0, 0, 0], [10, 10, 10]]);
  });

  it('returns to 0 on a new revision and keeps the factor when the same revision is read again', async () => {
    const out = await mount(sceneOf('r1', 3));
    fireEvent.click(button()!);
    out.rerender(view(sceneOf('r1', 3))); // the same revision, a new payload
    await waitFor(() => expect(viewer().setOccurrences).toHaveBeenCalledTimes(2));
    expect(slider()?.value).toBe('40');
    expect(viewer().setOccurrences.mock.calls[1][2]).toMatchObject({ fit: false });

    out.rerender(view(sceneOf('r2', 3)));
    expect(slider()?.value).toBe('0');
    expect(lastExplode()).toBe(0);
    await waitFor(() => expect(viewer().setOccurrences).toHaveBeenCalledTimes(3));
    expect(viewer().setOccurrences.mock.calls[2][2]).toMatchObject({ fit: true, layout: { revision_id: 'r2' } });
  });
});

describe('拆解视图 drag (AC12, AC14)', () => {
  it('fits once at drag start, never while dragging, and sends no request', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('no request expected'));
    await mount(sceneOf('r1', 3));
    const loads = mocks.mesh.mock.calls.length;
    const input = slider()!;

    fireEvent.pointerDown(input);
    expect(viewer().fitTo).toHaveBeenCalledTimes(1);
    expect(fitBox(0)).toEqual(UNION);
    for (const value of ['20', '55', '100', '35']) fireEvent.change(input, { target: { value } });
    expect(viewer().setExplode.mock.calls.slice(-4).map(([f]) => f)).toEqual([0.2, 0.55, 1, 0.35]);
    expect(viewer().fitTo).toHaveBeenCalledTimes(1); // no refit while dragging
    act(() => { window.dispatchEvent(new Event('pointerup')); });
    expect(viewer().fitTo).toHaveBeenCalledTimes(1); // released away from 0: the camera stays

    fireEvent.pointerDown(input); // the next drag fits again, then a release at 0 frames the assembly
    fireEvent.change(input, { target: { value: '0' } });
    act(() => { window.dispatchEvent(new Event('pointerup')); });
    expect(viewer().fitTo).toHaveBeenCalledTimes(3);
    expect(fitBox(2)).toEqual([[0, 0, 0], [10, 10, 10]]);

    expect(fetch).not.toHaveBeenCalled();
    expect(mocks.mesh.mock.calls.length).toBe(loads);
    expect(viewer().setOccurrences).toHaveBeenCalledTimes(1); // nothing is rebuilt or re-read
  });

  it('fits once per run of keys, at its first change', async () => {
    await mount(sceneOf('r1', 2));
    const input = slider()!;
    fireEvent.keyUp(input, { key: 'Tab' }); // focusing changes nothing
    expect(viewer().fitTo).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: '5' } });
    fireEvent.change(input, { target: { value: '10' } });
    expect(viewer().fitTo).toHaveBeenCalledTimes(1);
    expect(fitBox(0)).toEqual(UNION);
    fireEvent.blur(input);
    fireEvent.change(input, { target: { value: '15' } });
    expect(viewer().fitTo).toHaveBeenCalledTimes(2);
  });
});
