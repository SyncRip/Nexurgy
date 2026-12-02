// One preview of the operation's modeling record, decoded for the viewer; a small in-memory cache keeps replay instant.
// The status is part of the key: once the record says the final level replaced the coarse one it is loaded, while the
// coarse geometry stays on screen.
import { useEffect, useState } from 'react';
import { isAbortError, isApiError } from '../../../api/client';
import { getEnginePreview, type PreviewRef } from '../../../api/modelStage';
import type { MeshDoc } from '../../../three/viewer';
import { decodePreviewGlb } from './previewGlb';

const CACHE_LIMIT = 32;
const cache = new Map<string, MeshDoc>();

export type PreviewState = { doc: MeshDoc | null; loading: boolean; error: 'expired' | 'error' | null };
type Held = PreviewState & { key: string; sha: string | null };

export function useStagePreview(opId: string, ref: PreviewRef | null): PreviewState {
  const sha = ref?.sha256 ?? null;
  const status = ref?.status ?? null;
  const key = sha && status ? `${opId}/${sha}/${status}` : '';
  const [state, setState] = useState<Held>({ key: '', sha: null, doc: null, loading: false, error: null });
  useEffect(() => {
    if (!sha || !status) return;
    const hit = cache.get(key);
    if (hit) {
      setState({ key, sha, doc: hit, loading: false, error: null });
      return;
    }
    const ctrl = new AbortController();
    const same = (s: Held) => (s.sha === sha ? s.doc : null); // the coarse level of this file, until the final one loads
    setState((s) => ({ key, sha, doc: same(s), loading: true, error: null }));
    getEnginePreview(opId, { sha256: sha, status }, { signal: ctrl.signal }).then((buf) => {
      const doc = decodePreviewGlb(buf);
      cache.set(key, doc);
      if (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value!);
      if (!ctrl.signal.aborted) setState({ key, sha, doc, loading: false, error: null });
    }).catch((e: unknown) => {
      if (ctrl.signal.aborted || isAbortError(e)) return;
      setState((s) => ({ key, sha, doc: same(s), loading: false, error: isApiError(e) && e.status === 404 ? 'expired' : 'error' }));
    });
    return () => ctrl.abort();
  }, [opId, sha, status, key]);
  if (!key) return { doc: null, loading: false, error: null };
  if (state.key === key) return state;
  return { doc: cache.get(key) ?? (state.sha === sha ? state.doc : null), loading: !cache.has(key), error: null };
}
