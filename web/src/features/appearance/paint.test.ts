import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import type { AppearanceColor, AssemblyAppearanceView, ResolvedPart } from '../../api/appearance';
import { colorOf } from './color';
import { canonicalSrgb } from './srgb';
import { faceRanges, groupSignature, LEGACY_KEY, materialKey, occurrencePaint, paintLayout, paints } from './paint';
import { finestRegion } from './targets';

const color = (srgb: string, alpha: number | null = null): AppearanceColor => ({ srgb, alpha, source: 'manual', scope: 'definition-body', role: null, layer: 'part', index: 0 });
const face = (id: number, tris: number) => ({ id, surface: 'plane', center: [0, 0, 0], area: 1, positions: [], indices: new Array(tris * 3).fill(0) });
// Five faces with 1, 2, 1, 3, 1 triangles: index ranges 0+3, 3+6, 9+3, 12+9, 21+3.
const doc = { faces: [face(0, 1), face(1, 2), face(2, 1), face(3, 3), face(4, 1)] };

describe('color space', () => {
  it('converts a persisted sRGB hex to linear exactly once and back', () => {
    expect(THREE.ColorManagement.enabled).toBe(true);
    expect(colorOf('#808080').r).toBeCloseTo(0.2158605, 7);
    // Independent sRGB transfer function per channel (same numbers as the server's contract test).
    const c = colorOf('#4070A0');
    expect([c.r, c.g, c.b].map((v) => Math.round(v * 1e7) / 1e7)).toEqual([0.0512695, 0.1620294, 0.3515326]);
    for (const hex of ['#4070A0', '#C62828', '#9CC9DE', '#000000', '#FFFFFF']) expect(`#${colorOf(hex).getHexString().toUpperCase()}`).toBe(hex);
    expect(canonicalSrgb('c62828')).toBe('#C62828');
    expect(canonicalSrgb('#C628')).toBeNull();
  });
});

describe('paint layout', () => {
  it('lays face colors as merged groups over the face ranges and shares slots by (srgb, alpha)', () => {
    const resolved: ResolvedPart = {
      body: color('#C62828'),
      faces: [{ face_ids: [1, 2], color: color('#202020') }, { face_ids: [4], color: color('#c62828') }],
      diagnostics: [],
    };
    const layout = paintLayout(resolved, faceRanges(doc));
    expect(layout.slots.map((s) => s.key)).toEqual([materialKey('#C62828', null), materialKey('#202020', null)]);
    // Faces 1+2 merge into one group; face 4's body-equal color reuses the body slot and merges with face 3.
    expect(layout.groups).toEqual([{ start: 0, count: 3, materialIndex: 0 }, { start: 3, count: 9, materialIndex: 1 }, { start: 12, count: 12, materialIndex: 0 }]);
    expect(paintLayout({ ...resolved, faces: [{ face_ids: [3], color: color('#9CC9DE', 0.35) }] }, faceRanges(doc)).slots[1])
      .toMatchObject({ srgb: '#9CC9DE', opacity: 0.35, legacy: false });
  });

  it('falls back to the display-only legacy slot only where no appearance color covers the body', () => {
    const none = paintLayout(null, faceRanges(doc));
    expect(none.slots).toEqual([{ key: LEGACY_KEY, srgb: null, opacity: 1, legacy: true }]);
    expect(none.groups).toEqual([{ start: 0, count: 24, materialIndex: 0 }]);
    const lamp: ResolvedPart = { body: null, faces: [{ face_ids: [0], color: color('#FFF1B5') }], diagnostics: [] };
    expect(paintLayout(lamp, faceRanges(doc)).slots.map((s) => s.legacy)).toEqual([false, true]);
    // A face-only appearance paints: it is never reported as "no appearance".
    expect([paints(null), paints({ body: null, faces: [], diagnostics: [] }), paints(lamp)]).toEqual([false, false, true]);
  });

  it('shares geometry between occurrences whose groups match, and prefers the occurrence result', () => {
    const body = (srgb: string): ResolvedPart => ({ body: color(srgb), faces: [], diagnostics: [] });
    const view = { definitions: { wheel: { part_id: 'p', regions: [], resolved: body('#202020') } }, occurrences: { 'I-0001/I-0002': body('#1E4D8A') } } as unknown as AssemblyAppearanceView;
    expect(occurrencePaint(view, 'wheel', 'I-0001/I-0002')?.body?.srgb).toBe('#1E4D8A');
    expect(occurrencePaint(view, 'wheel', 'I-0003')?.body?.srgb).toBe('#202020');
    expect(occurrencePaint(view, 'other', 'I-0004')).toBeNull();
    const a = paintLayout(occurrencePaint(view, 'wheel', 'I-0001/I-0002'), faceRanges(doc));
    const b = paintLayout(occurrencePaint(view, 'wheel', 'I-0003'), faceRanges(doc));
    expect(groupSignature(a)).toBe(groupSignature(b));
    expect(a.slots[0].key).not.toBe(b.slots[0].key);
  });
});

describe('face selection → region', () => {
  const regions = [
    { id: 'op:F-01', label: 'plate', face_ids: [0, 1, 2] },
    { id: 'op:F-01.top', label: 'plate top', face_ids: [0] },
    { id: 'src:1', label: 'source 1', face_ids: [0, 3] },
  ];
  it('maps a face to its finest region (datum / source before the whole op) and a face in none to null', () => {
    expect(finestRegion(regions, 0)?.id).toBe('op:F-01.top');
    expect(finestRegion(regions, 2)?.id).toBe('op:F-01');
    expect(finestRegion(regions, 3)?.id).toBe('src:1');
    expect(finestRegion(regions, 5)).toBeNull();
  });
});
