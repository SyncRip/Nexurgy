// @vitest-environment jsdom
// 11-27-ux-first-minutes AC11 / AC12 (拆解视图) in the viewer itself: each mesh is drawn at translate(offset) × its
// base matrix, f = 0 restores the base exactly, hiding or isolating never moves the others, explodedBounds measures
// what fit() frames without moving anything, and fitTo keeps the viewing direction with every box in view. The
// renderer is a stub (no WebGL in jsdom); everything else is the real three.js scene.
import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import type { Scene } from '../../api/assemblies';
import type { MeshDoc } from '../../three/viewer';
import { AssemblyViewer } from './AssemblyViewer';
import { boxesInView, explodedBox, explodeOffsets } from './explode';

vi.mock('three', async (orig) => {
  const three = await orig<typeof import('three')>();
  class WebGLRenderer {
    domElement = document.createElement('canvas');
    outputColorSpace = '';
    setPixelRatio() {}
    setSize() {}
    render() {}
    dispose() {}
    forceContextLoss() {}
  }
  return { ...three, WebGLRenderer };
});

// one definition whose mesh spans (0, 0, 0)-(10, 10, 10)
const cube: MeshDoc = { bbox: {}, edges: [], faces: [
  { id: 1, surface: 'plane', center: [5, 5, 5], area: 1, positions: [0, 0, 0, 10, 0, 0, 0, 10, 10, 10, 10, 10], indices: [0, 1, 2, 1, 3, 2] },
] };
const at = (x: number, y: number, z: number) => [[1, 0, 0, x], [0, 1, 0, y], [0, 0, 1, z], [0, 0, 0, 1]];
// the cap is turned 90° about z, so translate × base and base × translate differ
const place = { base: at(0, 0, 0), column: at(0, 0, 20), cap: [[0, -1, 0, 30], [1, 0, 0, 0], [0, 0, 1, 40], [0, 0, 0, 1]] };
const scene: Scene = {
  revision_id: 'r1',
  tree: Object.entries(place).map(([id, world]) => ({ id, name: id, path: [id], world, children: [] }) as unknown as Scene['tree'][number]),
  definitions: {},
  occurrences: Object.entries(place).map(([id, world]) => ({ path: [id], names: [id], part_key: 'A', world })),
};
const matrix = (m: number[][]) => new THREE.Matrix4().set(...(m.flat() as Parameters<THREE.Matrix4['set']>));
const boxes = new Map(Object.entries(place).map(([id, m]) => [id, new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(10, 10, 10))
  .applyMatrix4(matrix(m))]));

type Inside = { meshes: THREE.Mesh[]; camera: THREE.PerspectiveCamera; controls: { target: THREE.Vector3 } };
function viewer(layout: boolean = true) {
  const v = new AssemblyViewer(document.createElement('div'), { theme: 'light' });
  v.setOccurrences(new Map([['A', cube]]), scene.occurrences.map((o) => ({ key: o.path[0], partKey: 'A', world: o.world })),
    { fit: true, layout: layout ? scene : undefined });
  return { v, inside: v as unknown as Inside };
}
const translation = (m: THREE.Mesh) => new THREE.Vector3().setFromMatrixPosition(m.matrixWorld).toArray();
const positions = (inside: Inside) => Object.fromEntries(inside.meshes.map((m) => [m.userData.key as string, translation(m)]));
const near = (a: number[], b: number[]) => a.forEach((x, i) => expect(x).toBeCloseTo(b[i], 9));

describe('AssemblyViewer 拆解视图', () => {
  it('draws each mesh at translate(offset) × base, and f = 0 restores the base exactly', () => {
    const { v, inside } = viewer();
    const base = positions(inside);
    v.setExplode(0.4);
    const offsets = explodeOffsets(scene, boxes, 0.4);
    for (const [key, p] of Object.entries(positions(inside))) near(p, base[key].map((x, i) => x + offsets.get(key)![i]));
    expect(Object.values(positions(inside)).some((p, i) => p[2] !== Object.values(base)[i][2])).toBe(true);
    v.setExplode(0);
    expect(positions(inside)).toEqual(base);
    for (const m of inside.meshes) expect(m.matrix.equals(m.userData.base as THREE.Matrix4)).toBe(true);
    v.setExplode(7); // clamped to 1
    const full = explodeOffsets(scene, boxes, 1);
    for (const [key, p] of Object.entries(positions(inside))) near(p, base[key].map((x, i) => x + full.get(key)![i]));
    v.dispose();
  });

  it('never moves the others when one is hidden or isolated, and measures only what fit() frames', () => {
    const { v, inside } = viewer();
    v.setExplode(1);
    const all = positions(inside);
    v.setHidden(new Set(['cap']));
    v.setExplode(0.5);
    v.setExplode(1);
    expect(positions(inside)).toEqual(all);
    const shown = v.explodedBounds(1)!;
    expect(shown.equals(explodedBox(scene, boxes, 1, (k) => k !== 'cap'))).toBe(true);
    v.setHidden(new Set());
    v.setIsolated('column');
    expect(positions(inside)).toEqual(all);
    expect(v.explodedBounds(0)!.equals(boxes.get('column')!)).toBe(true);
    v.setIsolated(null);
    // measuring never moves anything; the measured box is the moved meshes' box
    v.setExplode(0.4);
    const before = positions(inside);
    const measured = v.explodedBounds(0.4)!;
    expect(positions(inside)).toEqual(before);
    const drawn = new THREE.Box3();
    for (const m of inside.meshes) drawn.union(new THREE.Box3().setFromObject(m));
    near(measured.min.toArray(), drawn.min.toArray());
    near(measured.max.toArray(), drawn.max.toArray());
    v.dispose();
  });

  it('moves nothing without a layout (the saved-preview snapshot path)', () => {
    const { v, inside } = viewer(false);
    const base = positions(inside);
    v.setExplode(1);
    expect(positions(inside)).toEqual(base);
    expect(v.explodedBounds(1)!.equals(v.explodedBounds(0)!)).toBe(true);
    v.dispose();
  });

  it('fits the union of the f = 0 and f = 1 boxes from the current direction, every box in view at 0, 0.4 and 1', () => {
    const { v, inside } = viewer();
    v.setView('front');
    const union = v.explodedBounds(0)!.union(v.explodedBounds(1)!);
    v.fitTo(union);
    const dir = inside.camera.position.clone().sub(inside.controls.target).normalize();
    near(dir.toArray(), [0, -1, 0]);
    near(inside.controls.target.toArray(), union.getCenter(new THREE.Vector3()).toArray());
    for (const f of [0, 0.4, 1]) {
      v.setExplode(f);
      expect(boxesInView(inside.camera, inside.meshes.map((m) => new THREE.Box3().setFromObject(m)))).toBe(true);
    }
    v.dispose();
  });

  it('frames its automatic fit again when the canvas narrows, never after the person moved the camera (R17-17)', () => {
    const size = { w: 800, h: 400 };
    const host = document.createElement('div');
    Object.defineProperty(host, 'clientWidth', { get: () => size.w });
    Object.defineProperty(host, 'clientHeight', { get: () => size.h });
    const v = new AssemblyViewer(host, { theme: 'light' });
    const inside = v as unknown as Inside & { controls: THREE.EventDispatcher<{ start: object }> & { target: THREE.Vector3 }; resize(): void };
    v.setOccurrences(new Map([['A', cube]]), scene.occurrences.map((o) => ({ key: o.path[0], partKey: 'A', world: o.world })),
      { fit: true, layout: scene });
    expect(boxesInView(inside.camera, boxes.values())).toBe(true);
    const dir = inside.camera.position.clone().sub(inside.controls.target).normalize();
    // the stage's view narrows after the fit (a late part list): the same framing for the new aspect, same direction
    Object.assign(size, { w: 200, h: 700 });
    inside.resize();
    expect(inside.camera.aspect).toBeCloseTo(200 / 700, 9);
    expect(boxesInView(inside.camera, boxes.values())).toBe(true);
    near(inside.camera.position.clone().sub(inside.controls.target).normalize().toArray(), dir.toArray());
    // the person turns or zooms: the camera is theirs, a resize keeps it
    inside.controls.dispatchEvent({ type: 'start' });
    const kept = inside.camera.position.clone();
    Object.assign(size, { w: 900, h: 300 });
    inside.resize();
    expect(inside.camera.position.toArray()).toEqual(kept.toArray());
    // a new automatic fit frames again on resize; a picked view does not
    v.fit();
    Object.assign(size, { w: 200, h: 700 });
    inside.resize();
    expect(boxesInView(inside.camera, boxes.values())).toBe(true);
    v.setView('front');
    const front = inside.camera.position.clone();
    Object.assign(size, { w: 900, h: 300 });
    inside.resize();
    expect(inside.camera.position.toArray()).toEqual(front.toArray());
    v.dispose();
  });
});
