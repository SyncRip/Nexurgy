// Appearance (automatic semantic coloring) API: one immutable appearance revision per part or assembly revision,
// next to the geometry it colors, and derived STEP exports. Mirrors task 10-27-automatic-coloring design §2 and §5
// (server/app/appearance/contract.py, resolve.py and the appearance routes). Colors are canonical 8-bit sRGB hex
// ("#RRGGBB"); alpha is a separate web-only opacity. Targets name semantic objects (part, occurrence path, face
// region), never a mesh or topology index.

import { downloadBlob } from './blobs';
import { request } from './client';
import type { ISODateTime, Sha256, UUID } from './types';

type Opt = { signal?: AbortSignal };
const enc = encodeURIComponent;

export const APPEARANCE_SOURCES = ['manual', 'source', 'rule', 'auto', 'neutral'] as const;
/** Who decided a color, strongest first: an explicit user color beats an imported one, a rule, an inference, neutral. */
export type AppearanceSource = (typeof APPEARANCE_SOURCES)[number];

export const APPEARANCE_SCOPES = ['occurrence-face', 'occurrence-body', 'definition-face', 'definition-body', 'product-default'] as const;
export type AppearanceScope = (typeof APPEARANCE_SCOPES)[number];

export const BINDING_STATES = ['resolved', 'stale', 'ambiguous', 'missing', 'unsupported'] as const;
/** Only `resolved` assignments paint; the others are reported, never re-bound to a neighbour. */
export type BindingState = (typeof BINDING_STATES)[number];

export type MergeMode = 'merge' | 'replace';
export type AppearanceLayer = 'part' | 'assembly';

export interface AppearanceTarget {
  scope: AppearanceScope;
  /** definition-* targets (in a part subject: that part). */
  part_id?: UUID;
  /** occurrence-* targets: instance ids from the assembly root joined with "/" ("I-0001/I-0003"). */
  path?: string;
  /** *-face targets: a face-map region ("op:F-02", "op:F-01.top", "src:3"). */
  region?: string;
}

export interface AppearanceBinding {
  state: BindingState;
  /** Geometry fingerprint the state was computed against. */
  geometry?: string | null;
  detail?: string | null;
}

/** One stored assignment of an appearance revision (contract.Assignment). */
export interface AppearanceAssignment {
  target: AppearanceTarget;
  source: AppearanceSource;
  srgb: string;
  alpha?: number | null;
  role?: string | null;
  confidence?: number | null;
  rule_version?: string | null;
  intent_id: string;
  merge_mode: MergeMode;
  binding: AppearanceBinding;
  /** The user's quoted words, the design definition key, the source file sha. */
  evidence?: string | null;
}

/** The winning color of one body or face set (resolve._color). */
export interface AppearanceColor {
  srgb: string;
  alpha: number | null;
  source: AppearanceSource;
  scope: AppearanceScope;
  role: string | null;
  layer: AppearanceLayer;
  /** Index into `current.assignments` of that layer's appearance. */
  index: number;
}

/** An assignment that does not paint (stale, missing, ambiguous, unsupported). */
export interface AppearanceDiagnostic {
  code: string;
  state?: BindingState;
  target: AppearanceTarget;
  detail: string | null;
  layer?: AppearanceLayer;
  index?: number;
}

/** What one drawn part shows: the body color and the face sets that differ from it (face ids of its mesh_json). */
export interface ResolvedPart {
  body: AppearanceColor | null;
  faces: { face_ids: number[]; color: AppearanceColor }[];
  diagnostics: AppearanceDiagnostic[];
}

/** A face region of the revision's face map, with the mesh_json face ids it covers. */
export interface AppearanceRegion {
  id: string;
  label: string;
  face_ids: number[];
}

export interface AppearanceRevision {
  id: UUID;
  seq: number;
  appearance_sha: string;
  assignments: AppearanceAssignment[];
  intent: Record<string, unknown> | null;
  created_at: ISODateTime;
  /** Null for system-made revisions (automatic colors after a build). */
  created_by: UUID | null;
}

/** A part revision's own appearance as an assembly view shows it (the part layer under the assembly layer). */
export type AppearanceLayerRevision = Pick<AppearanceRevision, 'id' | 'seq' | 'appearance_sha' | 'assignments'>;

export interface AppearanceHistoryRow {
  id: UUID;
  seq: number;
  appearance_sha: string;
  intent: Record<string, unknown> | null;
  created_at: ISODateTime;
  created_by: UUID | null;
  /** Number of assignments. */
  count: number;
}

interface AppearanceViewBase {
  subject: { kind: 'part_revision' | 'assembly_revision'; id: UUID; geometry_fingerprint: string | null };
  /** The latest appearance revision (or the one `?appearance_id=` asked for); null before the first one. */
  current: AppearanceRevision | null;
  /** Newest first. */
  history: AppearanceHistoryRow[];
  profile: { version: string; rule_version: string; map_version: string; neutral: string };
  /** The project setting: null = never set, effective = the profile default (on). */
  settings: { auto_color: boolean | null; auto_color_effective: boolean };
  /** Every assignment of the shown layers that does not paint, once per view (absent from older servers). */
  diagnostics?: AppearanceDiagnostic[];
}

export interface PartAppearanceView extends AppearanceViewBase {
  subject: AppearanceViewBase['subject'] & { kind: 'part_revision' };
  /** Empty for revisions built before the face-region map: only body colors apply. */
  regions: AppearanceRegion[];
  resolved: ResolvedPart;
}

export interface AssemblyAppearanceView extends AppearanceViewBase {
  subject: AppearanceViewBase['subject'] & { kind: 'assembly_revision' };
  /** Keyed by the scene's `part_key`: each definition with both layers resolved. */
  definitions: Record<string, { part_id: UUID; regions: AppearanceRegion[]; resolved: ResolvedPart }>;
  /** Keyed by occurrence path: only occurrences whose result differs from their definition. */
  occurrences: Record<string, ResolvedPart>;
  /** Keyed like `definitions`: each definition's own part-revision appearance (null: it has none). Older servers omit it. */
  part_layers?: Record<string, AppearanceLayerRevision | null>;
}

export type AppearanceView = PartAppearanceView | AssemblyAppearanceView;

export type AppearanceOp = 'assign' | 'auto' | 'clear_auto' | 'restore';

/** `intent.op` of a stored revision: the write ops, plus a copy from the parent geometry and imported source colors. */
export const APPEARANCE_INTENT_OPS = ['assign', 'auto', 'clear_auto', 'restore', 'inherit', 'import'] as const;
export type AppearanceIntentOp = (typeof APPEARANCE_INTENT_OPS)[number];

/** POST body: every write names the seq it was made against (0 before the first revision). */
export interface AppearanceWrite {
  expected_seq: number;
  op: AppearanceOp;
  mode?: MergeMode;
  assignments?: { target: AppearanceTarget; srgb: string; alpha?: number }[];
  restore_id?: UUID;
  note?: string;
}

export const getPartAppearance = (revisionId: UUID, o: Opt & { appearanceId?: UUID } = {}) =>
  request<PartAppearanceView>(`/revisions/${enc(revisionId)}/appearance`, { query: { appearance_id: o.appearanceId }, signal: o.signal });

export const postPartAppearance = (revisionId: UUID, body: AppearanceWrite, o: Opt = {}) =>
  request<PartAppearanceView>(`/revisions/${enc(revisionId)}/appearance`, { method: 'POST', body, signal: o.signal });

export const getAssemblyAppearance = (revisionId: UUID, o: Opt & { appearanceId?: UUID } = {}) =>
  request<AssemblyAppearanceView>(`/assembly-revisions/${enc(revisionId)}/appearance`, { query: { appearance_id: o.appearanceId }, signal: o.signal });

export const postAssemblyAppearance = (revisionId: UUID, body: AppearanceWrite, o: Opt = {}) =>
  request<AssemblyAppearanceView>(`/assembly-revisions/${enc(revisionId)}/appearance`, { method: 'POST', body, signal: o.signal });

// ─── derived exports ─────────────────────────────────────────────────────────

export type StepProtocol = 'AP203' | 'AP214';
export type ColorLossPolicy = 'reject' | 'allow';

export interface PartExportRequest {
  protocol: StepProtocol;
  /** "current", "none" or an appearance revision id. */
  appearance: 'current' | 'none' | UUID;
  on_color_loss: ColorLossPolicy;
}

export interface AssemblyExportRequest extends PartExportRequest {
  kind: 'step' | 'parts_zip';
  /** Only this occurrence sub-tree (instance ids joined with "/"). */
  path?: string;
}

/** Manifest `partroute.export_manifest/1` of a derived file. List entries are server records shown as they are. */
export interface ExportManifest {
  schema?: string;
  kind: string;
  requested_protocol: StepProtocol;
  actual_protocol: string;
  file_schema: string[];
  geometry: { kind: string; id: UUID; fingerprint: string | null };
  appearance: { id: UUID; seq: number; sha: string } | null;
  units: string;
  scope?: { path?: string | null } | null;
  color: { written: unknown[]; losses: unknown[] };
  readback?: { status: string; checked?: number; max_channel_error?: number | null } | null;
  /** Assembly exports: the part-revision appearances whose colors were written. */
  part_appearances?: { revision_id: UUID; id: UUID; seq: number; sha: string }[];
  files: { name: string; sha256: Sha256; protocol: string; file_schema: string[]; colors: number | unknown[] }[];
  [key: string]: unknown;
}

export interface ExportResult {
  export_id: UUID;
  blob_sha: Sha256;
  filename: string;
  manifest: ExportManifest;
  /** The identical request was exported before: its stored file is returned. */
  cached?: boolean;
}

export const createPartExport = (revisionId: UUID, body: PartExportRequest, o: Opt = {}) =>
  request<ExportResult>(`/revisions/${enc(revisionId)}/exports`, { method: 'POST', body, signal: o.signal });

export const createAssemblyExport = (revisionId: UUID, body: AssemblyExportRequest, o: Opt = {}) =>
  request<ExportResult>(`/assembly-revisions/${enc(revisionId)}/exports`, { method: 'POST', body, signal: o.signal });

/** Download a derived export under the server's file name (GET /blobs/{sha}?filename=). */
export const downloadDerivedExport = (r: Pick<ExportResult, 'blob_sha' | 'filename'>, o: Opt = {}) => downloadBlob(r.blob_sha, r.filename, o);
