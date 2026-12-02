// Which semantic target a viewer selection maps to (pure). A picked face is colored through the finest face-map
// region that contains it: a datum or imported-source region (op:F-01.top, src:3) before its whole-op region
// (op:F-01), then the smaller region. A face in no region has no target of its own: it is never colored by
// face index, and never through a neighbouring region.

import type { AppearanceColor, AppearanceRegion, ResolvedPart } from '../../api/appearance';

const WHOLE_OP = /^op:F-\d{2,}$/;

export function regionSpecificity(id: string): number {
  return WHOLE_OP.test(id) ? 1 : 2;
}

export function finestRegion(regions: readonly AppearanceRegion[], faceId: number | string): AppearanceRegion | null {
  const id = String(faceId);
  const hits = regions.filter((r) => r.face_ids.some((f) => String(f) === id));
  hits.sort((a, b) => regionSpecificity(b.id) - regionSpecificity(a.id) || a.face_ids.length - b.face_ids.length || a.id.localeCompare(b.id));
  return hits[0] ?? null;
}

/** The color a face shows now: its face set's color, else the body color. */
export function faceColor(resolved: ResolvedPart | null | undefined, faceId: number | string): AppearanceColor | null {
  const id = String(faceId);
  return resolved?.faces.find((s) => s.face_ids.some((f) => String(f) === id))?.color ?? resolved?.body ?? null;
}
