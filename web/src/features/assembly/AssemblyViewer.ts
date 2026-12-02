// Assembly viewport: one mesh per unique part definition (its mesh_json: mm, +Z up), instanced per leaf
// occurrence with the leaf's world transform (never merged into one mesh). Click picks a leaf; selection,
// hide and isolate work on path prefixes, so a sub-assembly node acts on all its leaves.
//
// Colors come from the assembly revision's resolved appearance (definitions plus occurrence overrides, faces as
// geometry groups); materials are shared per (sRGB, alpha). A definition without an appearance shows a legacy
// display color from the theme palette. The theme changes only edges, selection, ghost and legacy colors.
// Selection is an overlay (a translucent tint and highlighted edges) that never replaces the appearance material,
// so a selected instance shows the color just given to it; isolation swaps in the ghost material and restores it.
//
// 拆解视图 (view only, explode.ts): each mesh keeps its world transform as its base matrix (userData.base) and is drawn
// at translate(offset) × base for the factor set by setExplode. Offsets come from every occurrence's box at f = 0, so
// selection, hide and isolate (keys) are untouched and never move the others. explodedBounds measures a factor's box
// without moving anything; fitTo frames a given box from the current viewing direction.
//
// An automatic framing (fit, fitTo) is framed again when the canvas changes size (R17-17: a stage view that narrowed
// after its fit cut the model at the sides), until the person moves the camera or picks a view.

import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import type { AssemblyAppearanceView } from '../../api/appearance';
import type { Scene } from '../../api/assemblies';
import type { Matrix4 } from '../../api/engineering';
import type { MeshDoc } from '../../three/viewer';
import { colorOf } from '../appearance/color';
import { faceRanges, groupSignature, legacyIndex, occurrencePaint, paintLayout, type FaceRanges, type PaintLayout, type PaintSlot } from '../appearance/paint';
import { explodedBox, explodeOffsets, fitCamera } from './explode';
import { underPath } from './model';

/** What the 拆解视图 offsets are computed from: the scene payload's tree and occurrences. */
export type ExplodeLayout = Pick<Scene, 'tree' | 'occurrences'>;

export interface ViewerOccurrence {
  key: string; // path key
  partKey: string;
  world: Matrix4;
}

type Theme = 'dark' | 'light';

/** `colors`: the legacy display palette of definitions without an appearance (display only, never stored). */
const PALETTE: Record<Theme, { edge: number; select: number; colors: number[] }> = {
  light: { edge: 0x3b4450, select: 0xe0671f, colors: [0xa9b4c2, 0x9fb7a5, 0xc2b19a, 0xa6a9c9, 0xb9a3b4, 0x9cbcc4, 0xc6c0a0] },
  dark: { edge: 0x10141a, select: 0xff8a3d, colors: [0x7f8b9a, 0x78917f, 0x9a8a72, 0x7f82a2, 0x92798d, 0x739399, 0x9c9676] },
};

interface DefinitionGeometry {
  faces: THREE.BufferGeometry;
  edges: THREE.BufferGeometry | null;
  ranges: FaceRanges;
  /** Group layouts over the same buffers (keyed by groupSignature); occurrences share them. */
  variants: Map<string, THREE.BufferGeometry>;
}

function geometryOf(doc: MeshDoc): DefinitionGeometry {
  let nVerts = 0;
  let nIdx = 0;
  for (const f of doc.faces) {
    nVerts += f.positions.length / 3;
    nIdx += f.indices.length;
  }
  const pos = new Float32Array(nVerts * 3);
  const idx = new Uint32Array(nIdx);
  let vo = 0;
  let io = 0;
  for (const f of doc.faces) {
    pos.set(f.positions, vo * 3);
    for (let i = 0; i < f.indices.length; i++) idx[io + i] = f.indices[i] + vo;
    vo += f.positions.length / 3;
    io += f.indices.length;
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setIndex(new THREE.BufferAttribute(idx, 1));
  g.computeVertexNormals();
  g.computeBoundingBox();
  g.computeBoundingSphere();
  let edges: THREE.BufferGeometry | null = null;
  const segs: number[] = [];
  for (const e of doc.edges ?? []) {
    if (e.seam || e.points.length < 2) continue;
    for (let i = 0; i + 1 < e.points.length; i++) segs.push(...e.points[i], ...e.points[i + 1]);
  }
  if (segs.length) {
    edges = new THREE.BufferGeometry();
    edges.setAttribute('position', new THREE.BufferAttribute(new Float32Array(segs), 3));
  }
  return { faces: g, edges, ranges: faceRanges(doc), variants: new Map() };
}

/** The same index and attributes as `g.faces`, drawn in the layout's groups. */
function variantOf(g: DefinitionGeometry, layout: PaintLayout): THREE.BufferGeometry {
  const sig = groupSignature(layout);
  let v = g.variants.get(sig);
  if (!v) {
    v = new THREE.BufferGeometry();
    v.setIndex(g.faces.index);
    for (const name of ['position', 'normal']) v.setAttribute(name, g.faces.getAttribute(name));
    v.boundingBox = g.faces.boundingBox?.clone() ?? null;
    v.boundingSphere = g.faces.boundingSphere?.clone() ?? null;
    for (const gr of layout.groups) v.addGroup(gr.start, gr.count, gr.materialIndex);
    g.variants.set(sig, v);
  }
  return v;
}

function toMatrix(m: Matrix4): THREE.Matrix4 {
  const out = new THREE.Matrix4();
  out.set(m[0][0], m[0][1], m[0][2], m[0][3], m[1][0], m[1][1], m[1][2], m[1][3], m[2][0], m[2][1], m[2][2], m[2][3], 0, 0, 0, 1);
  return out;
}

export class AssemblyViewer {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(30, 1, 0.1, 1e6);
  private controls: OrbitControls;
  private root = new THREE.Group();
  private grid: THREE.GridHelper | null = null;
  private gridVisible = true;
  private edgesVisible = true;
  private theme: Theme;
  private geoms = new Map<string, DefinitionGeometry>();
  /** Shared body materials: `srgb|opacity` for appearance colors, `legacy:<palette index>` for display colors. */
  private mats = new Map<string, THREE.MeshStandardMaterial>();
  private appearance: AssemblyAppearanceView | null = null;
  private selectMat: THREE.MeshBasicMaterial;
  private ghostMat: THREE.MeshStandardMaterial;
  private edgeMat: THREE.LineBasicMaterial;
  private selectEdgeMat: THREE.LineBasicMaterial;
  private meshes: THREE.Mesh[] = [];
  private selected: string | null = null;
  private hidden = new Set<string>();
  private isolated: string | null = null;
  /** 拆解视图: the factor shown (0-1), the layout its groups come from (none: nothing moves), each mesh's box at f = 0. */
  private explode = 0;
  private layout: ExplodeLayout | null = null;
  private baseBoxes = new Map<string, THREE.Box3>();
  /** The box of the last automatic framing, framed again on resize; null once the person moved the camera or picked a view. */
  private autoFit: THREE.Box3 | null = null;
  private ro: ResizeObserver;
  private frame = 0;
  private disposed = false;
  private down: { x: number; y: number } | null = null;
  private raycaster = new THREE.Raycaster();
  onPick: (key: string | null) => void = () => {};

  constructor(private host: HTMLElement, opts: { theme: Theme }) {
    this.theme = opts.theme;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.domElement.className = 'asm-canvas';
    host.appendChild(this.renderer.domElement);
    this.camera.up.set(0, 0, 1);
    this.camera.position.set(300, -300, 240);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a929c, 1.8));
    const key = new THREE.DirectionalLight(0xffffff, 1.2);
    key.position.set(-0.4, 0.7, 0.2);
    this.camera.add(key);
    this.scene.add(this.camera, this.root);
    const p = PALETTE[this.theme];
    this.selectMat = new THREE.MeshBasicMaterial({ color: p.select, transparent: true, opacity: 0.3, depthWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -3 });
    this.ghostMat = new THREE.MeshStandardMaterial({ color: p.colors[0], transparent: true, opacity: 0.12, depthWrite: false, side: THREE.DoubleSide });
    this.edgeMat = new THREE.LineBasicMaterial({ color: p.edge });
    this.selectEdgeMat = new THREE.LineBasicMaterial({ color: p.select });
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.screenSpacePanning = true;
    this.controls.addEventListener('change', () => this.requestRender());
    this.controls.addEventListener('start', () => {
      this.autoFit = null; // the person's camera from now on
    });
    const el = this.renderer.domElement;
    el.addEventListener('pointerdown', this.onDown);
    el.addEventListener('pointerup', this.onUp);
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(host);
    this.resize();
  }

  setTheme(theme: Theme) {
    this.theme = theme;
    const p = PALETTE[theme];
    this.selectMat.color.setHex(p.select);
    this.ghostMat.color.setHex(p.colors[0]);
    this.edgeMat.color.setHex(p.edge);
    this.selectEdgeMat.color.setHex(p.select);
    for (const m of this.mats.values()) {
      const legacy = m.userData.legacy as number | null;
      if (legacy !== null) m.color.setHex(p.colors[legacy]);
    }
    this.requestRender();
  }

  /** Show a resolved assembly appearance (null: none; every part shows its legacy display color). */
  setAppearance(view: AssemblyAppearanceView | null) {
    this.appearance = view;
    for (const m of this.meshes) this.paint(m);
    this.applyState();
  }

  private material(slot: PaintSlot, partKey: string): THREE.MeshStandardMaterial {
    const p = PALETTE[this.theme];
    const legacy = slot.legacy ? legacyIndex(partKey, p.colors.length) : null;
    const key = legacy === null ? slot.key : `legacy:${legacy}`;
    let m = this.mats.get(key);
    if (!m) {
      const translucent = slot.opacity < 1;
      m = new THREE.MeshStandardMaterial({
        color: slot.srgb ? colorOf(slot.srgb) : p.colors[legacy ?? 0],
        roughness: 0.6, metalness: 0, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
        transparent: translucent, opacity: slot.opacity, depthWrite: !translucent,
      });
      m.userData.legacy = legacy;
      this.mats.set(key, m);
    }
    return m;
  }

  /** Lay the occurrence's resolved appearance onto its mesh; kept in userData.paint for applyState. */
  private paint(mesh: THREE.Mesh) {
    const { key, partKey } = mesh.userData as { key: string; partKey: string };
    const g = this.geoms.get(partKey)!;
    const layout = paintLayout(occurrencePaint(this.appearance, partKey, key), g.ranges);
    const mats = layout.slots.map((s) => this.material(s, partKey));
    mesh.geometry = mats.length === 1 ? g.faces : variantOf(g, layout);
    mesh.userData.paint = mats.length === 1 ? mats[0] : mats;
  }

  /** Replace the displayed occurrences. `docs` holds each definition's mesh_json (missing ones are skipped). `layout`
   * (the scene's tree and occurrences) enables 拆解视图; the current factor is kept and applied to the new meshes. */
  setOccurrences(docs: ReadonlyMap<string, MeshDoc>, occurrences: ViewerOccurrence[], opts: { fit?: boolean; layout?: ExplodeLayout } = {}) {
    for (const m of this.meshes) this.root.remove(m);
    this.meshes = [];
    this.layout = opts.layout ?? null;
    for (const [key, doc] of docs) if (!this.geoms.has(key)) this.geoms.set(key, geometryOf(doc));
    for (const o of occurrences) {
      const g = this.geoms.get(o.partKey);
      if (!g) continue;
      const mesh = new THREE.Mesh(g.faces);
      mesh.matrixAutoUpdate = false;
      const base = toMatrix(o.world);
      mesh.matrix.copy(base);
      // The selection overlay draws the whole definition with one material, over the painted mesh.
      const tint = new THREE.Mesh(g.faces, this.selectMat);
      tint.raycast = () => {};
      mesh.add(tint);
      const lines = g.edges ? new THREE.LineSegments(g.edges, this.edgeMat) : null;
      if (lines) {
        lines.raycast = () => {};
        mesh.add(lines);
      }
      mesh.userData = { key: o.key, partKey: o.partKey, tint, lines, base };
      this.paint(mesh);
      this.root.add(mesh);
      this.meshes.push(mesh);
    }
    this.root.updateMatrixWorld(true);
    this.baseBoxes = new Map(this.meshes.map((m) => [m.userData.key as string, new THREE.Box3().expandByObject(m)]));
    this.applyState();
    this.rebuildGrid(); // on the assembled (f = 0) boxes
    this.place();
    if (opts.fit) this.fit();
    this.requestRender();
  }

  /** 拆解视图 (view only): every mesh at its base transform moved by its offset at factor f (clamped to 0-1). */
  setExplode(f: number) {
    this.explode = Math.min(Math.max(f, 0), 1);
    this.place();
    this.requestRender();
  }

  /** mesh.matrix = translate(offset at the current factor) × base; the world matrices are updated before any bounds. */
  private place() {
    const offsets = this.layout && this.explode > 0 ? explodeOffsets(this.layout, this.baseBoxes, this.explode) : null;
    const move = new THREE.Matrix4();
    for (const m of this.meshes) {
      const [x, y, z] = offsets?.get(m.userData.key as string) ?? [0, 0, 0];
      m.matrix.multiplyMatrices(move.makeTranslation(x, y, z), m.userData.base as THREE.Matrix4);
    }
    this.root.updateMatrixWorld(true);
  }

  /** The box of what fit() frames (the visible meshes inside the isolated subtree; all of that subtree when every one is
   * hidden) at factor f, measured from the f = 0 boxes, so nothing moves. Null when there is no mesh to measure. */
  explodedBounds(f: number): THREE.Box3 | null {
    const scoped = this.meshes.filter((m) => this.isolated === null || underPath(m.userData.key as string, this.isolated));
    const shown = scoped.filter((m) => m.visible);
    const keys = new Set((shown.length ? shown : scoped).map((m) => m.userData.key as string));
    const box = this.layout
      ? explodedBox(this.layout, this.baseBoxes, f, (k) => keys.has(k))
      : [...keys].reduce((b, k) => b.union(this.baseBoxes.get(k)!), new THREE.Box3());
    return box.isEmpty() ? null : box;
  }

  setSelected(key: string | null) {
    this.selected = key;
    this.applyState();
  }

  setHidden(keys: ReadonlySet<string>) {
    this.hidden = new Set(keys);
    this.applyState();
  }

  setIsolated(key: string | null) {
    this.isolated = key;
    this.applyState();
  }

  setGridVisible(visible: boolean) {
    this.gridVisible = visible;
    if (this.grid) this.grid.visible = visible;
    this.requestRender();
  }

  setEdgesVisible(visible: boolean) {
    this.edgesVisible = visible;
    this.applyState();
  }

  private applyState() {
    for (const m of this.meshes) {
      const key = m.userData.key as string;
      const hidden = [...this.hidden].some((h) => underPath(key, h));
      const outside = this.isolated !== null && !underPath(key, this.isolated);
      m.visible = !hidden;
      const sel = this.selected !== null && underPath(key, this.selected);
      m.material = outside ? this.ghostMat : (m.userData.paint as THREE.Material | THREE.Material[]);
      const { tint, lines } = m.userData as { tint: THREE.Mesh; lines: THREE.LineSegments | null };
      tint.visible = sel;
      if (lines) {
        lines.visible = sel || (this.edgesVisible && !outside);
        lines.material = sel ? this.selectEdgeMat : this.edgeMat;
      }
    }
    this.requestRender();
  }

  private bounds(onlyVisible = true): THREE.Box3 | null {
    const box = new THREE.Box3();
    let any = false;
    for (const m of this.meshes) {
      if (onlyVisible && !m.visible) continue;
      if (this.isolated !== null && !underPath(m.userData.key as string, this.isolated)) continue;
      box.expandByObject(m);
      any = true;
    }
    return any ? box : null;
  }

  fit() {
    const box = this.bounds() ?? this.bounds(false);
    if (box) this.frameBox(box);
  }

  /** Frame `box` as fit() frames the shown bounds, from the current viewing direction (the iso view when it has none). */
  fitTo(box: THREE.Box3) {
    if (box.isEmpty()) return;
    const dir = this.camera.position.clone().sub(this.controls.target);
    this.frameBox(box, dir.lengthSq() > 0 ? dir : undefined);
  }

  private frameBox(box: THREE.Box3, dir?: THREE.Vector3) {
    this.autoFit = box.clone();
    this.controls.target.copy(fitCamera(this.camera, box, dir));
    this.controls.update();
    this.requestRender();
  }

  setView(name: 'iso' | 'front' | 'top' | 'right') {
    const box = this.bounds() ?? this.bounds(false);
    if (!box) return;
    this.autoFit = null;
    const c = box.getCenter(new THREE.Vector3());
    const dist = this.camera.position.distanceTo(this.controls.target) || 500;
    const dir = { iso: new THREE.Vector3(1, -1, 0.8), front: new THREE.Vector3(0, -1, 0), top: new THREE.Vector3(0, -1e-4, 1), right: new THREE.Vector3(1, 0, 0) }[name].normalize();
    this.camera.position.copy(c).addScaledVector(dir, dist);
    this.controls.target.copy(c);
    this.controls.update();
    this.requestRender();
  }

  private rebuildGrid() {
    if (this.grid) {
      this.scene.remove(this.grid);
      this.grid.geometry.dispose();
      (this.grid.material as THREE.Material).dispose();
    }
    const box = this.bounds(false);
    const size = box ? Math.max(box.getSize(new THREE.Vector3()).length() * 1.5, 100) : 200;
    const step = 10 ** Math.floor(Math.log10(size / 10));
    this.grid = new THREE.GridHelper(Math.ceil(size / step) * step, Math.ceil(size / step), 0x8892a0, 0xb8c0ca);
    this.grid.rotation.x = Math.PI / 2;
    this.grid.visible = this.gridVisible;
    if (box) this.grid.position.z = box.min.z;
    (this.grid.material as THREE.Material).transparent = true;
    (this.grid.material as THREE.Material).opacity = 0.35;
    this.scene.add(this.grid);
  }

  private onDown = (e: PointerEvent) => {
    this.down = { x: e.clientX, y: e.clientY };
  };

  private onUp = (e: PointerEvent) => {
    if (!this.down || Math.hypot(e.clientX - this.down.x, e.clientY - this.down.y) > 4) return;
    this.down = null;
    const rect = this.renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    this.raycaster.setFromCamera(ndc, this.camera);
    const hits = this.raycaster.intersectObjects(this.meshes.filter((m) => m.visible && m.material !== this.ghostMat), false);
    this.onPick(hits.length ? (hits[0].object.userData.key as string) : null);
  };

  private resize() {
    if (this.disposed) return;
    const w = Math.max(this.host.clientWidth, 1);
    const h = Math.max(this.host.clientHeight, 1);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    if (this.autoFit) {
      // the same framing for the new aspect, from the current viewing direction
      const dir = this.camera.position.clone().sub(this.controls.target);
      this.controls.target.copy(fitCamera(this.camera, this.autoFit, dir.lengthSq() > 0 ? dir : undefined));
      this.controls.update();
    }
    this.requestRender();
  }

  private requestRender() {
    if (this.disposed || this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.renderer.render(this.scene, this.camera);
    });
  }

  /** Render synchronously before copying the drawing buffer, then callers can release the WebGL context. */
  snapshot(): string {
    this.renderer.render(this.scene, this.camera);
    return this.renderer.domElement.toDataURL('image/png');
  }

  dispose() {
    if (this.disposed) return;
    this.disposed = true;
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.ro.disconnect();
    this.controls.dispose();
    const el = this.renderer.domElement;
    el.removeEventListener('pointerdown', this.onDown);
    el.removeEventListener('pointerup', this.onUp);
    for (const g of this.geoms.values()) {
      for (const v of g.variants.values()) v.dispose();
      g.faces.dispose();
      g.edges?.dispose();
    }
    for (const m of this.mats.values()) m.dispose();
    this.selectMat.dispose();
    this.ghostMat.dispose();
    this.edgeMat.dispose();
    this.selectEdgeMat.dispose();
    this.grid?.geometry.dispose();
    if (this.grid) (this.grid.material as THREE.Material).dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss();
    el.remove();
  }
}
