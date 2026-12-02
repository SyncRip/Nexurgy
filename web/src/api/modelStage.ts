// Model stage (server app/services/engine_previews.py, task 11-05-model-stage-layout): the preview references a
// modeling record names (candidates[], heals[], diagnoses[] `.preview`) and the preview GLB of one, read with the
// operation's own access. 409 feature_disabled while the server's `model_stage` flag is off. What a preview says about
// its faces (the op each one descends from) is in the GLB (previewGlb.ts), not in the record.

import type { CapabilityState } from './capabilities';
import { request } from './client';
import type { UUID } from './types';

export interface PreviewRef {
  /** The exact file meshed: a candidate's STEP, a diagnosis's input. */
  sha256: string;
  /** pending: queued; coarse: a first coarse level is stored (a finer one replaces it); ready: the final level. */
  status: 'pending' | 'coarse' | 'ready' | 'too_large' | 'failed';
  bytes?: number;
  faces?: number;
  edges?: number;
}

/** A preview with stored geometry (coarse or final). */
export const previewShown = (ref: PreviewRef | null | undefined): ref is PreviewRef =>
  ref?.status === 'coarse' || ref?.status === 'ready';

/** The stored GLB of `ref`; the status is in the URL, so a cached coarse level is not reused for the final one. */
export async function getEnginePreview(opId: UUID, ref: PreviewRef, o: { signal?: AbortSignal } = {}): Promise<ArrayBuffer> {
  const blob = await request<Blob>(`/ai/operations/${encodeURIComponent(opId)}/engine/previews/`
    + `${encodeURIComponent(ref.sha256)}.glb?v=${ref.status}`, { as: 'blob', signal: o.signal });
  return blob.arrayBuffer();
}

/** The flag is off by default: a server that does not name it (older, or a malformed map) means off. */
export function stageEnabled(state: Pick<CapabilityState, 'status' | 'data'>): boolean {
  const raw = state.data?.features as Partial<Record<string, unknown>> | undefined;
  return state.status === 'ready' && raw?.model_stage === true;
}
