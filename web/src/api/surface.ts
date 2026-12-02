// The surface capability profile (GET /capabilities/surface, server/app/cad/surface_profile.py): which curves, lofts,
// space sweeps and shell options this server accepts, with their limits. The editor reads every limit from it (no
// copied numbers) and offers the surface constructs only while the profile is known and `enabled` (the deployment's
// `surface` switch). Without it, ops that already use them stay shown and editable; the server validates every save.

import { useEffect, useSyncExternalStore } from 'react';
import { onFeatureDisabled, request } from './client';
import type { SpaceFrame, SpaceSegment } from './geometry';

export interface SurfaceProfile {
  version: string;
  enabled: boolean;
  curves: {
    bezier: { degrees: number[] };
    bspline: { degrees: number[]; points: [number, number] };
    rational: boolean;
    periodic: boolean;
    interpolated: boolean;
    /** A loop with a curve must end this close to its start (mm). */
    closure_mm: number;
  };
  loft: { sections: [number, number]; pairing: string[]; guides: boolean; stations: boolean; continuity: string[];
    /** Absent on older servers; an existing mode remains editable. */
    interpolation?: string[] };
  space_sweep: {
    segments: [number, number];
    segment_kinds: SpaceSegment['kind'][];
    frames: SpaceFrame[];
    twist: boolean;
    /** Largest twist either way (degrees). */
    twist_max_deg: number;
    /** Largest corner between consecutive path segments (degrees). */
    tangent_tol_deg: number;
    /** x_dir must stay at least this far from the path tangent (degrees): from the start tangent for the parallel frame,
     * from every tangent for the fixed one. */
    fixed_min_angle_deg: number;
  };
  shell: { face_thickness: boolean };
  checks: Record<string, number>;
  export: { protocols: string[]; exact: boolean };
  s2_patches: boolean;
}

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const isRange = (v: unknown): v is [number, number] => Array.isArray(v) && v.length === 2 && v.every(isNum) && v[0] <= v[1];
const isNums = (v: unknown): v is number[] => Array.isArray(v) && v.every(isNum);
const isStrs = (v: unknown): v is string[] => Array.isArray(v) && v.every((x) => typeof x === 'string');

/** The profile document, or null when it is not one this client understands (then nothing surface-specific is offered). */
export function parseSurfaceProfile(value: unknown): SurfaceProfile | null {
  const p = value as Partial<SurfaceProfile> | null;
  if (!p || typeof p !== 'object' || typeof p.version !== 'string' || typeof p.enabled !== 'boolean') return null;
  const c = p.curves;
  const l = p.loft;
  const s = p.space_sweep;
  const ok = !!c && isNums(c.bezier?.degrees) && isNums(c.bspline?.degrees) && isRange(c.bspline?.points) && isNum(c.closure_mm)
    && !!l && isRange(l.sections) && isStrs(l.pairing) && (l.interpolation === undefined || isStrs(l.interpolation))
    && !!s && isRange(s.segments) && isStrs(s.segment_kinds) && isStrs(s.frames) && isNum(s.twist_max_deg) && isNum(s.tangent_tol_deg) && isNum(s.fixed_min_angle_deg)
    && typeof p.shell?.face_thickness === 'boolean';
  return ok ? (p as SurfaceProfile) : null;
}

export const getSurfaceProfile = (o: { signal?: AbortSignal } = {}) =>
  request<unknown>('/capabilities/surface', { signal: o.signal }).then(parseSurfaceProfile);

/** True when the surface constructs may be created: the profile is known and the server has them switched on. */
export const surfaceEnabled = (p: SurfaceProfile | null | undefined): p is SurfaceProfile => !!p && p.enabled;

export interface SurfaceProfileState {
  /** null while loading, after an error, or from a server without the profile. */
  profile: SurfaceProfile | null;
  status: 'idle' | 'loading' | 'ready' | 'error';
}

const listeners = new Set<() => void>();
let current: SurfaceProfileState = { profile: null, status: 'idle' };
let pending: AbortController | null = null;

function publish(next: SurfaceProfileState) {
  current = next;
  listeners.forEach((fn) => fn());
}

function load() {
  if (pending) return;
  const controller = new AbortController();
  pending = controller;
  publish({ ...current, status: 'loading' });
  getSurfaceProfile({ signal: controller.signal })
    .then((profile) => {
      if (!controller.signal.aborted) publish({ profile, status: profile ? 'ready' : 'error' });
    })
    .catch(() => {
      if (!controller.signal.aborted) publish({ profile: null, status: 'error' });
    })
    .finally(() => {
      if (pending === controller) pending = null;
    });
}

/** Read the profile again (the switch may have been turned off or on since). */
function refreshSurfaceProfile() {
  pending?.abort();
  pending = null;
  load();
}

function onVisible() {
  if (!document.hidden) refreshSurfaceProfile();
}

let stopRefusals: (() => void) | null = null;

function subscribe(fn: () => void): () => void {
  if (listeners.size === 0) {
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisible);
    stopRefusals = onFeatureDisabled(refreshSurfaceProfile);
  }
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
    if (listeners.size > 0) return;
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisible);
    stopRefusals?.();
    stopRefusals = null;
  };
}

const snapshot = () => current;

/** The surface profile, fetched once and shared by every editor form; re-read when the tab returns or a request is
 * refused as `feature_disabled`. */
export function useSurfaceProfile(): SurfaceProfileState {
  const state = useSyncExternalStore(subscribe, snapshot, snapshot);
  useEffect(() => {
    if (state.status === 'idle') load();
  }, [state.status]);
  return state;
}

/** Tests only: set the shared state (null = forget it; the next reader fetches again). */
export function setSurfaceProfileForTest(profile: SurfaceProfile | null) {
  pending?.abort();
  pending = null;
  publish(profile ? { profile, status: 'ready' } : { profile: null, status: 'idle' });
}
