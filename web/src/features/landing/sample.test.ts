import { describe, expect, it } from 'vitest';
import { DEFAULT_PARAMS, validateParams } from '../../domain/bracket';
import { REV_B, revisionDelta, sampleEstimate, sampleFeatures, sampleProcess } from './sample';

describe('landing sample', () => {
  it('groups the template features in modelling order', () => {
    const groups = sampleFeatures(DEFAULT_PARAMS);
    expect(groups.map((g) => [g.group, g.ids.length])).toEqual([
      ['cbore', 4],
      ['bore', 2],
      ['tap', 8],
      ['pocket', 1],
    ]);
    expect(groups[3].spec).toBe('70 × 34 ↧6 · R4');
  });

  it('numbers the route and links machining operations to their features', () => {
    const ops = sampleProcess(DEFAULT_PARAMS);
    expect(ops.map((o) => o.no)).toEqual(['OP10', 'OP20', 'OP30', 'OP40', 'OP50', 'OP60', 'OP70']);
    expect(ops[0].spec).toBe('146 × 96 × 76 mm');
    expect(ops.find((o) => o.id === 'bore')?.features).toEqual(['B-01', 'B-02']);
    expect(ops.find((o) => o.id === 'inspect')?.features).toEqual([]);
  });

  it('follows the parameters instead of fixed numbers', () => {
    const base = sampleEstimate(DEFAULT_PARAMS);
    const longer = sampleEstimate({ ...DEFAULT_PARAMS, length: 160 });
    expect(longer.netMassG).toBeGreaterThan(base.netMassG);
    expect(base.removalPct).toBeGreaterThan(0);
    expect(base.removalPct).toBeLessThan(100);
  });

  it('derives the record demo change from a valid revision', () => {
    expect(validateParams(REV_B)).toEqual([]);
    const d = revisionDelta(DEFAULT_PARAMS, REV_B);
    expect(d.wall).toEqual(['90', '96']);
    expect(d.stock).toEqual(['146×96×76', '146×102×76']);
    expect(Number(d.mass[1])).toBeGreaterThan(Number(d.mass[0]));
    expect(Number(d.stockMass[1])).toBeGreaterThan(Number(d.stockMass[0]));
  });
});
