import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import type { Scene, SceneDefinition, SceneNode } from '../../api/assemblies';
import type { Matrix4 } from '../../api/engineering';
import { boxesInView, explodedBox, explodeGroups, explodeOffsets, fitCamera, type ExplodeOffset } from './explode';
import { pathKey, placementMatrix, underPath } from './model';

// Fixtures shaped as the server's `scene()` payload (`services/assemblies.py` `scene`): `tree` holds the root's direct
// children with `path` and `world` per node, `definitions` the unique part definitions with their bbox, `occurrences`
// one row per leaf in tree order. Each occurrence's world box is its definition's bbox through its world matrix,
// as the viewer measures it from the placed mesh.

interface DefSpec {
  name: string;
  min: [number, number, number];
  max: [number, number, number];
}

type NodeSpec =
  | { id: string; name: string; def: string; at: [number, number, number]; rotate?: [number, number, number] }
  | { id: string; name: string; at: [number, number, number]; children: NodeSpec[] };

function compose(a: Matrix4, b: Matrix4): Matrix4 {
  return a.map((row) => [0, 1, 2, 3].map((j) => row.reduce((sum, v, k) => sum + v * b[k][j], 0)));
}

function sceneOf(defs: Record<string, DefSpec>, specs: NodeSpec[], revision = 'rev-1'): Scene {
  const definitions: Record<string, SceneDefinition> = {};
  const occurrences: Scene['occurrences'] = [];
  const build = (s: NodeSpec, parentWorld: Matrix4, parentPath: string[], parentNames: string[]): SceneNode => {
    const transform = placementMatrix(s.at, 'def' in s ? s.rotate ?? [0, 0, 0] : [0, 0, 0]);
    const world = compose(parentWorld, transform);
    const path = [...parentPath, s.id];
    const names = [...parentNames, s.name];
    const base = { instance_id: s.id, name: s.name, transform, fixed: false, suppressed: false, placement: { mode: 'mate' }, display: {}, source_ref: null, update_available: null, path, world };
    if ('def' in s) {
      const d = defs[s.def];
      const bbox = { min: [...d.min], max: [...d.max], size: d.max.map((v, i) => v - d.min[i]) };
      definitions[s.def] ??= { part_id: `part-${s.def}`, number: `P-${s.def}`, name: d.name, rev_no: 1, label: 'A', glb_sha: null, mesh_sha: `mesh-${s.def}`, bbox, material: null };
      occurrences.push({ path, names, part_key: s.def, world });
      return { ...base, definition: { kind: 'part', id: s.def, part_id: `part-${s.def}`, number: `P-${s.def}`, name: d.name, rev_no: 1, label: 'A', mesh_sha: `mesh-${s.def}`, bbox, material: null }, children: [] };
    }
    const children = s.children.map((c) => build(c, world, path, names));
    return { ...base, definition: { kind: 'assembly', id: `asm-rev-${s.id}`, assembly_id: `asm-${s.id}`, number: null, name: s.name, rev_no: 1, label: null }, children };
  };
  const identity = placementMatrix([0, 0, 0], [0, 0, 0]);
  const tree = specs.map((s) => build(s, identity, [], []));
  return { revision_id: revision, tree, definitions, occurrences };
}

function boxesOf(scene: Scene): Map<string, THREE.Box3> {
  const out = new Map<string, THREE.Box3>();
  for (const o of scene.occurrences) {
    const bbox = scene.definitions[o.part_key].bbox!;
    const m = new THREE.Matrix4();
    const w = o.world;
    m.set(w[0][0], w[0][1], w[0][2], w[0][3], w[1][0], w[1][1], w[1][2], w[1][3], w[2][0], w[2][1], w[2][2], w[2][3], 0, 0, 0, 1);
    out.set(pathKey(o.path), new THREE.Box3(new THREE.Vector3(...bbox.min), new THREE.Vector3(...bbox.max)).applyMatrix4(m));
  }
  return out;
}

/** Plate, column and cap: three top-level parts, the column at the assembly centre. */
function stack(): Scene {
  return sceneOf(
    {
      plate: { name: 'Base plate', min: [-100, -100, 0], max: [100, 100, 10] },
      column: { name: 'Column', min: [-20, -20, 0], max: [20, 20, 100] },
      cap: { name: 'Cap', min: [-30, -30, 0], max: [30, 30, 10] },
    },
    [
      { id: 'I-1', name: 'Base plate', def: 'plate', at: [0, 0, 0] },
      { id: 'I-2', name: 'Column', def: 'column', at: [0, 0, 10] },
      { id: 'I-3', name: 'Cap', def: 'cap', at: [0, 0, 110] },
    ],
  );
}

/** One large group at the centre (a two-part housing sub-assembly) and one small part off-centre on +x, inside the
 * housing's extents and turned 90° about z. */
function asymmetric(): Scene {
  return sceneOf(
    {
      half: { name: 'Housing half', min: [-100, -40, 0], max: [100, 40, 30] },
      pin: { name: 'Pin block', min: [-10, -5, -10], max: [10, 5, 10] },
    },
    [
      { id: 'I-1', name: 'Housing', at: [0, 0, 0], children: [
        { id: 'I-1', name: 'Lower half', def: 'half', at: [0, 0, 0] },
        { id: 'I-2', name: 'Upper half', def: 'half', at: [0, 0, 30] },
      ] },
      { id: 'I-2', name: 'Pin block', def: 'pin', at: [80, 0, 30], rotate: [0, 0, 90] },
    ],
  );
}

/** Three blocks placed off-axis, so every group's direction is oblique. */
function scattered(): Scene {
  return sceneOf(
    { block: { name: 'Block', min: [-10, -10, -10], max: [10, 10, 10] } },
    [
      { id: 'I-1', name: 'Block 1', def: 'block', at: [0, 0, 0] },
      { id: 'I-2', name: 'Block 2', def: 'block', at: [100, 50, 0] },
      { id: 'I-3', name: 'Block 3', def: 'block', at: [-40, 120, 20] },
    ],
  );
}

const DRIVE: Record<string, DefSpec> = {
  base: { name: 'Base', min: [-50, -50, 0], max: [50, 50, 20] },
  post: { name: 'Post', min: [-10, -10, 0], max: [10, 10, 40] },
};
const BASE: NodeSpec = { id: 'I-1', name: 'Base', def: 'base', at: [0, 0, 0] };
const POSTS: NodeSpec = { id: 'I-2', name: 'Posts', at: [0, 0, 20], children: [
  { id: 'I-1', name: 'Post 1', def: 'post', at: [-30, 0, 0] },
  { id: 'I-2', name: 'Post 2', def: 'post', at: [30, 0, 0] },
] };

const vec = (o: ExplodeOffset | undefined) => new THREE.Vector3(...(o ?? [NaN, NaN, NaN]));
const centreOf = (b: THREE.Box3) => b.getCenter(new THREE.Vector3());
const unionOf = (bs: Iterable<THREE.Box3>) => [...bs].reduce((u, b) => u.union(b), new THREE.Box3());

/** The viewer's camera (`AssemblyViewer`): 30° vertical field of view, +z up. */
function viewerCamera(aspect: number): THREE.PerspectiveCamera {
  const camera = new THREE.PerspectiveCamera(30, aspect, 0.1, 1e6);
  camera.up.set(0, 0, 1);
  return camera;
}

/** Each occurrence's box at factor f. */
function placed(scene: Scene, boxes: Map<string, THREE.Box3>, f: number): THREE.Box3[] {
  const offsets = explodeOffsets(scene, boxes, f);
  return [...boxes].map(([k, b]) => b.clone().translate(vec(offsets.get(k))));
}

describe('explode offsets', () => {
  it('is the identity at f = 0 (no -0, every occurrence listed in scene order)', () => {
    for (const scene of [stack(), asymmetric(), scattered()]) {
      const boxes = boxesOf(scene);
      const offsets = explodeOffsets(scene, boxes, 0);
      expect([...offsets.keys()]).toEqual(scene.occurrences.map((o) => pathKey(o.path)));
      for (const o of offsets.values()) {
        expect(o).toEqual([0, 0, 0]);
        expect(o.every((v) => Object.is(v, 0))).toBe(true);
      }
      expect(explodedBox(scene, boxes, 0).equals(unionOf(boxes.values()))).toBe(true);
    }
  });

  it('moves each top-level node from the assembly centre by f × 1.5 × max(distance, a quarter of the diagonal)', () => {
    const scene = stack();
    const boxes = boxesOf(scene);
    // Plate z 0-10, column 10-110, cap 110-120: centre (0, 0, 60), size 200 × 200 × 120.
    const reach = 1.5 * 0.25 * Math.hypot(200, 200, 120);
    const at1 = explodeOffsets(scene, boxes, 1);
    expect(at1.get('I-1')![2]).toBeCloseTo(-reach, 9);
    expect(at1.get('I-3')![2]).toBeCloseTo(reach, 9);
    expect(at1.get('I-1')!.slice(0, 2)).toEqual([0, 0]);
    expect(at1.get('I-3')!.slice(0, 2)).toEqual([0, 0]);
    // Linear in f.
    const at04 = explodeOffsets(scene, boxes, 0.4);
    for (const [k, o] of at1) expect(vec(at04.get(k)).distanceTo(vec(o).multiplyScalar(0.4))).toBeLessThan(1e-9);
    // f is clamped to [0, 1].
    expect(explodeOffsets(scene, boxes, 3)).toEqual(at1);
    expect(explodeOffsets(scene, boxes, -1)).toEqual(explodeOffsets(scene, boxes, 0));
  });

  it('points every group along normalize(its centre − the assembly centre), the distance winning when it is longer', () => {
    for (const scene of [scattered(), asymmetric()]) {
      const boxes = boxesOf(scene);
      const all = unionOf(boxes.values());
      const c = centreOf(all);
      const diagonal = all.getSize(new THREE.Vector3()).length();
      const offsets = explodeOffsets(scene, boxes, 0.6);
      for (const g of explodeGroups(scene)) {
        const prefix = pathKey(g.path);
        const away = centreOf(unionOf([...boxes].filter(([k]) => underPath(k, prefix)).map(([, b]) => b))).sub(c);
        if (away.length() < 0.01 * diagonal) continue; // the centred housing: next test
        const o = vec(offsets.get(scene.occurrences.find((x) => underPath(pathKey(x.path), prefix))!.path.join('/')));
        expect(o.clone().normalize().dot(away.clone().normalize())).toBeCloseTo(1, 9);
        expect(o.length()).toBeCloseTo(0.6 * 1.5 * Math.max(away.length(), 0.25 * diagonal), 9);
      }
    }
    // The pin block is 80 from the centre, longer than a quarter of the 223.6 diagonal: the distance decides.
    const scene = asymmetric();
    expect(vec(explodeOffsets(scene, boxesOf(scene), 1).get('I-2')).distanceTo(new THREE.Vector3(120, 0, 0))).toBeLessThan(1e-9);
  });

  it('moves a centred group along the largest extent axis, alternating the sign by the centred groups’ order', () => {
    // The column sits at the centre; x and y tie at 200, so x wins; the first centred group goes +.
    const scene = stack();
    const reach = 1.5 * 0.25 * Math.hypot(200, 200, 120);
    const col = explodeOffsets(scene, boxesOf(scene), 1).get('I-2')!;
    expect(col[0]).toBeCloseTo(reach, 9);
    expect(col.slice(1)).toEqual([0, 0]);
    // Two coaxial parts at the centre: the second one goes the other way.
    const coaxial = sceneOf(
      { shaft: { name: 'Shaft', min: [-5, -5, -60], max: [5, 5, 60] }, ring: { name: 'Ring', min: [-20, -20, -5], max: [20, 20, 5] } },
      [{ id: 'I-1', name: 'Shaft', def: 'shaft', at: [0, 0, 0] }, { id: 'I-2', name: 'Ring', def: 'ring', at: [0, 0, 0] }],
    );
    const o = explodeOffsets(coaxial, boxesOf(coaxial), 1);
    const k = 1.5 * 0.25 * Math.hypot(40, 40, 120);
    expect(o.get('I-1')![2]).toBeCloseTo(k, 9);
    expect(o.get('I-2')![2]).toBeCloseTo(-k, 9);
  });

  it('groups by scene.tree; a single wrapper node is replaced by its children; leaves move with their group', () => {
    const flat = sceneOf(DRIVE, [BASE, POSTS]);
    const wrapped = sceneOf(DRIVE, [{ id: 'I-1', name: 'Drive', at: [0, 0, 0], children: [BASE, POSTS] }]);
    expect(explodeGroups(flat).map((n) => pathKey(n.path))).toEqual(['I-1', 'I-2']);
    expect(explodeGroups(wrapped).map((n) => pathKey(n.path))).toEqual(['I-1/I-1', 'I-1/I-2']);
    const a = explodeOffsets(flat, boxesOf(flat), 1);
    const b = explodeOffsets(wrapped, boxesOf(wrapped), 1);
    // The posts sub-assembly is one group: both posts get its offset (one level only).
    expect(a.get('I-2/I-1')).toEqual(a.get('I-2/I-2'));
    expect(a.get('I-2/I-1')![2]).toBeGreaterThan(0);
    expect(a.get('I-1')![2]).toBeLessThan(0);
    // Wrapping the same parts in one node changes nothing.
    expect([...b.values()]).toEqual([...a.values()]);
    // One top-level part without children is its own group, not unwrapped.
    expect(explodeGroups(sceneOf(DRIVE, [BASE])).map((n) => pathKey(n.path))).toEqual(['I-1']);
    // A top-level sub-assembly beside a part keeps its children together (the root is not unwrapped).
    const sub = asymmetric();
    const s = explodeOffsets(sub, boxesOf(sub), 1);
    expect(s.get('I-1/I-1')).toEqual(s.get('I-1/I-2'));
  });

  it('ignores hidden and isolated state: offsets come from every box, explodedBox filters only what it measures', () => {
    const scene = stack();
    const boxes = boxesOf(scene);
    const before = new Map([...boxes].map(([k, b]) => [k, b.clone()]));
    const sceneCopy = structuredClone(scene);
    const all = explodeOffsets(scene, boxes, 1);
    // Hide the cap: the plate and column keep their offsets; the box measures them only.
    const shown = explodedBox(scene, boxes, 1, (k) => k !== 'I-3');
    expect(shown.equals(unionOf(['I-1', 'I-2'].map((k) => boxes.get(k)!.clone().translate(vec(all.get(k))))))).toBe(true);
    // Isolate the column: it keeps the offset it has in the whole assembly (no re-centring).
    const isolated = explodedBox(scene, boxes, 1, (k) => underPath(k, 'I-2'));
    expect(isolated.equals(boxes.get('I-2')!.clone().translate(vec(all.get('I-2'))))).toBe(true);
    expect(explodedBox(scene, boxes, 1, () => false).isEmpty()).toBe(true);
    // View only: neither the scene nor the boxes change.
    for (const [k, b] of boxes) expect(b.equals(before.get(k)!)).toBe(true);
    expect(scene).toEqual(sceneCopy);
  });

  it('gives the same offsets for the same input (a fresh scene, boxes inserted in another order)', () => {
    const scene = asymmetric();
    const first = [...explodeOffsets(scene, boxesOf(scene), 0.7)];
    const again = [...explodeOffsets(scene, boxesOf(scene), 0.7)];
    const reversed = [...explodeOffsets(asymmetric(), new Map([...boxesOf(asymmetric())].reverse()), 0.7)];
    expect(again).toEqual(first);
    expect(reversed).toEqual(first);
  });

  it('keeps an occurrence without a box at its group offset, and stays at zero when nothing has a box', () => {
    const scene = sceneOf(DRIVE, [BASE, POSTS]);
    const boxes = boxesOf(scene);
    boxes.delete('I-2/I-2'); // its mesh failed to load
    const o = explodeOffsets(scene, boxes, 1);
    expect(o.get('I-2/I-2')).toEqual(o.get('I-2/I-1'));
    expect([...explodeOffsets(scene, new Map(), 1).values()]).toEqual([[0, 0, 0], [0, 0, 0], [0, 0, 0]]);
  });
});

describe('explode camera fit', () => {
  const ASPECTS = { desktop: 1440 / 900, phone: 390 / 640 };

  it('the f = 0 ∪ f = 1 box holds the box at every f; the f = 1 box alone misses the large centred group at 0.4', () => {
    const scene = asymmetric();
    const boxes = boxesOf(scene);
    const fitBox = explodedBox(scene, boxes, 0).union(explodedBox(scene, boxes, 1));
    for (let i = 0; i <= 20; i++) expect(fitBox.containsBox(explodedBox(scene, boxes, i / 20))).toBe(true);
    // The housing is centred and moves +x by 0.4 × 83.9; its -x end leaves the f = 1 box.
    expect(explodedBox(scene, boxes, 1).containsBox(explodedBox(scene, boxes, 0.4))).toBe(false);
  });

  for (const [name, aspect] of Object.entries(ASPECTS)) {
    it(`keeps every occurrence box inside NDC at 0, 0.4 and 1.0 after the union fit (${name})`, () => {
      for (const scene of [asymmetric(), stack(), scattered()]) {
        const boxes = boxesOf(scene);
        const camera = viewerCamera(aspect);
        // Drag start: fit once on the union of the f = 0 and f = 1 boxes, then drag without refitting.
        fitCamera(camera, explodedBox(scene, boxes, 0).union(explodedBox(scene, boxes, 1)));
        for (const f of [0, 0.4, 1]) expect(boxesInView(camera, placed(scene, boxes, f))).toBe(true);
        // The same holds from another view direction (front).
        fitCamera(camera, explodedBox(scene, boxes, 0).union(explodedBox(scene, boxes, 1)), new THREE.Vector3(0, -1, 0));
        for (const f of [0, 0.4, 1]) expect(boxesInView(camera, placed(scene, boxes, f))).toBe(true);
      }
    });

    it(`keeps every occurrence box inside NDC at 0.4 after the 拆解 button (${name})`, () => {
      const scene = asymmetric();
      const boxes = boxesOf(scene);
      const camera = viewerCamera(aspect);
      fitCamera(camera, explodedBox(scene, boxes, 0)); // the view as opened
      // The button sets 0.4 and fits on the same union.
      fitCamera(camera, explodedBox(scene, boxes, 0).union(explodedBox(scene, boxes, 1)));
      expect(boxesInView(camera, placed(scene, boxes, 0.4))).toBe(true);
    });
  }

  it('boxesInView fails a box outside the frustum and one behind the camera', () => {
    const camera = viewerCamera(1.6);
    const box = new THREE.Box3(new THREE.Vector3(-10, -10, -10), new THREE.Vector3(10, 10, 10));
    const target = fitCamera(camera, box);
    expect(target.toArray()).toEqual([0, 0, 0]);
    expect(boxesInView(camera, [box])).toBe(true);
    expect(boxesInView(camera, [box.clone().translate(new THREE.Vector3(0, 0, 500))])).toBe(false);
    expect(boxesInView(camera, [box.clone().translate(camera.position.clone().multiplyScalar(2))])).toBe(false);
    expect(boxesInView(camera, [new THREE.Box3()])).toBe(true);
  });
});
