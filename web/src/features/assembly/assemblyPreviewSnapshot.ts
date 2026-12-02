import type { AssemblyAppearanceView } from '../../api/appearance';
import { getAssemblyRevision, getScene, type Scene, type SceneDefinition } from '../../api/assemblies';
import { isApiError } from '../../api/client';
import { getBlob } from '../../api/endpoints';
import type { ResolvedTheme } from '../../prefs/ThemeProvider';
import type { MeshDoc } from '../../three/viewer';
import { loadMeshDoc } from '../part/model/hooks';
import type { ViewerOccurrence } from './AssemblyViewer';
import { pathKey } from './model';

/** AC39 frozen thresholds: the whole load (records, scene, meshes) of one attempt, and the meshes fetched at once. */
export const PREVIEW_TIMEOUT_MS = 60_000;
export const PREVIEW_MESH_CONCURRENCY = 6;

export type SavedAssemblyTarget = { assemblyId: string; revisionId: string };
/** appearance: drawn in display colors, the saved colors still loading (the picture never waits for them). */
export type PreviewPhase = 'appearance' | 'revision' | 'scene' | 'meshes' | 'render';
export interface PreviewProgress { phase: PreviewPhase; done: number; total: number; elapsed_ms: number; waiting_on?: string }

/** What a retry keeps: the checked scene and each definition's geometry (null: it has none — no mesh, not found, not
 * drawable). A definition whose fetch failed otherwise is not kept, so a retry fetches exactly those. */
export interface PreviewCache { scene?: Scene; docs: Map<string, MeshDoc | null> }

export interface SavedAssemblyGeometry {
  total: number;
  missing: number;
  /** Some definitions failed for a reason a retry may fix (network, server error, timeout of a single fetch). */
  retryable: boolean;
  docs: Map<string, MeshDoc>;
  occurrences: ViewerOccurrence[];
}

/** The saved record is not the requested one (never retried). */
export class PreviewMismatch extends Error {}

/** The server has no such record (404 / 410) or answered with another one: a retry cannot help. */
export function previewGone(e: unknown): boolean {
  return e instanceof PreviewMismatch || (isApiError(e) && (e.status === 404 || e.status === 410));
}

function hasGeometry(doc: MeshDoc): boolean {
  return Array.isArray(doc.faces) && doc.faces.some((f) => f.positions?.length >= 9 && f.indices?.length >= 3)
    && doc.faces.every((f) => Array.isArray(f.positions) && f.positions.length % 3 === 0 && f.positions.every(Number.isFinite)
      && Array.isArray(f.indices) && f.indices.length % 3 === 0
      && f.indices.every((i) => Number.isInteger(i) && i >= 0 && i < f.positions.length / 3));
}

/** A definition's drawable geometry: its mesh_json, else (none, or not readable) its GLB (AC39-P6); null when it has
 * neither. Throws what a retry may fix. */
async function definitionMesh(d: SceneDefinition | undefined, signal: AbortSignal): Promise<MeshDoc | null> {
  let failure: unknown = null;
  if (d?.mesh_sha) {
    try {
      const doc = await loadMeshDoc(d.mesh_sha, signal);
      if (hasGeometry(doc)) return doc;
    } catch (e) {
      signal.throwIfAborted();
      failure = e;
    }
  }
  if (d?.glb_sha) {
    const buffer = await (await getBlob(d.glb_sha, { signal })).arrayBuffer();
    const { glbMeshDoc } = await import('./glbMesh');
    const doc = await glbMeshDoc(buffer);
    return hasGeometry(doc) ? doc : null;
  }
  if (failure !== null && !previewGone(failure)) throw failure;
  return null;
}

/** Run `work` over `items` with at most `limit` at a time. */
async function pool<T>(items: readonly T[], limit: number, work: (item: T) => Promise<void>): Promise<void> {
  let next = 0;
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) await work(items[next++]);
  }));
}

/**
 * Read the saved scene and its part meshes for a preview (AC39): progress per phase with done / total, the time waited
 * and what it waits on; the caller's signal and a total timeout of {@link PREVIEW_TIMEOUT_MS} (a `TimeoutError` abort,
 * which also ends any Retry-After wait) end it; at most {@link PREVIEW_MESH_CONCURRENCY} mesh fetches at once. Only
 * reads: a retry with the same `cache` fetches what is still missing and never rebuilds anything.
 */
export async function loadSavedAssemblyGeometry(target: SavedAssemblyTarget, { signal, cache, onProgress }: {
  signal: AbortSignal; cache: PreviewCache; onProgress?: (progress: PreviewProgress) => void;
}): Promise<SavedAssemblyGeometry> {
  const started = Date.now();
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(new DOMException(`The preview did not load within ${PREVIEW_TIMEOUT_MS / 1000} s`,
    'TimeoutError')), PREVIEW_TIMEOUT_MS);
  const all = AbortSignal.any([signal, timeout.signal]);
  const report = (phase: PreviewPhase, done = 0, total = 0, waiting_on?: string) =>
    onProgress?.({ phase, done, total, elapsed_ms: Date.now() - started, ...(waiting_on ? { waiting_on } : {}) });
  try {
    all.throwIfAborted();
    if (!cache.scene) {
      report('revision');
      const revision = await getAssemblyRevision(target.revisionId, { signal: all });
      all.throwIfAborted();
      if (revision.id !== target.revisionId || revision.assembly_id !== target.assemblyId) throw new PreviewMismatch('Saved assembly identity mismatch');
      report('scene');
      const scene = await getScene(target.revisionId, { signal: all });
      all.throwIfAborted();
      if (scene.revision_id !== target.revisionId) throw new PreviewMismatch('Saved assembly scene mismatch');
      cache.scene = scene;
    }
    const scene = cache.scene;
    const total = scene.occurrences.length;
    const keys = [...new Set(scene.occurrences.map((o) => o.part_key))];
    const name = (key: string) => [scene.definitions[key]?.number, scene.definitions[key]?.name].filter(Boolean).join(' ') || key;
    const inflight = new Set<string>();
    let done = keys.filter((k) => cache.docs.has(k)).length;
    let retryable = false;
    if (total) report('meshes', done, keys.length);
    await pool(keys.filter((k) => !cache.docs.has(k)), PREVIEW_MESH_CONCURRENCY, async (key) => {
      inflight.add(key);
      report('meshes', done, keys.length, name(inflight.values().next().value!));
      try {
        cache.docs.set(key, await definitionMesh(scene.definitions[key], all));
      } catch (e) {
        all.throwIfAborted(); // the timeout or the caller ends the whole load, never one definition as missing
        if (previewGone(e)) cache.docs.set(key, null);
        else retryable = true;
      } finally {
        inflight.delete(key);
        done += 1;
      }
      const waiting = inflight.values().next().value;
      report('meshes', done, keys.length, waiting === undefined ? undefined : name(waiting));
    });
    all.throwIfAborted();
    const docs = new Map([...cache.docs].filter((entry): entry is [string, MeshDoc] => entry[1] !== null && keys.includes(entry[0])));
    const occurrences = scene.occurrences.filter((o) => docs.has(o.part_key))
      .map((o) => ({ key: pathKey(o.path), partKey: o.part_key, world: o.world }));
    return { total, missing: total - occurrences.length, retryable, docs, occurrences };
  } finally {
    clearTimeout(timer);
  }
}

/** The PNG of loaded geometry: the temporary viewer lives only while taking it, painted with the revision's resolved
 * appearance as the workspace shows it (null: display colors). A new appearance redraws it from the same geometry. */
export async function renderSavedAssembly(geometry: SavedAssemblyGeometry, host: HTMLElement, theme: ResolvedTheme,
  appearance: AssemblyAppearanceView | null): Promise<string> {
  const { AssemblyViewer } = await import('./AssemblyViewer');
  const viewer = new AssemblyViewer(host, { theme });
  try {
    viewer.setGridVisible(false);
    viewer.setAppearance(appearance);
    viewer.setOccurrences(geometry.docs, geometry.occurrences, { fit: true });
    return viewer.snapshot();
  } finally {
    viewer.dispose();
  }
}
