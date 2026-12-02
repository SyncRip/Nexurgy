import { describe, expect, it } from 'vitest';
import type { CoilOp, LoftOp, TextOp } from '../../api/geometry';
import type { BoxOp, ModelOp, ModelRevision } from '../../api/types';
import { defaultGeometryOp, templateParamIssue, translatePlane, validateLoop, validatePath } from './geometry';
import { defaultOp, isBodyOp, normalizeModes, translateBody, validateOps, type BodyOp } from './ops';
import { EditorStore, type StoredDraft } from './store';

const ctx = { first: false, mode: 'add' as const, top: 10, bbox: null, lastBodyId: 'F-01', lastTargetId: 'F-01' };

function issues(loop: Parameters<typeof validatePath>[0], closed = true) {
  const out: string[] = [];
  (closed ? validateLoop : validatePath)(loop, 'profile', (_f, key) => out.push(key));
  return out;
}

describe('W3 geometry helpers', () => {
  it('flags an arc whose ends are not on one circle, accepts the GEN-03 bracket section', () => {
    expect(issues({ start: [0, 0], segments: [{ kind: 'line', to: [10, 0] }, { kind: 'arc', to: [10, 9], center: [10, 5] }] })).toContain('geo.v.arcRadius');
    const gen03 = {
      start: [60, 0] as [number, number],
      segments: [
        { kind: 'line' as const, to: [6, 0] as [number, number] },
        { kind: 'arc' as const, to: [0, 6] as [number, number], center: [6, 6] as [number, number], ccw: false },
        { kind: 'line' as const, to: [0, 44] as [number, number] },
        { kind: 'line' as const, to: [4, 44] as [number, number] },
        { kind: 'line' as const, to: [4, 6] as [number, number] },
        { kind: 'arc' as const, to: [6, 4] as [number, number], center: [6, 6] as [number, number], ccw: true },
        { kind: 'line' as const, to: [60, 4] as [number, number] },
      ],
    };
    expect(issues(gen03)).toEqual([]);
  });

  it('requires a tangent-continuous sweep path', () => {
    expect(issues({ start: [0, 0], segments: [{ kind: 'line', to: [10, 0] }, { kind: 'line', to: [10, 10] }] }, false)).toContain('geo.v.tangent');
    expect(issues({ start: [0, 0], segments: [{ kind: 'line', to: [30, 0] }, { kind: 'arc', to: [40, 10], center: [30, 10], ccw: true }] }, false)).toEqual([]);
  });

  it('gives valid defaults for every new op', () => {
    const ops: ModelOp[] = [defaultOp('box', 'F-01', { hasBase: false, bodies: 0 })];
    for (const type of ['revolve', 'sweep', 'bent_plate', 'cut', 'shell', 'pattern'] as const) ops.push(defaultGeometryOp(type, `F-0${ops.length + 1}`, ctx));
    expect(validateOps(ops, false)).toEqual({});
  });

  it('flags a pattern without an earlier target and a datum ref to a later op', () => {
    const ops: ModelOp[] = [
      defaultOp('box', 'F-01', { hasBase: false, bodies: 0 }),
      { id: 'F-02', type: 'pattern', target: 'F-09', layout: { kind: 'linear', direction: [1, 0, 0], spacing: 10, count: 2 } },
      { id: 'F-03', type: 'cut', profile: { kind: 'circle', radius: 2 }, plane: { ref: 'F-04.top' }, depth: 2 },
    ];
    const out = validateOps(ops, false);
    expect(out['F-02'].map((i) => i.key)).toContain('geo.v.patternTarget');
    expect(out['F-03'].map((i) => i.key)).toContain('geo.v.datumRef');
  });

  it('moves workplane bodies by moving their plane', () => {
    const bent = defaultGeometryOp('bent_plate', 'F-02', ctx) as BodyOp;
    const moved = translateBody(bent, [1, 2, 3]) as typeof bent & { plane: { origin: number[] } };
    expect(moved.plane.origin).toEqual([41, -13, 13]);
    expect(translatePlane('XZ', [0, 5, 0])).toEqual({ origin: [0, 5, 0], normal: [0, -1, 0], x_dir: [1, 0, 0] });
    expect(translatePlane({ ref: 'F-01.top' }, [1, 0, 0])).toBeNull();
  });

  it('checks template parameters by type and range', () => {
    const spec = { name: 'length', type: 'float' as const, default: 30, unit: 'mm', min: 4, max: 400, label: { en: '', zh: '' } };
    expect(templateParamIssue(spec, 3)?.key).toBe('geo.tpl.v.range');
    expect(templateParamIssue(spec, 30)).toBeNull();
    expect(templateParamIssue({ ...spec, type: 'choice', choices: ['M8'] }, 'M7')?.key).toBe('geo.tpl.v.choice');
    expect(templateParamIssue({ ...spec, type: 'int' }, 2.5)?.key).toBe('geo.tpl.v.integer');
  });
});

describe('loft and text ops (made by the AI, shown read-only)', () => {
  // A wing-like loft as the AI design path makes it: the part's first body.
  const loft: LoftOp = {
    id: 'F-01', type: 'loft', mode: 'new', rotate: [0, 0, 0], ruled: false, label: null, suppressed: false,
    sections: [
      { plane: { origin: [0, 0, 0], normal: [0, 1, 0], x_dir: [1, 0, 0] }, profile: { kind: 'polygon', points: [[0, 0], [300, -8], [300, 8]] } },
      { plane: { origin: [40, 600, 0], normal: [0, 1, 0], x_dir: [1, 0, 0] }, profile: { kind: 'rect', width: 200, length: 10, corner_radius: 0 } },
    ],
  };
  const box: BoxOp = { id: 'F-02', type: 'box', mode: 'add', size: [80, 40, 10], at: [0, 0, 0], rotate: [0, 0, 0] };
  const text: TextOp = { id: 'F-03', type: 'text', text: 'F1', height: 20, depth: -1, plane: { ref: 'F-02.top' }, offset: 0, at: [0, 0], rotation: 0, font: null };
  const pattern = (target: string, id = 'F-04'): ModelOp => ({ id, type: 'pattern', target, layout: { kind: 'circular', axis: [0, 0, 1], count: 2 } });

  it('counts a loft as the first body: the ops after it validate and the part has active bodies', () => {
    const ops: ModelOp[] = [loft, box, text, { id: 'F-04', type: 'fillet', radius: 1, edges: { group: 'vertical' } }];
    expect(validateOps(ops, false)).toEqual({});
    expect(ops.filter((o) => isBodyOp(o) && !o.suppressed)).toHaveLength(2);
  });

  it('keeps a body after a loft at add, as the server sequence rule requires', () => {
    const ops: ModelOp[] = [loft, box];
    expect(normalizeModes(ops, false)).toBe(ops);
    const fixed = normalizeModes([{ ...loft, mode: 'add' }, { ...box, mode: 'new' }], false);
    expect(fixed.map((o) => (isBodyOp(o) ? o.mode : null))).toEqual(['new', 'add']);
  });

  it('accepts a pattern of a loft or a coil, like the server pattern targets', () => {
    expect(validateOps([loft, pattern('F-01', 'F-02')], false)).toEqual({});
    const coil: CoilOp = { id: 'F-01', type: 'coil', mode: 'new', section: { kind: 'circle', radius: 1 }, mean_diameter: 20, turns: 5, pitch: 4 };
    expect(validateOps([coil, pattern('F-01', 'F-02')], false)).toEqual({});
  });

  it('passes a text op through, and like the kernel it needs a body before it', () => {
    expect(validateOps([{ ...box, mode: 'new' }, text], false)).toEqual({});
    expect(validateOps([{ ...text, plane: 'XY' }], false)['F-03'].map((i) => i.key)).toEqual(['ws.v.needsBody']);
  });

  it('keeps loft and text ops unchanged through edits of the other ops', () => {
    const store = new EditorStore();
    store.load({ id: 'R-1', base: null, ops: [loft, box, text, pattern('F-01')], next_op_id: 'F-05' } as unknown as ModelRevision);
    store.updateOp('F-02', (o) => ({ ...(o as BoxOp), size: [120, 40, 10] }));
    const added = store.addOp('box');
    const ops = store.getState().ops;
    expect(ops.find((o) => o.id === 'F-01')).toEqual(loft);
    expect(ops.find((o) => o.id === 'F-03')).toEqual(text);
    expect(ops.find((o) => o.id === 'F-02')).toMatchObject({ mode: 'add', size: [120, 40, 10] });
    expect(ops.find((o) => o.id === added)).toMatchObject({ type: 'box', mode: 'add' });
    expect(validateOps(ops, false)).toEqual({});
  });

  it('reports a text op whose plane reference no longer exists', () => {
    expect(validateOps([loft, box, { ...text, plane: { ref: 'F-09.top' } }], false)['F-03']).toEqual([
      { field: '', key: 'geo.v.datumRef', vars: { ref: 'F-09.top' } }]);
  });

  it('normalizes the body modes of a restored draft', () => {
    const store = new EditorStore();
    const draft: StoredDraft = { revisionId: 'R-1', base: null, ops: [loft, { ...box, mode: 'new' }], nextNo: 3, savedAt: '2026-10-25T00:00:00Z' };
    store.load({ id: 'R-1', base: null, ops: [loft], next_op_id: 'F-02' } as unknown as ModelRevision, { draft });
    expect(store.getState().ops.map((o) => (isBodyOp(o) ? o.mode : null))).toEqual(['new', 'add']);
  });

  it('moves a loft by moving its section planes', () => {
    const moved = translateBody(loft, [1, 2, 3]) as LoftOp;
    expect(moved.sections.map((s) => s.plane.origin)).toEqual([[1, 2, 3], [41, 602, 3]]);
    expect(moved.sections.map((s) => s.profile)).toEqual(loft.sections.map((s) => s.profile));
    expect(moved).not.toHaveProperty('at');
  });

  it('accepts vehicle-scale dimensions up to the server limit (12000 mm)', () => {
    expect(validateOps([{ ...box, mode: 'new', size: [6000, 50, 10] }], false)).toEqual({});
    expect(validateOps([{ ...box, mode: 'new', size: [12001, 50, 10] }], false)['F-02']).toEqual([{ field: 'size.0', key: 'ws.v.range', vars: { min: 0.01, max: 12000 } }]);
  });
});
