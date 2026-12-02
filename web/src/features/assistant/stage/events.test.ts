import { describe, expect, it } from 'vitest';
import type { AiOperation } from '../../../api/assistant';
import type { ModelingRecord } from '../../../api/cadTools';
import { stageEnabled, type PreviewRef } from '../../../api/modelStage';
import type { RunProgress } from '../../../api/progress';
import { assemblyEvents, engineEvents, findingSelection, finishedStageOps, latestStageOp, newlyStarted, shownPreview } from './events';
import { decodePreviewGlb } from './previewGlb';

const pv = (sha: string): PreviewRef => ({ sha256: sha.repeat(64).slice(0, 64), status: 'ready', faces: 2, edges: 1 });
const finding = { id: 'f1', source: 'occt' as const, kind: 'fillet_failure' as const, severity: 3, op: 'F-02',
  entities: { face: [2], edge: [1, 3] }, measured: null, expected: null, detail: 'radius too large' };

/** Round 1: two members, one fails; a diagnosis and an H2 that built nothing usable; review; H1. Then a modify step
 *  with its H3 edit, and the saved result. */
const record = {
  v: 3, status: 'fully_conformant', stage: 'complete', policy: { preferred_tool: 'auto', allowed_tools: ['cadquery', 'ocp'] },
  error: null, facts: {}, ledger: { limits: {}, used: {} }, tools_used: [], policy_changes: [], best: null,
  attempts: [
    { id: 'a1', tool: 'cadquery', kind: 'create', executor: 'worker', operation: 0, status: 'ok', error: null, ms: 1 },
    { id: 'a2', tool: 'ocp', kind: 'create', executor: 'worker', operation: 0, status: 'failed', error: { category: 'modeling_failed', message: 'x' }, ms: 1 },
    { id: 'h3', tool: 'ocp', kind: 'heal', executor: 'worker', operation: 1, status: 'ok', error: null, ms: 1 },
  ],
  candidates: [
    { g: 'G0', operation: null, attempt: 'a1', tool: 'cadquery', executor: 'worker', step_sha256: 'g0', review: null, accepted: false, preview: pv('a') },
    { g: 'G1', operation: 1, attempt: 'h3', tool: 'ocp', executor: 'heal', step_sha256: 'g1', review: null, accepted: true, preview: pv('b') },
  ],
  races: [{ n: 1, round: 1, members: ['cadquery', 'ocp'], window_s: 1, waited_s: 0, attempts: ['a1', 'a2'], candidates: ['G0'],
    groups: [['G0']], winner: 'G0', rule: 'standard', decision: null }],
  heals: [
    { n: 1, step: 'H2', tool: 'ocp', input_sha256: 'p', output_sha256: null, strategy: null, attempt: 'x', review: null, accepted: false, round: 1, op: 'F-02', candidate: null, report: null, preview: null },
    { n: 2, step: 'H1', tool: 'ocp', input_sha256: 'g0', output_sha256: 'g0', strategy: null, attempt: 'y', review: null, accepted: true, round: 1, op: null, candidate: 'G0', report: null },
    { n: 3, step: 'H3', tool: 'ocp', input_sha256: 'g0', output_sha256: 'g1', strategy: null, attempt: 'h3', review: null, accepted: true, round: 1, op: 'F-02', candidate: 'G1', report: null, preview: pv('b') },
  ],
  diagnoses: [{ n: 1, round: 1, candidate: null, input_sha256: 'p', attempts: ['d'], report_sha256: 'r', findings: [finding], helpers: {}, used_by: 'h2', preview: pv('c') }],
  operations: [{ n: 1, kind: 'edit', purpose: 'edit', decisions: [], attempts: ['h3'], status: 'accepted', candidate: 'G1' }],
  acceptance: { final_step_sha256: 'g1' },
} as unknown as ModelingRecord;

describe('engineEvents', () => {
  it('orders the loop as it ran, one lane per kind, previews from the record', () => {
    const events = engineEvents(record, null, 'full');
    expect(events.map((e) => e.key)).toEqual([
      'plan:1', 'member:a1', 'member:a2', 'diagnosis:1', 'heal:1', 'review:1', 'heal:2', 'operation:1', 'heal:3', 'saved']);
    expect(events.map((e) => e.lane)).toEqual(['plan', 'race', 'race', 'diagnosis', 'heal', 'review', 'heal', 'plan', 'heal', 'saved']);
    expect(events.map((e) => e.tone)).toEqual(['pending', 'ok', 'err', 'warn', 'warn', 'ok', 'ok', 'ok', 'ok', 'ok']);
    expect(engineEvents(record, null, 'limited').at(-1)?.tone).toBe('warn'); // RC08-A02: ok only for a full check
    const byKey = Object.fromEntries(events.map((e) => [e.key, e.preview?.sha256[0] ?? null]));
    // H1 kept the winner's own bytes: the heal shows its candidate's preview; the saved result is the final STEP's.
    expect(byKey).toMatchObject({ 'member:a1': 'a', 'member:a2': null, 'diagnosis:1': 'c', 'review:1': 'a', 'heal:2': 'a', 'heal:3': 'b', saved: 'b' });
  });

  it('only appends while the record grows, so replay shows the same order', () => {
    const live = { ...record, status: null, heals: record.heals.slice(0, 1), operations: [], races: record.races } as ModelingRecord;
    const early = engineEvents(live).map((e) => e.key);
    const later = engineEvents(record).map((e) => e.key);
    expect(later.slice(0, 5)).toEqual(early.slice(0, 5));
    expect(engineEvents(null)).toEqual([]);
  });

  it('shows the nearest earlier geometry for a step without one, and a finding as viewer indices', () => {
    const events = engineEvents(record);
    expect(shownPreview(events, 0)).toBeNull();
    expect(shownPreview(events, 2)).toEqual({ ref: events[1].preview, own: false });
    expect(shownPreview(events, 3)?.own).toBe(true);
    const at = (status: PreviewRef['status']) => [{ ...events[1], preview: { ...pv('a'), status } }, events[2]];
    expect(shownPreview(at('coarse'), 1)?.ref.status).toBe('coarse'); // a first coarse level is shown
    expect(shownPreview(at('pending'), 1)).toBeNull(); // still queued: nothing stored yet
    expect(findingSelection(finding)).toEqual({ faces: [1], edges: [0, 2] });
    expect(findingSelection({ ...finding, entities: { solid: [1] } })).toBeNull();
  });
});

describe('stage operations', () => {
  const op = (id: string, kind: string, status: string, at: string, cad = true) =>
    ({ id, kind, status, created_at: at, request: cad ? { cad_tools: { v: 2 } } : {} }) as unknown as AiOperation;

  it('opens only for an operation that starts after the conversation was opened', () => {
    const ops = [op('old', 'model_create', 'succeeded', '1'), op('ask', 'ask', 'running', '2'), op('m', 'model_create', 'running', '3')];
    const seen = finishedStageOps(ops);
    expect(newlyStarted(ops, seen)?.id).toBe('m');
    expect(newlyStarted(ops, seen)).toBeNull(); // seen once: closing the stage keeps it closed
    expect(newlyStarted([...ops, op('a', 'assembly_create', 'pending', '4', false)], seen)?.id).toBe('a');
    expect(newlyStarted([op('x', 'model_create', 'running', '5', false)], new Set())).toBeNull(); // no CAD tool record
    expect(latestStageOp(ops)?.id).toBe('m');
  });

  it('reads the flag as off unless the server names it on', () => {
    expect(stageEnabled({ status: 'ready', data: { features: { model_stage: true } } as never })).toBe(true);
    expect(stageEnabled({ status: 'ready', data: { features: {} } as never })).toBe(false);
    expect(stageEnabled({ status: 'loading', data: { features: { model_stage: true } } as never })).toBe(false);
  });

  it('lists an assembly run\'s parts as they are saved, then the assembly', () => {
    const unit = (rev: string, status = 'built') => ({ key: rev, kind: 'definition', title: `Part ${rev}`, quantity: 1, status, attempts: 1,
      revision: { id: rev, part_id: `p-${rev}`, label: 'R1', status: 'ready', size: null, operations: [] }, calls: null, decisions: [], error: null });
    const progress = { stages: [{ units: [{ ...unit('r1'), reused: true }, unit('r2', 'failed'), { ...unit('r3'), reused: false }, unit('r4')] }] } as unknown as RunProgress;
    const asm = { result: { cad_result: { object_type: 'assembly', object_id: 'asm', version_id: 'v1', version_label: 'A1' } } } as unknown as AiOperation;
    expect(assemblyEvents({ result: null }, progress).map((e) => e.key)).toEqual(['part:r1', 'part:r3', 'part:r4']);
    expect(assemblyEvents(asm, progress).map((e) => e.key)).toEqual(['part:r1', 'part:r3', 'part:r4', 'assembly:v1']);
    // AC35: reused as progress says it; an older server that does not say is unknown, never "built here"
    expect(assemblyEvents(asm, progress).map((e) => e.kind === 'part' ? e.reused : 'asm')).toEqual([true, false, null, 'asm']);
  });
});

/** A preview GLB as the server writes it (app/cad/preview_glb.py pack): two faces, then one edge with a degenerated
 *  edge before it (number 2 without a segment). */
function glb(): ArrayBuffer {
  const fpos = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 5, 1, 0, 5, 0, 1, 5, 1, 1, 5]);
  const fid = new Float32Array([1, 1, 1, 2, 2, 2, 2]);
  const fidx = new Uint32Array([0, 1, 2, 3, 4, 5, 4, 6, 5]);
  const epos = new Float32Array([0, 0, 0, 1, 0, 0, 1, 1, 0]);
  const eid = new Float32Array([3, 3, 3]);
  const eidx = new Uint32Array([0, 1, 1, 2]);
  const arrays = [fpos, fid, fidx, epos, eid, eidx];
  const views: { byteOffset: number; byteLength: number }[] = [];
  let off = 0;
  for (const a of arrays) { views.push({ byteOffset: off, byteLength: a.byteLength }); off += a.byteLength; }
  const acc = (v: number, type: string, comp: number, count: number) => ({ bufferView: v, componentType: comp, count, type });
  const json = JSON.stringify({ asset: { version: '2.0', extras: { format: 'partroute-preview/1', faces: 2, edges: 3,
    face_origins: ['F-01', null] } },
    meshes: [{ primitives: [{ attributes: { POSITION: 0, _FACE_ID: 1 }, indices: 2, mode: 4 }, { attributes: { POSITION: 3, _EDGE_ID: 4 }, indices: 5, mode: 1 }] }],
    accessors: [{ ...acc(0, 'VEC3', 5126, 7), min: [0, 0, 0], max: [1, 1, 5] }, acc(1, 'SCALAR', 5126, 7), acc(2, 'SCALAR', 5125, 9),
      acc(3, 'VEC3', 5126, 3), acc(4, 'SCALAR', 5126, 3), acc(5, 'SCALAR', 5125, 4)], bufferViews: views });
  const js = new TextEncoder().encode(json + ' '.repeat((4 - (json.length % 4)) % 4));
  const out = new Uint8Array(20 + js.length + 8 + off);
  const dv = new DataView(out.buffer);
  dv.setUint32(0, 0x46546c67, true); dv.setUint32(4, 2, true); dv.setUint32(8, out.length, true);
  dv.setUint32(12, js.length, true); dv.setUint32(16, 0x4e4f534a, true); out.set(js, 20);
  dv.setUint32(20 + js.length, off, true); dv.setUint32(24 + js.length, 0x004e4942, true);
  let at = 28 + js.length;
  for (const a of arrays) { out.set(new Uint8Array(a.buffer), at); at += a.byteLength; }
  return out.buffer;
}

describe('decodePreviewGlb', () => {
  it('rebuilds faces and edges at their MapShapes numbers in the viewer frame', () => {
    const doc = decodePreviewGlb(glb());
    expect(doc.faces.map((f) => [f.id, f.positions.length / 3, f.indices])).toEqual([[1, 3, [0, 1, 2]], [2, 4, [0, 1, 2, 1, 3, 2]]]);
    expect(doc.faces[1].positions.slice(0, 3)).toEqual([0, 0, 5]); // mm, +Z up: the root node transform is not applied
    expect(doc.edges.map((e) => [e.id, e.points.length])).toEqual([[1, 0], [2, 0], [3, 3]]);
    expect(doc.bbox).toEqual({ min: [0, 0, 0], max: [1, 1, 5], size: [1, 1, 5] });
    expect(doc.faceOrigins).toEqual(['F-01', null]); // which op made each face: from the GLB, not the record
    expect(() => decodePreviewGlb(new ArrayBuffer(8))).toThrow();
  });
});
