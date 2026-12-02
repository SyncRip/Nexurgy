// Drawing recognition runs (server: api/drawing_recognition.py, services/drawing_recognition.py; task 10-29
// design §5). A run reads chosen pages of one PDF / image file version; each page has its own status, retry and
// cache mark. GET endpoints never start work. `apply` turns the run's results into a drawing document version
// against a stated base version (409 when that base is stale). The shapes below are the server's outputs.

import { operationChoices } from './capabilities';
import { request } from './client';
import type { Conflict, DrawingDocument, VersionFull } from './drafting';
import type { ExecutionPolicy } from './engineering';

type UUID = string;
type Opt = { signal?: AbortSignal };
const enc = encodeURIComponent;

export type RecognitionRunStatus = 'queued' | 'running' | 'partial' | 'needs_review' | 'failed' | 'canceled' | 'succeeded';
export type RecognitionPageStatus = 'queued' | 'running' | 'succeeded' | 'needs_review' | 'failed' | 'canceled';
/** How an image source was captured (server: RunIn.capture); a PDF page's own boxes say what it is. */
export type CaptureKind = 'scan' | 'photo';
export const SHEET_SIZES = ['A0', 'A1', 'A2', 'A3', 'A4'] as const;
export type SheetSize = (typeof SHEET_SIZES)[number];

export interface RecognitionError {
  code: string;
  message?: string;
  [k: string]: unknown;
}

/** `GET /capabilities/drawing-recognition`: `profile()` of recognition/profile.py (the single source of these
 * numbers) plus the deployment flag. */
export interface RecognitionProfile {
  version: string;
  enabled: boolean;
  inputs: {
    formats: string[];
    max_source_bytes: number;
    max_pdf_pages: number;
    max_run_pages: number;
    /** Largest page (A0 + 5 %), [width, height] mm. */
    max_page_mm: [number, number];
    max_raster_pixels: number;
    max_page_items: number;
    multi_frame_tiff: 'unsupported';
    encrypted_pdf: 'unsupported';
  };
  rendering: { vector_render_dpi: number; hash_render_dpi: number; raster_region_dpi: number; thumbnail_max_px: number; tile_px: number; tile_overlap_px: number };
  scan: { dpi_range: [number, number]; min_glyph_px: number; max_skew_deg: number };
  photo: { min_glyph_px: number; max_residual_mm: number };
  paper_scale: { default_assumed_dpi: number; paper_size_agree_rel: number };
  geometry: { vector_geom_tol_mm: number; vector_uncertainty_mm: number; raster_uncertainty_px: number; scale_agree_rel: number };
  model: { crops_per_call: number; crop_max_px: number };
  budgets: { page_s: number };
}

/** One catalogued page (pipeline.CatalogPage). `page_id` is a label inside this source version only; a page that
 * cannot be read is `failed` with its error while the other pages stay usable. */
export interface CatalogPage {
  index: number;
  page_id: string;
  width_mm: number | null;
  height_mm: number | null;
  status: 'ok' | 'failed';
  error: { code: string; message: string } | null;
}

/** `GET …/drawing-pages` (services/drawing_recognition.catalog): every page of the source, no side effects. */
export interface PageCatalog {
  file_version_id: UUID;
  name: string;
  sha256: string;
  kind: 'pdf' | 'image';
  /** Decided by the bytes: pdf | png | jpeg | tiff. */
  format: string;
  /** Every page of the source; a run may choose any subset. */
  page_count: number;
  pages: CatalogPage[];
  limits: { max_run_pages: number; max_source_bytes: number };
}

/** Seconds of one page: the total and each pipeline stage (empty until the page has run). */
export interface PageTimings {
  total_s: number;
  stages: Record<string, number>;
}

/** One chosen page of a run (services/drawing_recognition.page_out). */
export interface RecognitionRunPage {
  index: number;
  page_id: string;
  /** Identity of the page content (null until the page has been read). */
  page_hash: string | null;
  status: RecognitionPageStatus;
  attempt: number;
  /** A retry may queue the page again (the server decides): failed, canceled, or finished by a reader that did not read
   * it completely (degraded, contract C5). */
  retryable?: boolean;
  /** The result was reused from an earlier one with the same page content, profile, readers and options. */
  cached: boolean;
  /** The page the cached result came from (null = computed in this run). */
  cache_from: string | null;
  has_result: boolean;
  has_render: boolean;
  summary: Record<string, unknown>;
  error: RecognitionError | null;
  timings: Partial<PageTimings>;
  started_at: string | null;
  finished_at: string | null;
}

export interface RecognitionRunOptions {
  pages: number[];
  readers: { model: boolean };
  source_format?: string;
  capture?: CaptureKind;
  sheet_size?: SheetSize | null;
  [k: string]: unknown;
}

/** A run (services/drawing_recognition.run_out); `pages` and `counts` come with the run detail and every write. */
export interface RecognitionRun {
  id: UUID;
  project_id: UUID;
  file_version_id: UUID;
  source: { sha256: string; kind: 'pdf' | 'image'; name: string };
  status: RecognitionRunStatus;
  execution_policy: ExecutionPolicy;
  options: RecognitionRunOptions;
  profile: string;
  versions: Record<string, string>;
  model_snapshot: Record<string, unknown> | null;
  /** Pages of the source (the run chose `options.pages` of them). */
  page_count: number;
  cancel_requested: boolean;
  /** What was sent to which model (model reader, calls, crops, bytes), as recorded by the server. */
  data_flow: Record<string, unknown> | null;
  document_id: UUID | null;
  applied_version_id: UUID | null;
  error: RecognitionError | null;
  created_by: UUID;
  created_at: string;
  updated_at: string;
  pages?: RecognitionRunPage[];
  counts?: Partial<Record<RecognitionPageStatus, number>>;
}

export interface RecognitionCreate {
  file_version_id: UUID;
  /** Page indexes; absent = every page. */
  pages?: number[];
  readers?: { model: boolean };
  execution_policy?: ExecutionPolicy;
  /** Image sources only (a PDF source answers 422 `options_not_applicable`): scan (the default) or photo. */
  capture?: CaptureKind;
  /** Image sources only: the sheet size the person states (a photo needs one for a trusted paper scale). */
  sheet_size?: SheetSize;
}

export interface RecognitionApply {
  /** Update this document (with its head as base) instead of creating a new one. */
  document_id?: UUID;
  base_version_id?: UUID;
  title?: string;
  number?: string;
}

/** `apply`: the drawing document with its full head version, and the merge conflicts with person-owned entities. */
export type RecognitionApplied = DrawingDocument<VersionFull> & { recognition: { run_id: UUID; conflicts: Conflict[] } };

// ─── endpoints ─────────────────────────────────────────────────────────────

export const getRecognitionProfile = (o: Opt = {}) => request<RecognitionProfile>('/capabilities/drawing-recognition', { signal: o.signal });

export const getPageCatalog = (projectId: UUID, fileVersionId: UUID, o: Opt = {}) =>
  request<PageCatalog>(`/projects/${enc(projectId)}/file-versions/${enc(fileVersionId)}/drawing-pages`, { signal: o.signal });

/** Object URL of a page thumbnail (the caller revokes it). */
export async function pageThumbnailUrl(projectId: UUID, fileVersionId: UUID, index: number, width: number, o: Opt = {}): Promise<string> {
  const blob = await request<Blob>(`/projects/${enc(projectId)}/file-versions/${enc(fileVersionId)}/drawing-pages/${index}.png`, { query: { w: width }, as: 'blob', signal: o.signal });
  return URL.createObjectURL(blob);
}

export const createRecognitionRun = (projectId: UUID, body: RecognitionCreate, o: Opt = {}) =>
  request<RecognitionRun>(`/projects/${enc(projectId)}/drawing-recognitions`, { method: 'POST', body: operationChoices(body), signal: o.signal });

export const listRecognitionRuns = (projectId: UUID, o: Opt = {}) =>
  request<RecognitionRun[]>(`/projects/${enc(projectId)}/drawing-recognitions`, { signal: o.signal });

export const getRecognitionRun = (runId: UUID, o: Opt = {}) => request<RecognitionRun>(`/drawing-recognitions/${enc(runId)}`, { signal: o.signal });

export const cancelRecognitionRun = (runId: UUID, o: Opt = {}) =>
  request<RecognitionRun>(`/drawing-recognitions/${enc(runId)}/cancel`, { method: 'POST', body: {}, signal: o.signal });

/** Retry failed, canceled or degraded pages (a finished page a reader did not read completely, a `reader_failed:*`
 * condition: contract C5); the other pages keep their results. */
export const retryRecognitionPages = (runId: UUID, pages: number[], o: Opt = {}) =>
  request<RecognitionRun>(`/drawing-recognitions/${enc(runId)}/retry`, { method: 'POST', body: { pages }, signal: o.signal });

export const getRecognitionPageResult = (runId: UUID, index: number, o: Opt = {}) =>
  request<Record<string, unknown>>(`/drawing-recognitions/${enc(runId)}/pages/${index}/result`, { signal: o.signal });

/** Object URL of a page render (the caller revokes it). */
export async function recognitionPageRenderUrl(runId: UUID, index: number, o: Opt = {}): Promise<string> {
  const blob = await request<Blob>(`/drawing-recognitions/${enc(runId)}/pages/${index}/render.png`, { as: 'blob', signal: o.signal });
  return URL.createObjectURL(blob);
}

export const applyRecognitionRun = (runId: UUID, body: RecognitionApply, o: Opt = {}) =>
  request<RecognitionApplied>(`/drawing-recognitions/${enc(runId)}/apply`, { method: 'POST', body, signal: o.signal });
