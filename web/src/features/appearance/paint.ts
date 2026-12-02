// How a resolved appearance is laid onto a merged mesh (pure, node-testable; the WebGL viewers only apply it).
// Both viewers merge a mesh_json document face by face in document order, so face i occupies the index-buffer range
// [start_i, start_i + indices_i). A layout turns a ResolvedPart into geometry groups over those ranges plus the
// material slots they draw with. Slots are keyed by (srgb, alpha) so materials are shared; a body without an
// appearance gets the `legacy` slot: a display-only theme color, never a stored appearance.

import type { AppearanceView, AssemblyAppearanceView, ResolvedPart } from '../../api/appearance';
import type { MeshDoc } from '../../three/viewer';
import { canonicalSrgb, opacityOf } from './srgb';

export interface FaceRanges {
  /** mesh_json face id of each document face, in document order. */
  ids: (number | string)[];
  /** Index-buffer range of each document face. */
  ranges: { start: number; count: number }[];
}

export function faceRanges(doc: Pick<MeshDoc, 'faces'>): FaceRanges {
  const ids: (number | string)[] = [];
  const ranges: { start: number; count: number }[] = [];
  let start = 0;
  for (const f of doc.faces) {
    ids.push(f.id);
    ranges.push({ start, count: f.indices.length });
    start += f.indices.length;
  }
  return { ids, ranges };
}

export interface PaintSlot {
  /** Material identity: `srgb|opacity` for appearance colors, `legacy` for the display-only fallback. */
  key: string;
  srgb: string | null;
  opacity: number;
  legacy: boolean;
}

export interface PaintLayout {
  slots: PaintSlot[];
  /** Contiguous index ranges drawn with one slot (adjacent faces of the same slot are merged). */
  groups: { start: number; count: number; materialIndex: number }[];
}

export const LEGACY_KEY = 'legacy';

export function materialKey(srgb: string, alpha: number | null | undefined): string {
  return `${canonicalSrgb(srgb) ?? srgb}|${opacityOf(alpha)}`;
}

function slotOf(color: { srgb: string; alpha: number | null } | null | undefined): PaintSlot {
  if (!color) return { key: LEGACY_KEY, srgb: null, opacity: 1, legacy: true };
  return { key: materialKey(color.srgb, color.alpha), srgb: canonicalSrgb(color.srgb), opacity: opacityOf(color.alpha), legacy: false };
}

/** Geometry groups and material slots for one drawn part. `resolved` null = no appearance at all. */
export function paintLayout(resolved: ResolvedPart | null | undefined, faces: FaceRanges): PaintLayout {
  const body = slotOf(resolved?.body);
  const byFace = new Map<string, PaintSlot>();
  for (const set of resolved?.faces ?? []) {
    const slot = slotOf(set.color);
    for (const id of set.face_ids) byFace.set(String(id), slot);
  }
  const slots: PaintSlot[] = [];
  const index = new Map<string, number>();
  const slotIndex = (s: PaintSlot) => {
    let i = index.get(s.key);
    if (i === undefined) {
      i = slots.push(s) - 1;
      index.set(s.key, i);
    }
    return i;
  };
  const groups: PaintLayout['groups'] = [];
  faces.ranges.forEach((r, fi) => {
    const materialIndex = slotIndex(byFace.get(String(faces.ids[fi])) ?? body);
    const last = groups[groups.length - 1];
    if (last && last.materialIndex === materialIndex && last.start + last.count === r.start) last.count += r.count;
    else if (r.count > 0) groups.push({ start: r.start, count: r.count, materialIndex });
  });
  if (!slots.length) slotIndex(body);
  return { slots, groups };
}

/** Group boundaries only: two layouts with the same signature can share one geometry and differ in materials. */
export function groupSignature(layout: PaintLayout): string {
  return layout.groups.map((g) => `${g.start}+${g.count}:${g.materialIndex}`).join(',');
}

/** What one assembly occurrence shows: its own result when it differs from its definition, else the definition's. */
export function occurrencePaint(view: AssemblyAppearanceView | null | undefined, partKey: string, path: string): ResolvedPart | null {
  return view?.occurrences[path] ?? view?.definitions[partKey]?.resolved ?? null;
}

/** Whether a resolved result paints anything: the one rule for "no appearance, display color only". */
export function paints(resolved: ResolvedPart | null | undefined): boolean {
  return !!resolved && (!!resolved.body || resolved.faces.length > 0);
}

/** Whether anything a view draws is painted: the part, or any assembly definition or occurrence (whichever layer). */
export function viewPaints(view: AppearanceView): boolean {
  const all = 'resolved' in view ? [view.resolved] : [...Object.values(view.definitions).map((d) => d.resolved), ...Object.values(view.occurrences)];
  return all.some(paints);
}

/** What a picture of a view depends on besides its geometry: the shown appearance version and, in an assembly, the
 * part-layer versions it resolves with; `display` without a view (display colors). Views with equal identities draw
 * alike, so an image cached under it shows a recolor as a new image. */
export function appearanceIdentity(view: AppearanceView | null | undefined): string {
  if (!view) return 'display';
  const own = layerIdentity(view.current);
  if ('resolved' in view) return own;
  const layers = Object.entries(view.part_layers ?? {}).map(([key, layer]) => `${key}=${layerIdentity(layer)}`).sort();
  return [own, ...layers].join(',');
}

/** One layer's appearance version: its sha, `none` without one (a part view's identity is its own layer's). */
export function layerIdentity(version: { appearance_sha: string } | null | undefined): string {
  return version?.appearance_sha ?? 'none';
}

/** Index into a theme's legacy display palette: stable per definition key, display only. */
export function legacyIndex(partKey: string, n: number): number {
  let h = 0;
  for (let i = 0; i < partKey.length; i++) h = (h * 31 + partKey.charCodeAt(i)) | 0;
  return Math.abs(h) % n;
}
