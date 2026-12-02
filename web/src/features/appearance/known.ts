// What the client last read of each part revision's appearance (its identity and resolved colors), so a picture of the
// revision, such as a list thumbnail, is reused without asking the server again. Every view the client reads or writes
// replaces the entry (a GET, a POST's answer); an assistant step that saved an appearance of the revision drops it, and
// an assembly view drops the parts whose layer it shows at another version. An entry is trusted for a short time only,
// so a change made elsewhere (another tab or person) shows on the next look after that.

import { getPartAppearance, type AppearanceView, type ResolvedPart } from '../../api/appearance';
import { appearanceIdentity, layerIdentity } from './paint';

export interface KnownAppearance {
  /** appearanceIdentity of the view: `display` when it could not be read. */
  identity: string;
  resolved: ResolvedPart | null;
}

const KNOWN_LIMIT = 256;
const KNOWN_TTL_MS = 30_000;
const known = new Map<string, KnownAppearance & { at: number }>();

export function rememberAppearance(view: AppearanceView): void {
  if ('resolved' in view) {
    known.delete(view.subject.id);
    known.set(view.subject.id, { identity: appearanceIdentity(view), resolved: view.resolved, at: Date.now() });
    while (known.size > KNOWN_LIMIT) known.delete(known.keys().next().value!);
    return;
  }
  // An assembly view shows each drawn part revision's latest layer (keyed by that part revision id).
  for (const [revisionId, layer] of Object.entries(view.part_layers ?? {})) {
    if (known.get(revisionId)?.identity !== layerIdentity(layer)) known.delete(revisionId);
  }
}

export function forgetAppearance(revisionId: string): void {
  known.delete(revisionId);
}

/** The part revision's appearance as last read while it is trusted, else read now. When it cannot be read the picture
 * shows display colors, and nothing is remembered, so the next look asks again. */
export async function partAppearance(revisionId: string): Promise<KnownAppearance> {
  const hit = known.get(revisionId);
  if (hit && Date.now() - hit.at < KNOWN_TTL_MS) return hit;
  const view = await getPartAppearance(revisionId).catch(() => null);
  if (!view) return { identity: appearanceIdentity(null), resolved: null };
  rememberAppearance(view);
  return { identity: appearanceIdentity(view), resolved: view.resolved };
}
