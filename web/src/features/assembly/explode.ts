// 拆解视图 (exploded view), view only: each explode group moves radially from the assembly centre by a factor
// f in [0, 1]. Groups are the root's direct children (`scene.tree`); a single wrapper node with children is replaced
// by its children. Every leaf moves with its group (one level). Pure three.js math, no WebGL: the viewer passes each
// occurrence's world box at f = 0, the tests pass fixture boxes. Nothing here changes a record or sends a request.
// Contract: .trellis/spec/frontend/assistant-first-minutes.md.

import * as THREE from 'three';
import type { Scene, SceneNode } from '../../api/assemblies';
import { pathKey, underPath } from './model';

export type ExplodeOffset = [number, number, number];

/** At f = 1 a group moves SPREAD × max(its centre's distance from the assembly centre, MIN_REACH × the diagonal). */
const SPREAD = 1.5;
const MIN_REACH = 0.25;
/** A group whose centre lies closer than this share of the diagonal to the assembly centre is "centred". */
const CENTRED = 0.01;
/** AssemblyViewer's default (iso) view direction, from the target towards the camera. */
const ISO = new THREE.Vector3(1, -1, 0.8);

/** The explode groups: the root's direct children, or the children of a single wrapper node. */
export function explodeGroups(scene: Pick<Scene, 'tree'>): SceneNode[] {
  const { tree } = scene;
  return tree.length === 1 && tree[0].children.length > 0 ? tree[0].children : tree;
}

function unionOf(boxes: Iterable<THREE.Box3>): THREE.Box3 {
  const out = new THREE.Box3();
  for (const b of boxes) out.union(b);
  return out;
}

/** +0 for a zero (a direction component times f = 0 would give -0). */
const plain = (v: number) => (v === 0 ? 0 : v);

/** The largest extent axis of `size` as a unit vector (ties: x before y before z). */
function largestAxis(size: THREE.Vector3): THREE.Vector3 {
  if (size.x >= size.y && size.x >= size.z) return new THREE.Vector3(1, 0, 0);
  return size.y >= size.z ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1);
}

/**
 * The offset of every occurrence (keyed by `pathKey(path)`, in `scene.occurrences` order) at factor f, clamped to
 * [0, 1]; all zero at f = 0. `boxes` holds each occurrence's world box at f = 0, hidden and isolated ones included.
 * A group moves along normalize(its centre − the assembly centre); a centred group moves along the largest extent
 * axis, the k-th centred group (tree order) to + for even k and to − for odd k. Every occurrence of a group gets the
 * same offset; an occurrence outside every group, or of a group without any box, stays at zero.
 */
export function explodeOffsets(scene: Pick<Scene, 'tree' | 'occurrences'>, boxes: ReadonlyMap<string, THREE.Box3>, f: number): Map<string, ExplodeOffset> {
  const keys = scene.occurrences.map((o) => pathKey(o.path));
  const out = new Map<string, ExplodeOffset>(keys.map((k) => [k, [0, 0, 0]]));
  const t = Math.min(Math.max(f, 0), 1);
  const all = unionOf(keys.flatMap((k) => boxes.get(k) ?? []));
  if (t === 0 || all.isEmpty()) return out;
  const centre = all.getCenter(new THREE.Vector3());
  const size = all.getSize(new THREE.Vector3());
  const diagonal = size.length();
  const axis = largestAxis(size);
  let centred = 0;
  for (const group of explodeGroups(scene)) {
    const prefix = pathKey(group.path);
    const members = keys.filter((k) => underPath(k, prefix));
    const box = unionOf(members.flatMap((k) => boxes.get(k) ?? []));
    if (box.isEmpty()) continue;
    const away = box.getCenter(new THREE.Vector3()).sub(centre);
    const distance = away.length();
    const dir = distance < CENTRED * diagonal ? axis.clone().multiplyScalar(centred++ % 2 === 0 ? 1 : -1) : away.normalize();
    const step = dir.multiplyScalar(t * SPREAD * Math.max(distance, MIN_REACH * diagonal));
    for (const k of members) out.set(k, [plain(step.x), plain(step.y), plain(step.z)]);
  }
  return out;
}

/**
 * The box of the occurrences `include` keeps (all by default) at factor f: each world box moved by its offset.
 * Empty when none is kept. Offsets always come from every box, so hiding or isolating never moves the others.
 */
export function explodedBox(
  scene: Pick<Scene, 'tree' | 'occurrences'>,
  boxes: ReadonlyMap<string, THREE.Box3>,
  f: number,
  include: (key: string) => boolean = () => true,
): THREE.Box3 {
  const out = new THREE.Box3();
  for (const [key, [x, y, z]] of explodeOffsets(scene, boxes, f)) {
    const box = boxes.get(key);
    if (box && include(key)) out.union(box.clone().translate(new THREE.Vector3(x, y, z)));
  }
  return out;
}

/**
 * AssemblyViewer's fit framing applied to `box`: the camera on `dir` (from the target; the iso view by default) at
 * the distance where the box's bounding sphere fills the narrower field of view (× 1.1), near and far around it.
 * Updates the camera's projection and world matrices and returns the target (the box centre). Every point of the box
 * then projects inside NDC.
 */
export function fitCamera(camera: THREE.PerspectiveCamera, box: THREE.Box3, dir: THREE.Vector3 = ISO): THREE.Vector3 {
  const c = box.getCenter(new THREE.Vector3());
  const r = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1);
  const vertical = (camera.fov * Math.PI) / 180;
  const horizontal = 2 * Math.atan(Math.tan(vertical / 2) * camera.aspect);
  const dist = (r / Math.sin(Math.min(vertical, horizontal) / 2)) * 1.1;
  camera.position.copy(c).addScaledVector(dir.clone().normalize(), dist);
  camera.near = Math.max(dist / 1000, 0.01);
  camera.far = dist * 20;
  camera.updateProjectionMatrix();
  camera.lookAt(c);
  camera.updateMatrixWorld();
  return c;
}

/** True when the eight corners of every box project inside NDC [-1, 1] (x, y and depth) through the camera's current matrices. */
export function boxesInView(camera: THREE.Camera, boxes: Iterable<THREE.Box3>): boolean {
  const p = new THREE.Vector3();
  for (const box of boxes) {
    if (box.isEmpty()) continue;
    for (let i = 0; i < 8; i++) {
      p.set(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).project(camera);
      if (Math.abs(p.x) > 1 || Math.abs(p.y) > 1 || Math.abs(p.z) > 1) return false;
    }
  }
  return true;
}
