// Appearance of the shown geometry revision. GET never writes; a successful POST returns the new view, which
// replaces the loaded one (`set`, only while that revision is still the one shown), so the viewers repaint without
// another request. An assistant step that saved an appearance of a revision the view draws (set_appearance, or its
// undo) reloads it, wherever the step ran: the revision itself or, in an assembly, a part revision it draws (its part
// layer). Every view read or written is remembered for list thumbnails (`known.ts`) and such a step drops what was
// remembered. The deployment switch `features.appearance` (`useFeature`) decides whether anything may be written:
// after a rollback the saved colors still show, and editing, colored exports and the project switch are off.

import { useCallback, useEffect, useMemo, useRef } from 'react';
import { getAssemblyAppearance, getPartAppearance, type AppearanceView, type AssemblyAppearanceView, type PartAppearanceView, type PartExportRequest } from '../../api/appearance';
import { orchestratorResult, type AiOperation } from '../../api/assistant';
import { useResource } from '../../hooks/useResource';
import type { ErrorOverrides } from '../../i18n/errors';
import { useAssistant } from '../assistant/AssistantProvider';
import { forgetAppearance, rememberAppearance } from './known';
import { appearanceIdentity, viewPaints } from './paint';

export interface AppearanceResource<V extends AppearanceView> {
  /** The view of exactly the requested revision (never a previous revision's while reloading). */
  view: V | undefined;
  /** What a viewer paints: the view, null when it could not be read (display colors), undefined while it loads. It
   * keeps its object while reloads return the same appearance, so a picture of it is not drawn again. */
  shown: V | null | undefined;
  error: unknown;
  loading: boolean;
  reload: () => void;
  /** Show a POST's answer; ignored when it is for a revision no longer shown. */
  set: (view: V) => void;
}

/** The geometry revisions a view draws: its subject and, in an assembly, each definition's part revision (its key). */
function drawnRevisions(subjectId: string, view: AppearanceView | undefined): Set<string> {
  return new Set([subjectId, ...(view && !('resolved' in view) ? Object.keys(view.definitions) : [])]);
}

/** Steps of an assistant turn that saved an appearance of one of these revisions, as `turn:index:status` (done or
 * undone) with that revision. */
function appearanceSteps(op: AiOperation, revisions: ReadonlySet<string>): { key: string; revisionId: string }[] {
  return (orchestratorResult(op)?.steps ?? []).flatMap((s) => {
    const revisionId = s.refs.appearance_id ? [s.refs.revision_id, s.refs.assembly_revision_id].find((id) => id && revisions.has(id)) : null;
    return revisionId ? [{ key: `${op.id}:${s.index}:${s.status}`, revisionId }] : [];
  });
}

function useAppearance<V extends AppearanceView>(revisionId: string | null, load: (id: string, signal: AbortSignal) => Promise<V>): AppearanceResource<V> {
  const res = useResource((signal) => load(revisionId!, signal).then((v) => {
    rememberAppearance(v);
    return v;
  }), [revisionId], { enabled: !!revisionId });
  const subject = useRef(revisionId);
  subject.current = revisionId;
  const view = revisionId && res.data?.subject.id === revisionId ? res.data : undefined;
  const drawn = useRef(view);
  drawn.current = view;
  const { reload, setData } = res;
  const { onOperationEvent } = useAssistant();
  const seen = useRef(new Set<string>());
  useEffect(() => {
    if (!revisionId) return;
    return onOperationEvent((e) => {
      const fresh = appearanceSteps(e.operation, drawnRevisions(revisionId, drawn.current)).filter((s) => !seen.current.has(s.key));
      fresh.forEach((s) => {
        seen.current.add(s.key);
        forgetAppearance(s.revisionId);
      });
      if (fresh.length) reload();
    });
  }, [onOperationEvent, revisionId, reload]);
  const set = useCallback((next: V) => {
    rememberAppearance(next);
    if (next.subject.id === subject.current) setData(next);
  }, [setData]);
  const error = revisionId ? res.error : null;
  const look = view ?? (error ? null : undefined);
  const identity = look === undefined ? '' : `${look?.subject.id ?? ''}:${appearanceIdentity(look)}`;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- the identity decides what is painted; an equal reload keeps the object
  const shown = useMemo(() => look, [identity]);
  return { view, shown, error, loading: res.loading, reload, set };
}

export const usePartAppearance = (revisionId: string | null): AppearanceResource<PartAppearanceView> =>
  useAppearance(revisionId, (id, signal) => getPartAppearance(id, { signal }));

export const useAssemblyAppearance = (revisionId: string | null): AppearanceResource<AssemblyAppearanceView> =>
  useAppearance(revisionId, (id, signal) => getAssemblyAppearance(id, { signal }));

/** What a derived export of the shown view writes: exactly the shown version; with none, no colors when nothing
 * paints, else the latest (an assembly whose colors all live on its parts). Before the view loads: the latest. */
export function shownAppearance(view: AppearanceView | undefined): PartExportRequest['appearance'] {
  if (!view) return 'current';
  return view.current?.id ?? (viewPaints(view) ? 'current' : 'none');
}

/** How a refused appearance write or colored export is told. */
export const APPEARANCE_ERRORS: ErrorOverrides = { feature_disabled: 'look.off.refused' };
