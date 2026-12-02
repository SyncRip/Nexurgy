import type { ResolvedPart } from '../../api/appearance';
import { getBlob, getRevision } from '../../api/endpoints';
import { MeshViewer, type MeshDoc } from '../../three/viewer';
import { partAppearance } from '../appearance/known';
import { loadMeshDoc } from '../part/model/hooks';

/** Static PNGs keyed by part, revision and appearance identity: a recolor of the same revision is a new image. */
const previews = new Map<string, Promise<string | null>>();
/** Lookups in flight per part and revision, so concurrent cards share one appearance read. */
const lookups = new Map<string, Promise<string | null>>();
const CACHE_LIMIT = 96;
let renderer: { viewer: MeshViewer; host: HTMLDivElement } | undefined;
let idleTimer: ReturnType<typeof setTimeout> | undefined;
let renderQueue: Promise<unknown> = Promise.resolve();

function releaseRenderer() {
  clearTimeout(idleTimer);
  renderer?.viewer.dispose();
  renderer?.host.remove();
  renderer = undefined;
}

function getViewer(): MeshViewer {
  if (renderer) return renderer.viewer;
  const host = document.createElement('div');
  host.setAttribute('aria-hidden', 'true');
  host.style.cssText = 'position:fixed;left:-10000px;top:0;width:300px;height:164px;pointer-events:none;contain:strict';
  document.body.appendChild(host);
  try {
    const viewer = new MeshViewer(host, { theme: 'light' });
    viewer.setGridVisible(false);
    viewer.setBBoxVisible(false);
    renderer = { viewer, host };
    return viewer;
  } catch (error) {
    host.remove();
    throw error;
  }
}

/** One offscreen viewer serves every card; only its static PNG stays in the list. */
function snapshot(source: { mesh: MeshDoc } | { glb: ArrayBuffer }, paint: ResolvedPart | null): Promise<string> {
  const job = renderQueue.then(async () => {
    clearTimeout(idleTimer);
    const viewer = getViewer();
    try {
      viewer.setAppearance(paint);
      if ('mesh' in source) viewer.setMesh(source.mesh, { fit: true });
      else await viewer.setGlb(source.glb, { fit: true });
      viewer.setView('iso');
      return viewer.snapshot();
    } finally {
      viewer.setMesh(null);
      viewer.setAppearance(null);
      idleTimer = setTimeout(releaseRenderer, 60_000);
    }
  });
  // A failed model must not prevent the next card from rendering.
  renderQueue = job.catch(() => undefined);
  return job;
}

async function render(partId: string, revisionId: string, paint: ResolvedPart | null): Promise<string | null> {
  const revision = await getRevision(revisionId);
  if (revision.id !== revisionId || revision.part_id !== partId || revision.status !== 'ready') return null;
  if (revision.mesh_sha) {
    const mesh = await loadMeshDoc(revision.mesh_sha);
    if (!mesh.faces.some((face) => face.positions.length >= 9 && face.indices.length >= 3)) return null;
    return snapshot({ mesh }, paint);
  }
  if (revision.glb_sha) {
    const blob = await getBlob(revision.glb_sha);
    return snapshot({ glb: await blob.arrayBuffer() }, paint);
  }
  return null;
}

/**
 * Exact-revision previews in the revision's saved colors, fetched with the same authenticated API as the model tab.
 * The geometry is immutable per revision; the colors are the appearance the client last read of it (`known.ts`:
 * replaced by every read or write, dropped by an assistant step, trusted briefly), so a list shown again costs no
 * request and a recolor is a new picture. When the appearance cannot be read the preview shows the display colors.
 */
export function loadModelThumbnail(partId: string, revisionId: string): Promise<string | null> {
  const id = `${partId}:${revisionId}`;
  const busy = lookups.get(id);
  if (busy) return busy;
  const result = (async () => {
    const look = await partAppearance(revisionId);
    const key = `${id}:${look.identity}`;
    const hit = previews.get(key);
    if (hit) return hit;
    const image = render(partId, revisionId, look.resolved);
    previews.set(key, image);
    while (previews.size > CACHE_LIMIT) previews.delete(previews.keys().next().value!);
    void image.catch(() => previews.delete(key));
    return image;
  })();
  lookups.set(id, result);
  const settled = () => lookups.delete(id);
  void result.then(settled, settled);
  return result;
}
