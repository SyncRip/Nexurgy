// Landing-page sample figures. Everything is derived from the bracket parameters so the
// public demo never shows numbers that the geometry does not support.
import { DEFAULT_PARAMS, metrics } from '../../domain/bracket';
import { featureSpec, templateFeatures } from '../../domain/engineering';
import type { BracketParams, MaterialId } from '../../domain/types';

export const SAMPLE_MATERIAL: MaterialId = 'AL6061-T651';

export type SampleFeatureGroup = 'cbore' | 'bore' | 'tap' | 'pocket';
export type SampleOpId = 'cut' | 'face' | 'pocket' | 'cbore' | 'bore' | 'tap' | 'inspect';

export interface SampleFeature {
  group: SampleFeatureGroup;
  ids: string[];
  spec: string;
}

export interface SampleOp {
  id: SampleOpId;
  /** Operation number in the route (OP10, OP20 …). */
  no: string;
  spec: string;
  /** Feature ids this operation produces; empty for stock / inspection steps. */
  features: string[];
}

const fmt = (n: number) => String(+n.toFixed(1));

const KIND_GROUP: Record<string, SampleFeatureGroup | undefined> = {
  cbore_hole: 'cbore',
  bore: 'bore',
  tapped_hole: 'tap',
  pocket: 'pocket',
};

/** Template features grouped by kind, in modelling order. */
export function sampleFeatures(p: BracketParams): SampleFeature[] {
  const groups = new Map<SampleFeatureGroup, SampleFeature>();
  for (const f of templateFeatures(p)) {
    const group = KIND_GROUP[f.kind];
    if (!group) continue;
    const g = groups.get(group);
    if (g) g.ids.push(f.id);
    else groups.set(group, { group, ids: [f.id], spec: group === 'pocket' ? `${fmt(p.pocketLen)} × ${fmt(p.pocketWidth)} ↧${fmt(p.pocketDepth)} · R${fmt(p.pocketR)}` : featureSpec(f) });
  }
  return (['cbore', 'bore', 'tap', 'pocket'] as const).flatMap((k) => groups.get(k) ?? []);
}

/** A feature-driven process route for the sample part. */
export function sampleProcess(p: BracketParams): SampleOp[] {
  const m = metrics(p, SAMPLE_MATERIAL);
  const feats = sampleFeatures(p);
  const of = (g: SampleFeatureGroup) => feats.find((f) => f.group === g) ?? { ids: [], spec: '' };
  const counted = (g: SampleFeatureGroup) => `${of(g).ids.length} × ${of(g).spec}`;
  const ops: Omit<SampleOp, 'no'>[] = [
    { id: 'cut', spec: `${m.stock.map(fmt).join(' × ')} mm`, features: [] },
    { id: 'face', spec: `${fmt(p.length)} × ${fmt(p.wallHeight)} × ${fmt(p.baseDepth)} mm`, features: [] },
    { id: 'pocket', spec: of('pocket').spec, features: of('pocket').ids },
    { id: 'cbore', spec: counted('cbore'), features: of('cbore').ids },
    { id: 'bore', spec: `${counted('bore')} · a ${fmt(p.centerDist)}`, features: of('bore').ids },
    { id: 'tap', spec: counted('tap'), features: of('tap').ids },
    { id: 'inspect', spec: `Ø${fmt(p.boreDia)} · a ${fmt(p.centerDist)} · h ${fmt(p.boreHeight)}`, features: [] },
  ];
  return ops.map((op, i) => ({ ...op, no: `OP${(i + 1) * 10}` }));
}

export interface SampleEstimate {
  netMassG: number;
  stockMassKg: number;
  /** Share of the stock volume removed by machining, 0–100. */
  removalPct: number;
  surfaceDm2: number;
  volumeCm3: number;
}

/** Geometry-backed inputs of an estimate. Prices stay out: they need the user's conditions. */
export function sampleEstimate(p: BracketParams): SampleEstimate {
  const m = metrics(p, SAMPLE_MATERIAL);
  return {
    netMassG: m.mass,
    stockMassKg: m.stockMass,
    removalPct: (1 - m.volume / m.stockVolume) * 100,
    surfaceDm2: m.surfaceDm2,
    volumeCm3: m.volume / 1000,
  };
}

/** The record demo's sample change: raise the upright wall, inside the template's limits (80–110 mm). */
export const REV_B: BracketParams = { ...DEFAULT_PARAMS, wallHeight: 96 };

/** Before/after figures of a revision, all derived from the template. */
export function revisionDelta(a: BracketParams, b: BracketParams) {
  const ma = metrics(a, SAMPLE_MATERIAL);
  const mb = metrics(b, SAMPLE_MATERIAL);
  const fix = (n: number, d = 0) => n.toFixed(d);
  return {
    wall: [fix(a.wallHeight), fix(b.wallHeight)] as const,
    mass: [fix(ma.mass), fix(mb.mass)] as const,
    stock: [ma.stock.join('×'), mb.stock.join('×')] as const,
    stockMass: [fix(ma.stockMass, 2), fix(mb.stockMass, 2)] as const,
  };
}
