// The dimension text table lives in server/tests and is read from disk, not imported: the web image is built from
// web/ alone, so the type checker must not need the file. @types/node is absent (see styles/contrast.test.ts).
// @ts-expect-error no @types/node in this browser-only project
import { readFileSync } from 'node:fs';
// @ts-expect-error no @types/node in this browser-only project
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { pageConditions, type DimensionEntity, type DraftCommand, type DraftContent, type DraftEntity, type DraftSheet, type FieldRecord, type PageLedgerEntry } from '../../api/drafting';
import type { PageCatalog, RecognitionRun } from '../../api/recognition';
import { compareDec, isDec, toleranceIssue } from './annotations';
import { applyLocal, CommandError } from './commands';
import { dimensionText, displayedText } from './geometry';
import {
  annotationText,
  evidenceBox,
  fieldActions,
  filterRecords,
  flowRows,
  isDegraded,
  isRunTerminal,
  pageCounts,
  pageSeconds,
  paperBoxToModel,
  pendingDecisions,
  recordsOf,
  restatesByText,
  retryablePages,
  scaleTextIssue,
  runHasResults,
  selectablePages,
  signedBy,
  staleReason,
  unsignedDecisions,
  withoutDecisions,
} from './recognition';

const dim = (d: Partial<DimensionEntity>): DimensionEntity => ({ id: 'D', type: 'dimension', layer: 'DIM', origin: 'source', angle: 0, dimtype: 'linear', p1: [0, 0], p2: [20, 0], location: [10, -5], ...d }) as DimensionEntity;
const circle = (id: string, r: number): DraftEntity => ({ id, type: 'circle', layer: '0', origin: 'source', center: [0, 0], radius: r });
const text = (id: string, s: string): DraftEntity => ({ id, type: 'text', layer: '0', origin: 'source', insert: [0, 0], text: s, height: 3.5, rotation: 0, align: 'left' });

const sheet = (id: string, origin: [number, number], scale: number): DraftSheet =>
  ({ id, name: id, size: 'A3', orientation: 'landscape', width: 420, height: 297, scale, origin, draw_frame: false, title_block: {}, title_readings: {}, bom_columns: [], bom: [] }) as DraftSheet;

const record = (entity: string, r: Partial<FieldRecord> = {}): FieldRecord => ({
  field_id: `F-${entity.replace(/\D/g, '') || 1}`,
  entity_id: entity,
  kind: 'dimension',
  raw: '',
  evidence: { source_id: 'SRC1', page_id: 'P-2', page_hash: 'h2', bbox: [10, 20, 30, 25] },
  normalized: {},
  candidates: [],
  targets: [],
  binding: 'resolved',
  status: 'needs_review',
  critical: true,
  reasons: [],
  review: [],
  ...r,
});

const ledger = (p: Partial<PageLedgerEntry>): PageLedgerEntry => ({ source_id: 'SRC1', page_index: 1, page_id: 'P-2', page_hash: 'h2', status: 'succeeded', sheet_id: 'S2', paper_scale_status: 'exact', ...p });

const content = (entities: DraftEntity[], recognition: Record<string, FieldRecord> = {}, pages: PageLedgerEntry[] = []): DraftContent => ({
  sheets: [sheet('S1', [0, 0], 1), sheet('S2', [500, 0], 0.5)],
  layers: [{ name: '0', color: 7, linetype: 'CONTINUOUS', lineweight: -3, visible: true, locked: false }],
  entities,
  blocks: [],
  underlays: [],
  provenance: {},
  conflicts: [],
  assumptions: [],
  open_questions: [],
  recognition,
  recognition_pages: pages,
});

// The server's table of displayed dimension texts (one table for both sides), read from disk at test time.
const TEXT_CASES: { name: string; dim: Partial<DimensionEntity>; text: string }[] = JSON.parse(
  readFileSync(fileURLToPath(new URL('../../../../server/tests/cad/dimension_text_cases.json', import.meta.url)), 'utf8'),
).cases;

describe('dimension text', () => {
  it('matches the server table case by case (server/tests/cad/dimension_text_cases.json)', () => {
    expect(TEXT_CASES.length).toBeGreaterThan(20);
    expect(TEXT_CASES.map((c) => [c.name, displayedText(dim(c.dim))])).toEqual(TEXT_CASES.map((c) => [c.name, c.text]));
  });

  it('splits deviations for the stacked renderer, the parts adding up to the text', () => {
    const parts = dimensionText(dim({ prefix: 'Ø', nominal: '20', suffix: 'THRU', tolerance: { kind: 'deviation', upper: '0.021', lower: '-0.000' } }));
    expect(parts).toMatchObject({ text: 'Ø20 +0.021/0.000 THRU', head: 'Ø20', upper: '+0.021', lower: '0.000', tail: ' THRU' });
    expect(dimensionText(dim({ nominal: '40', basic: true }))).toMatchObject({ text: '40', head: '40', upper: null, basic: true });
  });
});

describe('decimal values', () => {
  it('accepts decimals as written and compares them without floats', () => {
    expect(['0.021', '.5', '+0.033', '-0.013', '20.', '20.000'].every(isDec)).toBe(true);
    expect(['1e-3', '1,5', '', '0x10', 'Ø20', '1'.repeat(25)].some(isDec)).toBe(false);
    expect(compareDec('20', '20.000')).toBe(0);
    expect(compareDec('0.021', '0.21')).toBe(-1);
    expect(compareDec('-0.013', '0')).toBe(-1);
    expect(compareDec('-0', '+0.000')).toBe(0);
    expect(compareDec('100', '99.999')).toBe(1);
    expect(toleranceIssue({ kind: 'symmetric', upper: '+0.021', lower: '-0.021' })).toBeNull();
    expect(toleranceIssue({ kind: 'deviation', upper: '+0.020', lower: '+0.033' })).toBe('upper_below_lower');
    expect(toleranceIssue({ kind: 'limits', limit_upper: '20.000', limit_lower: '20.021' })).toBe('limits_order');
    expect(toleranceIssue({ kind: 'fit', fit: 'h7' })).toBeNull();
    expect(toleranceIssue({ kind: 'fit', fit: 'H7x' })).toBe('fit');
  });
});

describe('evidence boxes', () => {
  it('maps page paper mm through the page sheet (origin + paper / scale)', () => {
    expect(paperBoxToModel(sheet('S2', [500, 0], 0.5), [10, 20, 30, 25])).toEqual([520, 40, 560, 50]);
    const r = record('E-0001');
    expect(evidenceBox(content([], {}, [ledger({})]), r)).toEqual([520, 40, 560, 50]);
    expect(evidenceBox(content([], {}, [ledger({ page_hash: 'other' })]), r)).toBeNull(); // another page's content
    expect(evidenceBox(content([], {}, [ledger({ sheet_id: 'S9' })]), r)).toBeNull();
  });
});

describe('the preview never judges recognition (C6)', () => {
  const bound = () =>
    content([circle('C1', 10), dim({ id: 'E-0002', dimtype: 'diameter', center: [0, 0], radius: 10, refs: ['C1'], nominal: '20', prefix: 'Ø' })], {
      'E-0002': record('E-0002', { status: 'auto_accepted', targets: [{ entity_id: 'C1', sub: 'circle' }] }),
    }, [ledger({ conditions: ['glyph_below_min'] })]);

  it('applies the geometry of pending edits and leaves records and ledger as the server saved them (R2-60, R2-61)', () => {
    const c0 = bound();
    const next = applyLocal(c0, [
      { op: 'transform', ids: ['C1'], dx: 1 },
      { op: 'edit_annotation', id: 'E-0002', fields: { tolerance: { kind: 'fit', fit: 'H7' } } },
      { op: 'review_fields', decisions: [{ id: 'E-0002', action: 'confirm' }] },
      { op: 'acknowledge_condition', source_id: 'SRC1', page_index: 1, code: 'glyph_below_min', bbox: null },
    ]);
    expect(next.entities.find((e) => e.id === 'E-0002')).toMatchObject({ modified: true, tolerance: { fit: 'H7' } });
    expect(next.recognition).toBe(c0.recognition); // still auto_accepted: the save decides
    expect(next.recognition_pages).toBe(c0.recognition_pages);
  });

  it('refuses what the server refuses: an unbound drive, a scale outside the DIMLFAC range, an unknown condition (R2-77)', () => {
    const c0 = bound();
    expect(applyLocal(c0, [{ op: 'drive_dimension', id: 'E-0002', value: '25.5' }]).entities.map((e) => ('radius' in e ? e.radius : null))).toEqual([12.75, 12.75]);
    const unbound = { ...c0, entities: [c0.entities[0], { ...c0.entities[1], refs: [] } as DraftEntity] };
    expect(() => applyLocal(unbound, [{ op: 'drive_dimension', id: 'E-0002', value: '22' }])).toThrow(/dimension_not_bound|E-0002/);
    const resized = { ...c0, entities: [circle('C1', 12), c0.entities[1]] }; // the circle is not the measured one
    expect(() => applyLocal(resized, [{ op: 'drive_dimension', id: 'E-0002', value: '22' }])).toThrow(CommandError);
    // a title-block scale governing V1 on sheet S2 (1:2): 1:100000 would need DIMLFAC 50000
    const scale = record('E-0009', { kind: 'scale', binding: 'not_applicable', normalized: { value: '1:2', governs: ['V1'] } });
    const c1 = { ...c0, entities: [...c0.entities, text('E-0009', '1:2')], recognition: { ...c0.recognition, 'E-0009': scale } };
    expect(() => applyLocal(c1, [{ op: 'edit_annotation', id: 'E-0009', fields: { value: '1:100000' } }])).toThrow(CommandError);
    expect(applyLocal(c1, [{ op: 'edit_annotation', id: 'E-0009', fields: { value: '1:1' } }]).recognition).toBe(c1.recognition);
    expect(() => applyLocal(c0, [{ op: 'acknowledge_condition', source_id: 'SRC1', page_index: 1, code: 'skew_over_limit', bbox: null }])).toThrow(/skew_over_limit/);
    // a scale text saved before `governs` names no view: the server refuses its restatement (R2-30)
    const legacy = { ...c1, recognition: { ...c1.recognition, 'E-0009': { ...scale, normalized: { value: '1:2' }, evidence: { ...scale.evidence, view_id: 'V2' } } } };
    expect(() => applyLocal(legacy, [{ op: 'edit_annotation', id: 'E-0009', fields: { value: '2:1' } }])).toThrow(/E-0009/);
  });
});

describe('decisions a person can send', () => {
  it('follows the entity type: confirm for unsupported (R2-29), a text field confirmed as text (R2-58), any scale restated (R2-30)', () => {
    const c0 = content([circle('C1', 10), dim({ id: 'E-0001' }), text('E-0002', 'Ø12'), text('E-0003', 'NTS')], {}, [ledger({})]);
    const unsupported = record('E-0001', { status: 'unsupported', reasons: ['support:chamfer_notation_unsupported'] });
    expect(fieldActions(c0, unsupported)).toMatchObject({ offerConfirm: true, confirm: 'ok', correct: 'annotation', rebind: true, reject: true });
    expect(fieldActions(c0, { ...unsupported, binding: 'unbound' }).confirm).toBe('unbound');
    // a size text without dimension lines: a critical 'dimension' record on a text entity
    const sizeText = record('E-0002', { binding: 'unbound', reasons: ['binding:no_dimension_lines'] });
    expect(fieldActions(c0, sizeText)).toMatchObject({ confirm: 'ok', correct: 'text', rebind: false, reject: true });
    const titleScale = record('E-0003', { kind: 'scale', status: 'unsupported', binding: 'not_applicable', normalized: { value: 'NTS', governs: ['V1', 'V2'] } });
    expect(fieldActions(c0, titleScale)).toMatchObject({ offerConfirm: true, confirm: 'ok', correct: null, restate: true, rebind: false, reject: false });
    expect(fieldActions({ ...c0, recognition_pages: [ledger({ sheet_id: null })] }, titleScale).restate).toBe(false); // not placed
    // its text states no ratio (a misread): it is restated by its corrected text, stating one ratio (r3 finding 0)
    expect([restatesByText(c0, titleScale), scaleTextIssue(c0, titleScale, 'SCALE 1:1'), scaleTextIssue(c0, titleScale, 'SCALE ea')]).toEqual([true, null, 'format']);
    // saved before `governs` (R2-30): a scale text names no view, a view's own record (no entity) scales its view
    const ev = { ...titleScale.evidence, view_id: 'V2' };
    expect(fieldActions(c0, { ...titleScale, normalized: { value: 'NTS' }, evidence: ev })).toMatchObject({ offerConfirm: true, restate: false });
    expect(fieldActions(c0, record('S2/V2', { kind: 'scale', binding: 'not_applicable', normalized: { value: '1:2' }, evidence: ev })).restate).toBe(true);
    expect(fieldActions(c0, record('E-0404', { status: 'stale' })).confirm).toBe('entity_missing');
  });

  it('drops only the decisions on changed fields, and withdraws a pending decision (C2, R2-28)', () => {
    const pending: DraftCommand[] = [
      { op: 'review_fields', decisions: [{ id: 'E-0011', action: 'confirm', signature: 's11' }, { id: 'E-0012', action: 'confirm', signature: 's12' }] },
      { op: 'edit_annotation', id: 'E-0011', fields: { nominal: '20' }, signature: 's11' },
      { op: 'transform', ids: ['E-0011'], dx: 1 },
      { op: 'acknowledge_condition', source_id: 'SRC1', page_index: 1, code: 'glyph_below_min', bbox: null },
    ];
    expect([...pendingDecisions(pending)]).toEqual([
      ['E-0011', 'correct'],
      ['E-0012', 'confirm'],
      ['SRC1:1:glyph_below_min:null', 'acknowledge'],
    ]);
    expect(withoutDecisions(pending, new Set(['E-0011']))).toEqual([
      { op: 'review_fields', decisions: [{ id: 'E-0012', action: 'confirm', signature: 's12' }] },
      { op: 'transform', ids: ['E-0011'], dx: 1 }, // an edit, not a decision: it stays
      pending[3],
    ]);
    expect(withoutDecisions(pending, new Set(['SRC1:1:glyph_below_min:null']))).toHaveLength(3);
  });

  it('signs a decision with the field revision seen, and never carries an unsigned one onto another version (C2, R2-28)', () => {
    const seen = content([], { 'E-0011': record('E-0011', { revision: 'r11' }), 'E-0012': record('E-0012') });
    expect(signedBy(seen, 'E-0011')).toEqual({ signature: 'r11' });
    expect(signedBy(seen, 'E-0012')).toEqual({}); // a record saved before revisions: the decision cannot name it
    const pending: DraftCommand[] = [
      { op: 'review_fields', decisions: [{ id: 'E-0011', action: 'confirm', ...signedBy(seen, 'E-0011') }, { id: 'E-0012', action: 'confirm', ...signedBy(seen, 'E-0012') }] },
      { op: 'set_targets', id: 'E-0012', refs: ['C1'] },
      { op: 'transform', ids: ['E-0012'], dx: 1 },
    ];
    expect(unsignedDecisions(pending, seen)).toEqual(['E-0012', 'E-0012']);
  });

  it('says why a field is stale from the recorded state, never the server’s English text (R2-79)', () => {
    const inv = (old: Record<string, unknown>, nw: Record<string, unknown>) => record('X', { review: [{ action: 'invalidate', at: '2026-10-29T10:00:00Z', reason: 'target deleted: C1', old, new: nw }] });
    expect(staleReason(inv({ binding: 'resolved' }, { binding: 'stale' }))).toEqual({ code: 'target', at: '2026-10-29T10:00:00Z' });
    expect(staleReason(inv({ binding: 'resolved', signature: 'a' }, { binding: 'resolved', signature: 'b' })).code).toBe('changed');
    expect(staleReason(record('X'))).toEqual({ code: 'changed', at: null });
  });
});

describe('ledger and runs', () => {
  it('reads page conditions with their box and their acknowledgement (C1)', () => {
    const ack = { by: 'person-a', at: '2026-10-29T10:00:00Z', note: '' };
    const p = ledger({ conditions: ['reader_failed:model', { code: 'glyph_below_min', bbox: [1, 2, 3, 4], detail: '', acknowledged: ack }] });
    expect(pageConditions(p.conditions)).toEqual([
      { code: 'reader_failed:model', bbox: null, acknowledged: null }, // content saved before boxes: a bare code
      { code: 'glyph_below_min', bbox: [1, 2, 3, 4], detail: '', acknowledged: ack },
    ]);
  });

  it('filters records by status, kind, criticality and the server’s blocking list', () => {
    const recs = { A: record('A', { field_id: 'F-2', status: 'auto_accepted' }), B: record('B', { field_id: 'F-10' }), C: record('C', { field_id: 'F-1', kind: 'roughness', status: 'rejected', critical: false }) };
    const rs = recordsOf(content([], recs));
    expect(rs.map((r) => r.field_id)).toEqual(['F-1', 'F-2', 'F-10']);
    expect(filterRecords(rs, { status: 'open', kind: 'all', criticalOnly: false }).map((r) => r.entity_id)).toEqual(['B']);
    expect(filterRecords(rs, { status: 'blocking', kind: 'all', criticalOnly: false }, new Set(['A'])).map((r) => r.entity_id)).toEqual(['A']);
    expect(filterRecords(rs, { status: 'all', kind: 'roughness', criticalOnly: false }).map((r) => r.entity_id)).toEqual(['C']);
  });

  it('formats normalized readings and summarises runs', () => {
    expect(annotationText('fcf', { symbol: 'position', zone_diameter: true, value: '0.05', material: 'M', datums: [{ letter: 'A' }, { letter: 'B', material: 'M' }] })).toBe('⌖ | Ø0.05(M) | A | B(M)');
    expect(annotationText('roughness', { parameter: 'Rz', value: '6.3', unit: 'µm', limit: 'U', cutoff: '0.8' })).toBe('U 0.8/Rz 6.3');
    expect(annotationText('dimension', { nominal: '20', prefix: 'Ø', tolerance: { kind: 'fit', fit: 'H7' } })).toBe('Ø20H7');
    expect(annotationText('dimension', { tolerance: { kind: 'limits', limit_upper: '20.021', limit_lower: '20.000' } })).toBe('20.000–20.021');
    expect(annotationText('scale', { value: '1:2', scale: 0.5, scale_source: 'derived', view_id: 'V2' })).toBe('1:2 (derived)');
    expect(annotationText('scale', { value: null, scale_source: 'unknown' }, (s) => `<${s}>`)).toBe('— (<unknown>)');
    expect(flowRows([{ reader: 'model', provider: 'openai', crops: 12, bytes: 40960, extra: { x: 1 } }])).toEqual([{ label: 'model', fields: [['reader', 'model'], ['provider', 'openai'], ['crops', '12'], ['bytes', '40960']] }]);
    expect(flowRows({ model_enabled: false })).toEqual([{ label: '', fields: [['model_enabled', 'false']] }]);
  });

  it('reads runs and page catalogs in the server shapes; a degraded page is retryable (C5)', () => {
    const page = (index: number, status: RunPage['status'], extra: Partial<RunPage> = {}): RunPage => ({
      index, page_id: `P-${index + 1}`, page_hash: null, status, attempt: 1, cached: false, cache_from: null, has_result: false, has_render: false,
      summary: {}, error: null, timings: {}, started_at: null, finished_at: null, ...extra,
    });
    const run: RecognitionRun = {
      id: 'R1', project_id: 'P', file_version_id: 'FV', source: { sha256: 'ab', kind: 'pdf', name: 'part.pdf' }, status: 'partial',
      execution_policy: 'standard', options: { pages: [0, 3, 6, 7], readers: { model: false }, source_format: 'pdf', capture: 'scan', sheet_size: null },
      profile: 'dr-2d/1', versions: { extractor: '1' }, model_snapshot: null, page_count: 9, cancel_requested: false,
      data_flow: { model_reader: { requested: false, enabled: false }, calls: 0, crops: 0, bytes: 0, discarded: 0 },
      document_id: null, applied_version_id: null, error: null, created_by: 'U', created_at: '2026-10-29T00:00:00Z', updated_at: '2026-10-29T00:00:00Z',
      pages: [
        page(0, 'succeeded', { has_result: true, timings: { total_s: 2.5, stages: { extract: 1.5 } } }),
        page(3, 'needs_review', { has_result: true, retryable: true, summary: { conditions: ['reader_failed:model'] } }),
        page(6, 'failed', { retryable: true, error: { code: 'page_too_large', message: '…' } }),
        page(7, 'canceled', { retryable: true }),
      ],
      counts: { succeeded: 1, needs_review: 1, failed: 1, canceled: 1 },
    };
    expect(isRunTerminal(run)).toBe(true);
    expect(isRunTerminal({ status: 'running' })).toBe(false);
    expect(retryablePages(run)).toEqual([3, 6, 7]); // as the server says
    expect(run.pages!.map(isDegraded)).toEqual([false, true, false, false]);
    expect(runHasResults(run)).toBe(true);
    expect(pageCounts(run)).toEqual(run.counts);
    expect(run.pages!.map(pageSeconds)).toEqual([2.5, null, null, null]);
    expect(flowRows(run.data_flow)[0]).toEqual({ label: '', fields: [['calls', '0'], ['crops', '0'], ['bytes', '0'], ['discarded', '0']] });
    const catalog: PageCatalog = {
      file_version_id: 'FV', name: 'part.pdf', sha256: 'ab', kind: 'pdf', format: 'pdf', page_count: 3, limits: { max_run_pages: 50, max_source_bytes: 52428800 },
      pages: [0, 1, 2].map((i) => ({ index: i, page_id: `P-${i + 1}`, width_mm: 420, height_mm: 297, status: i === 1 ? 'failed' : 'ok', error: i === 1 ? { code: 'page_render_failed', message: '…' } : null })),
    };
    expect(selectablePages(catalog)).toEqual([0, 2]); // a page that cannot be read is listed, never chosen
  });
});

type RunPage = NonNullable<RecognitionRun['pages']>[number];
