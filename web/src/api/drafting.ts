import { operationChoices } from './capabilities';
// Standalone 2D drawing documents (W6; server/app/api/drawing_documents.py, server/app/cad/drafting.py).
// A document belongs to a project only; every save is a new immutable version based on the head version
// (409 version_conflict when someone saved first). Execution, engineering check and acceptance stay separate.

import { request, buildUrl, currentToken, parseErrorBody } from './client';
import type { AcceptanceStatus, Assumption, CheckStatus, ExecutionPolicy, Verification } from './engineering';
import { filenameFromDisposition, saveBlob } from './blobs';

type UUID = string;
type Opt = { signal?: AbortSignal };
const enc = encodeURIComponent;

export type Pt = [number, number];
export type EntityOrigin = 'source' | 'ai' | 'person' | 'generated';
export type DimType = 'linear' | 'aligned' | 'angular' | 'diameter' | 'radius';

interface EntityBase {
  id: string;
  layer: string;
  color?: number | null;
  linetype?: string | null;
  origin: EntityOrigin;
  modified?: boolean;
  source_ref?: string | null;
}

export interface LineEntity extends EntityBase {
  type: 'line';
  p1: Pt;
  p2: Pt;
}
export interface PolylineEntity extends EntityBase {
  type: 'polyline';
  points: Pt[];
  bulges?: number[] | null;
  closed: boolean;
}
export interface CircleEntity extends EntityBase {
  type: 'circle';
  center: Pt;
  radius: number;
}
export interface ArcEntity extends EntityBase {
  type: 'arc';
  center: Pt;
  radius: number;
  start_angle: number;
  end_angle: number;
}
export interface TextEntity extends EntityBase {
  type: 'text';
  insert: Pt;
  text: string;
  height: number;
  rotation: number;
  align: 'left' | 'center' | 'right';
}
export interface MTextEntity extends EntityBase {
  type: 'mtext';
  insert: Pt;
  text: string;
  height: number;
  width?: number | null;
  rotation: number;
}
export interface LeaderEntity extends EntityBase {
  type: 'leader';
  points: Pt[];
  text: string;
  height: number;
  /** What the leader points at (contract C4: a leader field's targets are its refs, changed by `set_targets`). */
  refs?: string[];
}
// ─── manufacturing annotation semantics (server: cad/annotation_spec.py) ───
// Values of record are decimal strings exactly as written ("20", "20.000", "+0.021"); they are never parsed to
// floats for storage. A missing field stays null; nothing defaults to 0. Fit codes keep their case (H7 ≠ h7).

/** Exact decimal string as written. */
export type Dec = string;
export type ToleranceKind = 'symmetric' | 'deviation' | 'limits' | 'fit';
export const TOLERANCE_KINDS: readonly ToleranceKind[] = ['symmetric', 'deviation', 'limits', 'fit'];
/**
 * symmetric ±t: upper = "+t", lower = "-t"; deviation: signed upper ≥ lower; limits: limit_upper > limit_lower;
 * fit: a fit code (H7, h6, H7/g6), optionally with stated deviations.
 */
export interface Tolerance {
  kind: ToleranceKind;
  upper?: Dec | null;
  lower?: Dec | null;
  limit_upper?: Dec | null;
  limit_lower?: Dec | null;
  fit?: string | null;
  raw?: string;
}
export type DimPrefix = '' | 'Ø' | 'R' | 'SØ' | 'SR' | '□' | 'M';
export const DIM_PREFIXES: readonly DimPrefix[] = ['', 'Ø', 'R', 'SØ', 'SR', '□', 'M'];
export type DimUnit = 'mm' | 'in' | 'deg';

export interface DimensionEntity extends EntityBase {
  type: 'dimension';
  dimtype: DimType;
  p1?: Pt | null;
  p2?: Pt | null;
  center?: Pt | null;
  radius?: number | null;
  angle: number;
  location?: Pt | null;
  text_override?: string | null;
  dimlfac?: number;
  refs?: string[];
  /** Value as written; null = the measured value is shown. */
  nominal?: Dec | null;
  prefix?: DimPrefix;
  /** "2×": the number of equal features (2..999). */
  count?: number | null;
  tolerance?: Tolerance | null;
  /** Basic (theoretically exact, boxed). */
  basic?: boolean;
  /** Reference (parenthesised). */
  reference?: boolean;
  /** Kept verbatim: "THRU", "深10", "EQS". */
  suffix?: string;
  /** null = mm (linear) / deg (angular). */
  unit?: DimUnit | null;
}

export const GDT_SYMBOLS = [
  'straightness', 'flatness', 'circularity', 'cylindricity', 'profile_line', 'profile_surface', 'parallelism',
  'perpendicularity', 'angularity', 'position', 'concentricity', 'symmetry', 'circular_runout', 'total_runout',
] as const;
export type GdtSymbol = (typeof GDT_SYMBOLS)[number];
/** ISO 1101 glyphs (display only; the symbol name is the value of record). */
export const GDT_GLYPHS: Record<GdtSymbol, string> = {
  straightness: '⏤', flatness: '⏥', circularity: '○', cylindricity: '⌭', profile_line: '⌒', profile_surface: '⌓',
  parallelism: '∥', perpendicularity: '⟂', angularity: '∠', position: '⌖', concentricity: '◎', symmetry: '⌯',
  circular_runout: '↗', total_runout: '⌰',
};
export type MaterialCondition = 'M' | 'L';
export const GDT_MODIFIERS = ['P', 'F', 'T', 'U', 'E', 'CZ', 'ST'] as const;
export type GdtStandard = 'ISO1101' | 'ASME_Y14.5' | 'unknown';
/** One datum of a frame, in frame order (A|B|C ≠ B|A|C). */
export interface DatumRef {
  letter: string;
  material?: MaterialCondition | null;
}

/**
 * Placement of a symbol annotation in model space (server: the `_Symbol` docstring in cad/drafting.py, the single
 * definition): `insert` is the frame's lower-left corner (fcf), the check mark's vertex on the surface (roughness)
 * or the datum triangle's base midpoint on the feature (datum); `rotation` turns the symbol's own up axis; `height`
 * the lettering height h; `leader` the points from the target tip (first, arrow) to the symbol; `refs` the targets.
 */
interface AnnotationPlacement {
  insert: Pt;
  height?: number;
  rotation?: number;
  leader?: Pt[] | null;
  refs?: string[];
}

export interface FcfEntity extends EntityBase, AnnotationPlacement {
  type: 'fcf';
  symbol: GdtSymbol;
  zone_diameter?: boolean;
  value: Dec;
  material?: MaterialCondition | null;
  modifiers?: string[];
  datums?: DatumRef[];
  standard?: GdtStandard;
}

export const ROUGHNESS_PARAMETERS = ['Ra', 'Rz', 'Rq', 'Rt', 'Rp', 'Rv', 'Rsm', 'Rmax', 'Ry'] as const;
export type RoughnessProcess = 'any' | 'removal_required' | 'removal_prohibited';
export const ROUGHNESS_PROCESSES: readonly RoughnessProcess[] = ['any', 'removal_required', 'removal_prohibited'];
export const ROUGHNESS_LAYS = ['=', '⊥', 'X', 'M', 'C', 'R', 'P'] as const;
export type RoughnessLay = (typeof ROUGHNESS_LAYS)[number];
export type RoughnessStandard = 'ISO1302' | 'ISO21920' | 'GB/T131' | 'unknown';
/** Ra ≠ Rz: the parameter is kept as written and never converted. */
export interface RoughnessEntity extends EntityBase, AnnotationPlacement {
  type: 'roughness';
  parameter: string;
  value: Dec;
  unit?: 'µm' | 'mm';
  process?: RoughnessProcess;
  lay?: RoughnessLay | null;
  cutoff?: Dec | null;
  limit?: 'U' | 'L' | null;
  method?: string;
  all_around?: boolean;
  standard?: RoughnessStandard;
}

export interface DatumEntity extends EntityBase, AnnotationPlacement {
  type: 'datum';
  letter: string;
}
export interface HatchLoop {
  points?: Pt[] | null;
  bulges?: number[] | null;
  center?: Pt | null;
  radius?: number | null;
}
export interface HatchEntity extends EntityBase {
  type: 'hatch';
  loops: HatchLoop[];
  pattern: string;
  scale: number;
  angle: number;
  solid: boolean;
  boundary_refs?: string[];
}
export interface InsertEntity extends EntityBase {
  type: 'insert';
  block: string;
  insert: Pt;
  rotation: number;
  xscale: number;
  yscale: number;
}

export type DraftEntity =
  | LineEntity
  | PolylineEntity
  | CircleEntity
  | ArcEntity
  | TextEntity
  | MTextEntity
  | LeaderEntity
  | DimensionEntity
  | HatchEntity
  | InsertEntity
  | FcfEntity
  | RoughnessEntity
  | DatumEntity;
export type EntityType = DraftEntity['type'];
export type AnnotationEntity = FcfEntity | RoughnessEntity | DatumEntity;

export interface DraftLayer {
  name: string;
  color: number;
  linetype: string;
  lineweight: number;
  visible: boolean;
  locked: boolean;
  description?: string;
}

export interface DraftBlock {
  name: string;
  base: Pt;
  entities: DraftEntity[];
  description?: string;
  origin?: EntityOrigin;
}

export interface Reading {
  text: string;
  value?: number | null;
  source?: string | null;
  locator?: string | null;
}

export const TITLE_FIELDS = ['title', 'drawing_number', 'material', 'scale', 'sheet', 'revision', 'drawn_by', 'checked_by', 'date', 'company', 'project', 'units', 'weight', 'notes'] as const;
export type TitleField = (typeof TITLE_FIELDS)[number];
export const BOM_COLUMNS = ['item', 'number', 'name', 'qty', 'material', 'note'] as const;

export interface DraftSheet {
  id: string;
  name: string;
  size: 'A4' | 'A3' | 'A2' | 'A1' | 'A0' | 'custom';
  orientation: 'landscape' | 'portrait';
  width: number;
  height: number;
  scale: number;
  origin: Pt;
  draw_frame: boolean;
  title_block: Partial<Record<TitleField, string>>;
  title_readings: Partial<Record<TitleField, Reading>>;
  bom_columns: string[];
  bom: Record<string, string>[];
}

export type CalibrationStatus = 'unknown' | 'calibrated' | 'assumed';
export interface Calibration {
  status: CalibrationStatus;
  p1_px?: Pt | null;
  p2_px?: Pt | null;
  distance_mm?: number | null;
  mm_per_px?: number | null;
  assumption_id?: string | null;
  by?: string | null;
  at?: string | null;
}
export interface Underlay {
  id: string;
  sha256: string;
  name: string;
  content_type: string;
  width_px: number;
  height_px: number;
  file_version_id?: string | null;
  origin: Pt;
  rotation: number;
  opacity: number;
  visible: boolean;
  calibration: Calibration;
}

export interface OverrideRecord {
  text: string | null;
  author: 'source' | 'person' | 'ai';
  by?: string | null;
  at?: string | null;
}
export interface AnnotationProvenance {
  original?: Reading | null;
  override?: OverrideRecord | null;
  assumption?: string | null;
  measured?: number | null;
  unit: 'mm' | 'deg';
  displayed: string;
  consistent?: boolean | null;
  flags: string[];
}

export interface ConflictValue {
  value?: number | string | null;
  text: string;
  kind: 'displayed' | 'measured' | 'stated' | 'source';
  source?: string | null;
  locator?: string | null;
}
export interface Conflict {
  id: string;
  subject: string;
  kind: 'reading_mismatch' | 'duplicate_reading' | 'source_conflict';
  values: ConflictValue[];
  note: string;
  status: 'open' | 'resolved';
  resolution?: Record<string, unknown> | null;
}

export interface UnsupportedRow {
  type: string;
  count: number;
  preserved: boolean;
  handling: string;
  where?: string;
  handles?: string[];
}

export interface DraftSource {
  id: string;
  kind: 'text' | 'file_version' | 'image';
  name?: string;
  file_version_id?: string | null;
  sha256?: string;
  format?: 'dxf' | 'dwg';
  text?: string;
  width_px?: number;
  height_px?: number;
  [k: string]: unknown;
}

// ─── recognition records (server: annotation_spec.FieldRecord / PageLedgerEntry) ───

export type FieldKind = 'dimension' | 'fcf' | 'roughness' | 'datum' | 'text' | 'title' | 'bom' | 'view_label' | 'scale';
export const FIELD_KINDS: readonly FieldKind[] = ['dimension', 'fcf', 'roughness', 'datum', 'text', 'title', 'bom', 'view_label', 'scale'];
export type FieldBinding = 'resolved' | 'ambiguous' | 'unbound' | 'stale' | 'unsupported' | 'not_applicable';
export type FieldStatus = 'auto_accepted' | 'needs_review' | 'confirmed' | 'corrected' | 'rejected' | 'unsupported' | 'stale';
export const FIELD_STATUSES: readonly FieldStatus[] = ['needs_review', 'stale', 'unsupported', 'auto_accepted', 'confirmed', 'corrected', 'rejected'];
/** Statuses whose content was accepted (by the gate or a person); a changed signature makes them stale. */
export const ACCEPTED_STATUSES: readonly FieldStatus[] = ['auto_accepted', 'confirmed', 'corrected'];
export type TargetSub = 'circle' | 'arc' | 'edge' | 'start' | 'end' | 'center';

/** What one reader saw: `pdf_text` (vector characters), `tesseract`, `model` or `person`. */
export interface ReaderOutput {
  reader: string;
  version?: string;
  text?: string;
  score?: number | null;
}
export interface FieldEvidence {
  source_id: string;
  page_id: string;
  page_hash?: string;
  view_id?: string | null;
  /** Paper mm of the page: [x0, y0, x1, y1], origin lower-left of the visible page, y up. */
  bbox: [number, number, number, number];
  readers?: ReaderOutput[];
  primitives?: string[];
}
export interface TargetRef {
  entity_id: string;
  sub?: TargetSub | null;
  signature?: string;
}
export interface ReviewEvent {
  action: 'auto_accept' | 'confirm' | 'correct' | 'rebind' | 'reject' | 'invalidate';
  by?: string | null;
  at?: string | null;
  reason?: string;
  old?: Record<string, unknown> | null;
  new?: Record<string, unknown> | null;
}
export interface FieldRecord {
  field_id: string;
  entity_id: string;
  kind: FieldKind;
  raw: string;
  evidence: FieldEvidence;
  /** Semantic dump at recognition (the entity's semantic fields). */
  normalized: Record<string, unknown>;
  candidates: Record<string, unknown>[];
  /** The entity's `refs` with their sub-objects, rebuilt from the refs on every save (the refs are the one store of
   * targets, changed only by `set_targets`). */
  targets: TargetRef[];
  binding: FieldBinding;
  status: FieldStatus;
  critical: boolean;
  reasons: string[];
  /** The signature an acceptance is bound to (null while the field is open). */
  signature?: string | null;
  /** The field's revision: its record signature as saved in this version (content, definition, targets, scale),
   * stamped by the server on every save. A decision on the field names it (`signature`), and the server refuses the
   * decision once the field changed (contract C2). */
  revision?: string | null;
  review: ReviewEvent[];
  run_id?: string | null;
}
export type LedgerStatus = 'succeeded' | 'needs_review' | 'failed' | 'canceled' | 'not_selected';
/** Paper mm of a page: [x0, y0, x1, y1], origin lower-left of the visible page, y up. */
export type PaperBox = [number, number, number, number];
/** A person's acknowledgement of a page condition (contract C1): who and when. A re-run keeps it only for the same
 * page content and the same condition (code and box). */
export interface Acknowledgement {
  by?: string | null;
  at?: string | null;
  note?: string;
}
/** A page condition (server: annotation_spec.LedgerCondition): its code (`reader_failed:<reader>` or a profile limit),
 * the paper box it covers (null = the whole page) and a person's acknowledgement (null while it keeps the page a
 * draft). */
export interface PageCondition {
  code: string;
  bbox: PaperBox | null;
  detail?: string;
  acknowledged?: Acknowledgement | null;
}
export interface PageLedgerEntry {
  source_id: string;
  run_id?: string | null;
  page_index: number;
  page_id: string;
  page_hash?: string;
  status: LedgerStatus;
  sheet_id?: string | null;
  paper_scale_status?: string | null;
  error?: string | null;
  /** Front-end conditions of the page: `reader_failed:<reader>` (a reader failed or did not run) or a profile limit,
   * each with its box and acknowledgement (a bare code in content saved before them); read them with
   * {@link pageConditions}. */
  conditions?: (string | PageCondition)[];
}

export interface CheckItem {
  rule: string;
  status: 'passed' | 'failed' | 'warning';
  message: string;
  ids?: string[];
}
export interface CheckReport {
  check: string;
  status: CheckStatus | 'passed' | 'failed' | 'unknown';
  items?: CheckItem[];
  mismatches?: string[];
  reason?: string;
  [k: string]: unknown;
}

/** One page that keeps the replica a draft, with why: its status (`failed`, `canceled`), `paper_scale:<status>`,
 * `view_scale:<view>:<source>` or `condition:<code>` (server: drafting.page_issues). */
export interface RecognitionOpenPage {
  source_id: string;
  page_id: string;
  page_index: number;
  issues: string[];
}
/** `checks['drawing.recognition']` of a saved version: the server's recognition summary (drafting.recognition_summary)
 * and the one judge of exact vs draft (contract C6); `passed` when the replica is exact. */
export interface RecognitionCheck extends CheckReport {
  replica: 'exact' | 'draft';
  fields: number;
  critical: number;
  by_status: Partial<Record<FieldStatus, number>>;
  /** Critical fields not accepted with a current signature (rejected ones do not count). */
  open_critical: number;
  open_items: { entity_id: string; field_id: string; kind: FieldKind; status: FieldStatus; binding: FieldBinding; reasons: string[] }[];
  open_conflicts: number;
  view_scales: { trusted: number; calibrated: number; open: number };
  pages: { total: number; selected: number; not_selected: number; readers_failed: number; status: 'complete' | 'incomplete'; open: RecognitionOpenPage[] };
}

/** The recognition check of a version, or null when it did not run (a drawing without recognition, a skipped check). */
export function recognitionCheck(v: Pick<VersionFull, 'checks'>): RecognitionCheck | null {
  const c = v.checks['drawing.recognition'];
  return c && (c.replica === 'exact' || c.replica === 'draft') ? (c as RecognitionCheck) : null;
}

/** The conditions of a ledger page (or the codes of a run page's summary), each with its box and acknowledgement. */
export function pageConditions(list: unknown): PageCondition[] {
  if (!Array.isArray(list)) return [];
  return list.flatMap((c): PageCondition[] => {
    if (typeof c === 'string') return [{ code: c, bbox: null, acknowledged: null }];
    if (c && typeof c === 'object' && typeof (c as PageCondition).code === 'string') {
      const x = c as PageCondition;
      return [{ code: x.code, bbox: x.bbox ?? null, detail: x.detail, acknowledged: x.acknowledged ?? null }];
    }
    return [];
  });
}

/** The record keys a 409 `field_changed` names (contract C2): the fields that changed since the person decided. */
export function changedFieldIds(details: Record<string, unknown>): string[] {
  return Array.isArray(details.ids) ? details.ids.filter((x): x is string => typeof x === 'string') : [];
}

export interface VersionFile {
  format: 'dxf' | 'dwg';
  sha256: string;
  bytes: number;
  version: string;
  path: string;
}

export type DraftingOrigin = 'empty' | 'text' | 'file' | 'image' | 'edit' | 'restore' | 'calibrate' | 'recognition';
export type ScaleStatus = 'unknown' | 'calibrated' | 'assumed' | 'native';
export type OutputStatus = 'succeeded' | 'partial';

export interface VersionBrief {
  id: UUID;
  document_id: UUID;
  version_no: number;
  label: string;
  parent_id: UUID | null;
  restored_from_id: UUID | null;
  origin: DraftingOrigin;
  execution_policy: ExecutionPolicy;
  check_status: CheckStatus;
  acceptance_status: AcceptanceStatus;
  output_status: OutputStatus;
  scale_status: ScaleStatus;
  verification: Verification;
  labels: string[];
  /** unverified: the DWG file was written, its read-back check is closed by Turbo (generation reliability N). */
  dwg_status: 'passed' | 'failed' | 'unavailable' | 'unverified' | null;
  files: VersionFile[];
  entity_count: number;
  entity_types: Record<string, number>;
  conflicts_open: number;
  unsupported_count: number;
  commands: string[];
  note: string;
  manifest_sha256: string;
  content_hash: string;
  simulated: boolean;
  created_by: UUID;
  created_at: string;
}

export interface DraftContent {
  sheets: DraftSheet[];
  layers: DraftLayer[];
  entities: DraftEntity[];
  blocks: DraftBlock[];
  underlays: Underlay[];
  next_entity_no?: number;
  provenance: Record<string, AnnotationProvenance>;
  conflicts: Conflict[];
  assumptions: Assumption[];
  open_questions: string[];
  /** Recognition records keyed by entity id (absent / empty on drawings that were not recognised). */
  recognition?: Record<string, FieldRecord>;
  /** One entry per page of each recognised source. */
  recognition_pages?: PageLedgerEntry[];
}

export interface VersionFull extends VersionBrief, DraftContent {
  sources: DraftSource[];
  calibration: Record<string, unknown>;
  unsupported: UnsupportedRow[];
  checks: Record<string, CheckReport>;
  dwg: Record<string, unknown>;
  manifest: Record<string, unknown>;
  ai: { simulated: boolean; model_id: string; summary: string; questions: string[]; repairs: number } | null;
  commands_detail: Record<string, unknown>[];
}

export interface DrawingDocument<V = VersionBrief> {
  id: UUID;
  project_id: UUID;
  number: string;
  title: string;
  description: string;
  status: 'draft' | 'released';
  head_version_id: UUID | null;
  head_version_no: number;
  created_by: UUID;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
  head: V | null;
}

export type CreateMode = 'empty' | 'text' | 'file' | 'image';
export interface DocumentCreate {
  title: string;
  number?: string;
  description?: string;
  mode: CreateMode;
  /** Absent: the project default (S5); the server resolves and freezes it. */
  execution_policy?: ExecutionPolicy;
  text?: string;
  file_version_id?: UUID;
  sheet?: Partial<Pick<DraftSheet, 'size' | 'orientation' | 'scale'>>;
}

/** One edit command (server: cad/drafting.py Command). */
export type DraftCommand =
  | { op: 'add_entities'; entities: Partial<DraftEntity>[] }
  | { op: 'delete_entities'; ids: string[] }
  | { op: 'transform'; ids: string[]; dx?: number; dy?: number; rotate?: number; center?: Pt | null; copy?: boolean }
  | { op: 'update_entity'; id: string; set: Record<string, unknown> }
  | { op: 'set_entity_layer'; ids: string[]; layer: string }
  | { op: 'upsert_layer'; layer: DraftLayer }
  | { op: 'set_layer_visibility'; name: string; visible: boolean }
  /** Text content; on a recognised text field it is the field's correction (C4). */
  | { op: 'edit_text'; id: string; text: string; height?: number }
  | { op: 'edit_dimension'; id: string; text_override: string | null }
  | { op: 'define_block'; block: DraftBlock }
  | { op: 'insert_block'; block: string; insert: Pt; rotation?: number; xscale?: number; yscale?: number; layer?: string }
  | { op: 'set_title_block'; sheet_id?: string; fields: Record<string, string> }
  | { op: 'set_bom'; sheet_id?: string; rows: Record<string, string>[]; columns?: string[] }
  | { op: 'set_sheet'; sheet_id?: string; set: Record<string, unknown> }
  | { op: 'set_underlay'; id: string; set: Record<string, unknown> }
  | { op: 'calibrate'; underlay_id: string; p1_px: Pt; p2_px: Pt; distance_mm: number }
  | { op: 'resolve_conflict'; conflict_id: string; value?: number | string | null; note?: string }
  /** A person's decision on an AI / rule assumption, recorded in the new version (W0 §2.2). */
  | { op: 'confirm_assumption'; assumption_id: string; note?: string }
  /** Source correction of an annotation's semantic fields (not a display override, not a geometry change), or the
   * restatement `{value: "n:m"}` of a record that states a scale (the views it governs follow, contract C3). */
  | ({ op: 'edit_annotation'; id: string; fields: Record<string, unknown> } & Signed)
  /** Diameter / radius dimensions only: the value drives the circle / arc radius (geometry changes). */
  | ({ op: 'drive_dimension'; id: string; value: Dec } & Signed)
  /** Rebind an annotation (or a leader, C4) to the given target entities. */
  | ({ op: 'set_targets'; id: string; refs: string[] } & Signed)
  /** A person's explicit decisions, one per field (at least one); there is no confirm-all. */
  | { op: 'review_fields'; decisions: ReviewDecision[] }
  /** A person acknowledges one condition (code and box, as the ledger lists it) of a recognised page (contract C1): it
   * stays a page fact and no longer keeps the replica a draft. */
  | { op: 'acknowledge_condition'; source_id: string; page_index: number; code: string; bbox: PaperBox | null; note?: string };

/** A decision on a recognised field names the field revision the person saw (`FieldRecord.revision`); one made on a
 * field that changed since is refused with 409 `field_changed` (contract C2). */
export interface Signed {
  signature?: string;
}

export interface ReviewDecision extends Signed {
  /** Key of the field record (the entity id, or `<sheet>/<view>` for a view scale no text states). */
  id: string;
  action: 'confirm' | 'reject';
  reason?: string;
}

/** Entity types whose targets are their `refs`, changed only by `set_targets` (server: drafting.ANNOTATION_TYPES, plus
 * the leader of contract C4). */
export const TARGETED_TYPES: readonly EntityType[] = ['dimension', 'fcf', 'roughness', 'datum', 'leader'];
/** Entity types of a text field: confirmed as the text it is, corrected with `edit_text` (contract C4). */
export const TEXT_TYPES: readonly EntityType[] = ['text', 'mtext', 'leader'];
/** mm: a dimension drives a circle / arc only when bound to it at its radius within this (server: drafting.ATTACH_TOL). */
export const ATTACH_TOL = 0.05;
/** The largest DIMLFAC a dimension takes (server: drafting.Dimension.dimlfac). */
export const MAX_DIMLFAC = 1e4;

const DIM_SEMANTIC_FIELDS = ['nominal', 'prefix', 'count', 'tolerance', 'basic', 'reference', 'suffix', 'unit'] as const;
/** The only keys `edit_annotation.fields` may hold per entity type (server: cad/drafting.py EDITABLE_FIELDS). */
export const EDITABLE_FIELDS: Readonly<Record<'dimension' | 'fcf' | 'roughness' | 'datum', readonly string[]>> = {
  dimension: DIM_SEMANTIC_FIELDS,
  fcf: ['symbol', 'zone_diameter', 'value', 'material', 'modifiers', 'datums', 'standard'],
  roughness: ['parameter', 'value', 'unit', 'process', 'lay', 'cutoff', 'limit', 'method', 'all_around', 'standard'],
  datum: ['letter'],
};

// ─── endpoints ─────────────────────────────────────────────────────────────

export const listDrawingDocuments = (projectId: UUID, includeArchived = false, o: Opt = {}) =>
  request<DrawingDocument[]>(`/projects/${enc(projectId)}/drawing-documents`, {
    query: { include_archived: includeArchived || undefined },
    signal: o.signal,
  });

export const createDrawingDocument = (projectId: UUID, body: DocumentCreate, o: Opt = {}) =>
  request<DrawingDocument<VersionFull>>(`/projects/${enc(projectId)}/drawing-documents`, { method: 'POST', body: operationChoices(body), signal: o.signal });

export const getDrawingDocument = (documentId: UUID, o: Opt = {}) =>
  request<DrawingDocument<VersionFull>>(`/drawing-documents/${enc(documentId)}`, { signal: o.signal });

export const patchDrawingDocument = (
  documentId: UUID,
  body: { title?: string; description?: string; status?: 'draft' | 'released'; archived?: boolean },
  o: Opt = {},
) => request<DrawingDocument>(`/drawing-documents/${enc(documentId)}`, { method: 'PATCH', body, signal: o.signal });

export const listDrawingVersions = (documentId: UUID, o: Opt = {}) =>
  request<VersionBrief[]>(`/drawing-documents/${enc(documentId)}/versions`, { signal: o.signal });

export const getDrawingVersion = (documentId: UUID, ref: string | number, o: Opt = {}) =>
  request<VersionFull>(`/drawing-documents/${enc(documentId)}/versions/${enc(String(ref))}`, { signal: o.signal });

export const saveDrawingVersion = (
  documentId: UUID,
  body: { base_version_id: UUID; commands: DraftCommand[]; execution_policy?: ExecutionPolicy; note?: string },
  o: Opt = {},
) => request<DrawingDocument<VersionFull>>(`/drawing-documents/${enc(documentId)}/versions`, { method: 'POST', body: operationChoices(body), signal: o.signal });

export const restoreDrawingVersion = (
  documentId: UUID,
  body: { base_version_id: UUID; version_id: UUID; execution_policy?: ExecutionPolicy; note?: string },
  o: Opt = {},
) => request<DrawingDocument<VersionFull>>(`/drawing-documents/${enc(documentId)}/restore`, { method: 'POST', body: operationChoices(body), signal: o.signal });

export const calibrateUnderlay = (
  documentId: UUID,
  body: { base_version_id: UUID; underlay_id: string; p1_px: Pt; p2_px: Pt; distance_mm: number; note?: string },
  o: Opt = {},
) => request<DrawingDocument<VersionFull>>(`/drawing-documents/${enc(documentId)}/calibrate`, { method: 'POST', body, signal: o.signal });

async function fetchAuthed(path: string, signal?: AbortSignal): Promise<{ blob: Blob; filename: string | null }> {
  const token = currentToken();
  const res = await fetch(buildUrl(path), { headers: token ? { Authorization: `Bearer ${token}` } : {}, signal });
  if (!res.ok) throw parseErrorBody(res.status, await res.text().catch(() => ''), res.statusText);
  return { blob: await res.blob(), filename: filenameFromDisposition(res.headers.get('Content-Disposition')) };
}

/** Download one file of a version (dxf / dwg / manifest) or the whole package. */
export async function downloadDrawingFile(versionId: UUID, what: 'dxf' | 'dwg' | 'manifest' | 'package', fallbackName: string, o: Opt = {}): Promise<void> {
  const path = what === 'package' ? `/drawing-document-versions/${enc(versionId)}/package.zip` : `/drawing-document-versions/${enc(versionId)}/files/${what}`;
  const { blob, filename } = await fetchAuthed(path, o.signal);
  saveBlob(blob, filename ?? fallbackName);
}

/** Object URL of an underlay image (the caller revokes it). */
export async function underlayUrl(versionId: UUID, underlayId: string, o: Opt = {}): Promise<string> {
  const { blob } = await fetchAuthed(`/drawing-document-versions/${enc(versionId)}/underlays/${enc(underlayId)}`, o.signal);
  return URL.createObjectURL(blob);
}
