// Recognition review and run helpers (pure). The server is the only judge of recognition (contract C6): record
// statuses, signatures and the exact / draft summary (`checks['drawing.recognition']`) come from the saved version, and
// a pending edit is evaluated when it is saved. These helpers read what the version carries, map evidence boxes from
// page paper millimetres into model space through the page's sheet, say which decisions a person can send on a
// record (the preconditions of the server's commands, so a decision is never refused at save), and what the pending,
// unsaved commands decide.

import {
  ACCEPTED_STATUSES,
  EDITABLE_FIELDS,
  GDT_GLYPHS,
  MAX_DIMLFAC,
  TARGETED_TYPES,
  TEXT_TYPES,
  type DimensionEntity,
  type DraftCommand,
  type DraftContent,
  type DraftSheet,
  type FieldBinding,
  type FieldKind,
  type FieldRecord,
  type FieldStatus,
  type GdtSymbol,
  type PageCondition,
  type PageLedgerEntry,
  type Signed,
  type Tolerance,
} from '../../api/drafting';
import type { PageCatalog, RecognitionPageStatus, RecognitionRun, RecognitionRunPage, RecognitionRunStatus } from '../../api/recognition';
import { datumCellText, fcfToleranceText, roughnessRequirement } from './annotations';
import { dimensionText, type BBox } from './geometry';

export const isAccepted = (s: FieldStatus): boolean => ACCEPTED_STATUSES.includes(s);

/** Page-condition prefix of a reader that failed or did not run (annotation_spec.READER_FAILED). */
export const READER_FAILED = 'reader_failed:';

export function hasRecognition(c: Pick<DraftContent, 'recognition' | 'recognition_pages'>): boolean {
  return Object.keys(c.recognition ?? {}).length > 0 || (c.recognition_pages ?? []).length > 0;
}

/** Records in field-id order (F-1, F-2, … F-10). */
export function recordsOf(c: Pick<DraftContent, 'recognition'>): FieldRecord[] {
  const num = (r: FieldRecord) => parseInt(r.field_id.replace(/\D/g, ''), 10) || 0;
  return Object.values(c.recognition ?? {}).sort((a, b) => num(a) - num(b));
}

/** `blocking`: the critical fields the server's summary lists as keeping the version a draft. */
export type StatusFilter = 'all' | 'open' | 'blocking' | FieldStatus;
export interface FieldFilter {
  status: StatusFilter;
  kind: 'all' | FieldKind;
  criticalOnly: boolean;
}

/** Open = still needs a person: not accepted and not rejected. */
export const isOpen = (r: FieldRecord): boolean => !isAccepted(r.status) && r.status !== 'rejected';

/** `blocking` holds the record keys of the server's open critical items. */
export function filterRecords(records: FieldRecord[], f: FieldFilter, blocking: ReadonlySet<string> = new Set()): FieldRecord[] {
  const status = (r: FieldRecord) => (f.status === 'all' ? true : f.status === 'open' ? isOpen(r) : f.status === 'blocking' ? blocking.has(r.entity_id) : r.status === f.status);
  return records.filter((r) => status(r) && (f.kind === 'all' || r.kind === f.kind) && (!f.criticalOnly || r.critical));
}

// ─── evidence boxes ────────────────────────────────────────────────────────

/** Page paper mm (origin lower-left, y up) → model space of the sheet that holds the page: origin + paper / scale. */
export function paperBoxToModel(sheet: Pick<DraftSheet, 'origin' | 'scale'>, b: readonly [number, number, number, number]): BBox {
  const k = 1 / sheet.scale;
  const [ox, oy] = sheet.origin;
  const xs = [ox + b[0] * k, ox + b[2] * k];
  const ys = [oy + b[1] * k, oy + b[3] * k];
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

/** The ledger page of a record's evidence: same source and page label, and the same page content when both state
 * a page hash (a different hash is another page, never mapped by its label). */
export function evidencePage(c: Pick<DraftContent, 'recognition_pages'>, r: FieldRecord): PageLedgerEntry | null {
  const ev = r.evidence;
  const page = (c.recognition_pages ?? []).find((p) => p.source_id === ev.source_id && p.page_id === ev.page_id);
  if (!page) return null;
  if (ev.page_hash && page.page_hash && ev.page_hash !== page.page_hash) return null;
  return page;
}

/** The sheet a record's page was placed on, or null when the page has no sheet in this content. */
export function recordSheet(c: Pick<DraftContent, 'recognition_pages' | 'sheets'>, r: FieldRecord): DraftSheet | null {
  const page = evidencePage(c, r);
  return (page?.sheet_id && c.sheets.find((s) => s.id === page.sheet_id)) || null;
}

/** Evidence box of a record in model space, or null when its page has no sheet in this content. */
export function evidenceBox(c: Pick<DraftContent, 'recognition_pages' | 'sheets'>, r: FieldRecord): BBox | null {
  const sheet = recordSheet(c, r);
  return sheet ? paperBoxToModel(sheet, r.evidence.bbox) : null;
}

// ─── why a field is stale ──────────────────────────────────────────────────

/** Why a stale field is stale, from the server's latest invalidation event (its recorded old / new state, never its
 * free text): a bound target is gone (`target`), or the field's content, definition, targets or scale changed since
 * it was accepted (`changed`, also when no event says more). */
export function staleReason(r: Pick<FieldRecord, 'review'>): { code: 'target' | 'changed'; at: string | null } {
  const ev = [...r.review].reverse().find((x) => x.action === 'invalidate');
  const lost = ev?.new?.binding === 'stale' && ev.old?.binding !== 'stale';
  return { code: lost ? 'target' : 'changed', at: ev?.at ?? null };
}

// ─── scales (contract C3) ──────────────────────────────────────────────────

/** The record carries a view's scale (server: drafting.states_scale): a `scale` field or a critical view label. It
 * cannot be rejected; it is confirmed or restated. */
export const statesScale = (r: Pick<FieldRecord, 'kind' | 'critical'>): boolean => r.kind === 'scale' || (r.kind === 'view_label' && r.critical);

/** The views a record's scale governs (`normalized.governs`, C3): restating the record restates them. Of a record
 * saved before `governs` existed, only a view's own scale record (no entity) governs its view (server:
 * drafting.governed_views); a scale text without `governs` names no view, so it is confirmed, not restated. */
export function governedViews(c: Pick<DraftContent, 'entities'>, r: Pick<FieldRecord, 'entity_id' | 'normalized' | 'evidence'>): string[] {
  const g = r.normalized.governs;
  if (Array.isArray(g)) return g.filter((v): v is string => typeof v === 'string');
  return !c.entities.some((e) => e.id === r.entity_id) && r.evidence.view_id ? [r.evidence.view_id] : [];
}

/** A scale as a person writes it: `n:m` (2:1, 1:2.5). */
export const VIEW_SCALE_PATTERN = /^\s*\d+(\.\d+)?\s*:\s*\d+(\.\d+)?\s*$/;

export type ScaleIssue = 'format' | 'not_placed' | 'range';

/** Why the server would refuse restating a record's scale as `value` (drafting._state_view_scale): not written n:m
 * with both sides above 0, the governed views not placed on a sheet here, or a DIMLFAC (sheet scale ÷ scale) outside
 * (0, MAX_DIMLFAC]. Null when it is accepted. */
export function scaleStatementIssue(c: Pick<DraftContent, 'entities' | 'recognition_pages' | 'sheets'>, r: FieldRecord, value: string): ScaleIssue | null {
  const [num, den] = value.split(':').map(Number);
  if (!VIEW_SCALE_PATTERN.test(value) || !(num > 0 && den > 0)) return 'format';
  const sheet = recordSheet(c, r);
  if (!sheet || !governedViews(c, r).length) return 'not_placed';
  const dimlfac = Number((sheet.scale / (num / den)).toFixed(12));
  return dimlfac > 0 && dimlfac <= MAX_DIMLFAC ? null : 'range';
}

/** The ratios n:m a text states (server: drafting._RATIO_IN_TEXT). */
export function statedRatios(text: string): string[] {
  return [...text.matchAll(/(\d+(?:\.\d+)?)\s*[:：∶]\s*(\d+(?:\.\d+)?)/g)].map((m) => `${m[1]}:${m[2]}`);
}

/** A record whose text does not state exactly one ratio (a misread such as "SCALE ea") is restated by its corrected
 * text (`edit_text`: the one ratio the text states is the scale, the views follow); any other record by its value
 * n:m (`edit_annotation {value}`: the server writes it into the one ratio its text states). */
export function restatesByText(c: Pick<DraftContent, 'entities'>, r: Pick<FieldRecord, 'entity_id'>): boolean {
  const e = c.entities.find((x) => x.id === r.entity_id);
  return !!e && TEXT_TYPES.includes(e.type) && statedRatios('text' in e ? String(e.text ?? '') : '').length !== 1;
}

/** Why the server would refuse restating a record's scale through its corrected text: it must state one ratio, which
 * is then judged as a value (`scaleStatementIssue`). */
export function scaleTextIssue(c: Pick<DraftContent, 'entities' | 'recognition_pages' | 'sheets'>, r: FieldRecord, text: string): ScaleIssue | null {
  const ratios = statedRatios(text);
  return ratios.length === 1 ? scaleStatementIssue(c, r, ratios[0]) : 'format';
}

// ─── decisions a person can send (server: cad/drafting.py commands) ───────

/** Field kinds whose record belongs to an entity of the drawing (server: drafting.ENTITY_KINDS). */
const ENTITY_KINDS: readonly FieldKind[] = ['dimension', 'fcf', 'roughness', 'datum', 'text'];
/** Bindings a critical field cannot be confirmed with (server: drafting.UNBOUND); bind it first with set_targets. */
const UNBOUND: readonly FieldBinding[] = ['unbound', 'ambiguous', 'stale'];

export interface FieldActions {
  /** Whether the server takes a confirm, or why not. */
  confirm: 'ok' | 'unbound' | 'entity_missing';
  /** A confirm is offered: the field is neither rejected nor already confirmed or corrected (whatever else its
   * status, unsupported included: the server confirms it). */
  offerConfirm: boolean;
  /** How the reading is corrected: the annotation editor (`edit_annotation`) or the text (`edit_text`, C4). */
  correct: null | 'annotation' | 'text';
  /** The record states a scale its views are placed for: it is restated `n:m` (C3). */
  restate: boolean;
  rebind: boolean;
  reject: boolean;
}

/** What a person can decide on a record, by the preconditions of the server's commands: a confirm needs the entity of
 * an entity kind, and a critical field needs a binding unless it is a text field, confirmed as the text it is (C4);
 * a record that states a scale is restated or confirmed, never rejected; targets are rebound on the entity types that
 * hold them. Whatever the decision does to the record is the server's to evaluate at save. */
export function fieldActions(c: Pick<DraftContent, 'entities' | 'recognition_pages' | 'sheets'>, r: FieldRecord): FieldActions {
  const e = c.entities.find((x) => x.id === r.entity_id);
  const ids = new Set(c.entities.map((x) => x.id));
  const scale = statesScale(r);
  const text = !!e && TEXT_TYPES.includes(e.type);
  const binding = r.targets.some((t) => !ids.has(t.entity_id)) ? 'stale' : r.binding;
  return {
    confirm: !e && ENTITY_KINDS.includes(r.kind) ? 'entity_missing' : r.critical && !text && UNBOUND.includes(binding) ? 'unbound' : 'ok',
    offerConfirm: r.status !== 'rejected' && r.status !== 'confirmed' && r.status !== 'corrected',
    correct: !e || scale ? null : text ? 'text' : e.type in EDITABLE_FIELDS ? 'annotation' : null,
    restate: scale && governedViews(c, r).length > 0 && !!recordSheet(c, r),
    rebind: !!e && !scale && TARGETED_TYPES.includes(e.type),
    reject: !scale && r.status !== 'rejected',
  };
}

/** The signature a decision on record `id` carries (contract C2): the field revision the person sees. */
export function signedBy(c: Pick<DraftContent, 'recognition'>, id: string): Signed {
  const revision = c.recognition?.[id]?.revision;
  return revision ? { signature: revision } : {};
}

// ─── pending (unsaved) decisions ───────────────────────────────────────────

export type PendingAction = 'confirm' | 'reject' | 'correct' | 'rebind' | 'acknowledge';

/** Key of one condition of a ledger page (an acknowledgement names it). */
export const conditionKey = (p: Pick<PageLedgerEntry, 'source_id' | 'page_index'>, cond: PageCondition): string =>
  `${p.source_id}:${p.page_index}:${cond.code}:${JSON.stringify(cond.bbox ?? null)}`;

/** What one command decides, by subject (a record key, or a page condition key). */
function decisionsOf(cmd: DraftCommand): [string, PendingAction][] {
  switch (cmd.op) {
    case 'review_fields':
      return cmd.decisions.map((d) => [d.id, d.action]);
    case 'acknowledge_condition':
      return [[conditionKey(cmd, cmd), 'acknowledge']];
    case 'edit_annotation':
    case 'drive_dimension':
    case 'edit_text':
      return [[cmd.id, 'correct']];
    case 'set_targets':
      return [[cmd.id, 'rebind']];
    case 'delete_entities': // deleting a recognised entity rejects its field
      return cmd.ids.map((id) => [id, 'reject']);
    default:
      return [];
  }
}

/** The person's pending decision on each subject (the last one in command order): shown on the record or condition
 * until the save evaluates it. */
export function pendingDecisions(commands: DraftCommand[]): Map<string, PendingAction> {
  return new Map(commands.flatMap(decisionsOf));
}

/** The commands without the decisions on these subjects: what withdrawing a pending decision removes, and what a
 * 409 `field_changed` drops (those decisions were made on a field that changed since). */
export function withoutDecisions(commands: DraftCommand[], subjects: ReadonlySet<string>): DraftCommand[] {
  return commands.flatMap((cmd): DraftCommand[] => {
    if (cmd.op === 'review_fields') {
      const decisions = cmd.decisions.filter((d) => !subjects.has(d.id));
      return decisions.length ? [{ ...cmd, decisions }] : [];
    }
    if (cmd.op === 'delete_entities') {
      const ids = cmd.ids.filter((id) => !subjects.has(id));
      return ids.length ? [{ ...cmd, ids }] : [];
    }
    return decisionsOf(cmd).some(([s]) => subjects.has(s)) ? [] : [cmd];
  });
}

/** The record keys of the pending decisions that name no field revision (made on a record the server had not stamped):
 * the server cannot tell whether such a field changed, so they are never carried onto another version (C2). */
export function unsignedDecisions(commands: DraftCommand[], seen: Pick<DraftContent, 'recognition'>): string[] {
  const blind = (id: string, d: Signed) => !!seen.recognition?.[id] && !d.signature;
  return commands.flatMap((cmd) => {
    if (cmd.op === 'review_fields') return cmd.decisions.filter((d) => blind(d.id, d)).map((d) => d.id);
    const signable = cmd.op === 'edit_annotation' || cmd.op === 'drive_dimension' || cmd.op === 'set_targets';
    return signable && blind(cmd.id, cmd) ? [cmd.id] : [];
  });
}

// ─── normalized text ───────────────────────────────────────────────────────

const str = (v: unknown): string | null => (typeof v === 'string' ? v : null);

/**
 * One-line text of annotation semantics through the same formatters as the canvas: a record's `normalized` dump,
 * a candidate, or the live entity (whose own geometry then supplies the measured value and the Ø / R default).
 * The display override is ignored: this is the reading, not what is shown. A scale reads `1:2 (derived)` /
 * `— (unknown)`; `scaleSource` names the source (translated by the caller).
 */
export function annotationText(kind: FieldKind, n: Record<string, unknown>, scaleSource: (code: string) => string = (s) => s): string {
  switch (kind) {
    case 'dimension': {
      if (n.type === 'dimension') return dimensionText({ ...(n as unknown as DimensionEntity), text_override: null }).text;
      if (str(n.nominal) == null && (n.tolerance as Tolerance | null | undefined)?.kind !== 'limits') return '—';
      const reading = { id: '', type: 'dimension', layer: '', origin: 'source', dimtype: 'linear', p1: [0, 0], p2: [0, 0], location: [0, 0], angle: 0, ...n, text_override: null } as DimensionEntity;
      return dimensionText(reading).text;
    }
    case 'fcf': {
      const sym = str(n.symbol);
      const glyph = sym && sym in GDT_GLYPHS ? GDT_GLYPHS[sym as GdtSymbol] : sym ?? '?';
      const datums = Array.isArray(n.datums) ? (n.datums as { letter: string; material?: 'M' | 'L' | null }[]).map(datumCellText) : [];
      return [glyph, fcfToleranceText({ zone_diameter: !!n.zone_diameter, value: str(n.value) ?? '?', material: (str(n.material) as 'M' | 'L' | null) ?? null, modifiers: (n.modifiers as string[]) ?? [] }), ...datums].join(' | ');
    }
    case 'roughness':
      return roughnessRequirement({ parameter: str(n.parameter) ?? '?', value: str(n.value) ?? '?', unit: (str(n.unit) as 'µm' | 'mm') ?? 'µm', cutoff: str(n.cutoff), limit: (str(n.limit) as 'U' | 'L' | null) ?? null });
    case 'datum':
      return str(n.letter) ?? '—';
    case 'scale': {
      const src = str(n.scale_source);
      return `${str(n.value) ?? '—'}${src ? ` (${scaleSource(src)})` : ''}`;
    }
    case 'view_label':
      return [str(n.name), str(n.scale)].filter(Boolean).join(' ') || '—';
    default: {
      const v = n.text ?? n.value;
      return typeof v === 'string' || typeof v === 'number' ? String(v) : Object.keys(n).length ? JSON.stringify(n) : '—';
    }
  }
}

// ─── runs ──────────────────────────────────────────────────────────────────

export const RUN_TERMINAL: readonly RecognitionRunStatus[] = ['partial', 'needs_review', 'failed', 'canceled', 'succeeded'];
export const isRunTerminal = (run: Pick<RecognitionRun, 'status'>): boolean => RUN_TERMINAL.includes(run.status);
const DONE: readonly RecognitionPageStatus[] = ['succeeded', 'needs_review'];

/** A finished page the server lets a person retry: a reader did not read it completely (degraded, C5). */
export const isDegraded = (p: Pick<RecognitionRunPage, 'status' | 'retryable'>): boolean => DONE.includes(p.status) && !!p.retryable;

/** Indexes of the pages a retry may rerun, as the server says (`retryable`: failed, canceled or degraded, C5); the
 * others keep their results. */
export function retryablePages(run: Pick<RecognitionRun, 'pages'>): number[] {
  return (run.pages ?? []).filter((p) => p.retryable).map((p) => p.index);
}

/** Indexes of the catalogued pages a run can choose (a page that cannot be read is listed but not selectable). */
export const selectablePages = (c: Pick<PageCatalog, 'pages'>): number[] => c.pages.filter((p) => p.status === 'ok').map((p) => p.index);

/** Seconds a page took: the server's timing, else its start / finish times (null while unknown). */
export function pageSeconds(p: Pick<RecognitionRunPage, 'timings' | 'started_at' | 'finished_at'>): number | null {
  if (typeof p.timings?.total_s === 'number') return p.timings.total_s;
  const s = p.started_at && p.finished_at ? (Date.parse(p.finished_at) - Date.parse(p.started_at)) / 1000 : NaN;
  return Number.isFinite(s) ? s : null;
}

/** A run whose pages produced something to open (at least one page succeeded or needs review). */
export function runHasResults(run: Pick<RecognitionRun, 'pages'>): boolean {
  return (run.pages ?? []).some((p) => DONE.includes(p.status));
}

export function pageCounts(run: Pick<RecognitionRun, 'pages'>): Partial<Record<RecognitionPageStatus, number>> {
  const out: Partial<Record<RecognitionPageStatus, number>> = {};
  for (const p of run.pages ?? []) out[p.status] = (out[p.status] ?? 0) + 1;
  return out;
}

export interface FlowRow {
  label: string;
  fields: [string, string][];
}

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const scalarFields = (o: Record<string, unknown>): [string, string][] =>
  Object.entries(o)
    .filter(([, v]) => typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean')
    .map(([k, v]) => [k, String(v)]);

/** Rows of a recorded data flow / model snapshot exactly as the server stored them (scalar fields per entry), so
 * the run page shows what was sent where without interpreting it. */
export function flowRows(flow: unknown): FlowRow[] {
  if (Array.isArray(flow)) return flow.filter(isObj).map((o, i) => ({ label: String(o.reader ?? o.provider ?? o.purpose ?? `#${i + 1}`), fields: scalarFields(o) }));
  if (!isObj(flow)) return [];
  const rows: FlowRow[] = [];
  const top = scalarFields(flow);
  if (top.length) rows.push({ label: '', fields: top });
  for (const [k, v] of Object.entries(flow)) {
    if (Array.isArray(v)) rows.push(...flowRows(v).map((r) => ({ ...r, label: `${k} · ${r.label}` })));
    else if (isObj(v)) rows.push({ label: k, fields: scalarFields(v) });
  }
  return rows;
}
