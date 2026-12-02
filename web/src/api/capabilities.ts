import { useEffect, useSyncExternalStore } from 'react';
import { onFeatureDisabled } from './client';
import { getCapabilities } from './endpoints';
import type { Capabilities, FeatureFlags, FeatureName } from './types';

export const FEATURE_NAMES = ['collaboration', 'tasks', 'stages', 'process_modules', 'template_library', 'turbo_choice', 'model_choice'] as const satisfies readonly FeatureName[];
/** Switches added after the feature contract: a server predating one omits it, and what it guards was on there. */
export const LATER_FEATURE_NAMES = ['appearance', 'surface', 'drawing_recognition', 'surface_bodies'] as const satisfies readonly FeatureName[];

export interface CapabilityState {
  data: Capabilities | null;
  features: FeatureFlags | null;
  status: 'idle' | 'loading' | 'ready' | 'error';
  error: unknown;
  loading: boolean;
  checkedAt: Date | null;
  /** A successful response from a server predating feature switches. */
  legacy: boolean;
  /** The last ready state, kept only while a background re-read of it runs (the browser tab came back, or a request was
   * refused `feature_disabled`); null on the first load, after a failure and for a new identity. Read through `gateState`. */
  settled: CapabilityState | null;
  refresh: () => void;
}

/** Missing features is the explicit old-server contract; a partial/malformed map is never treated as enabled (only a
 * later switch may be absent from it). */
export function capabilityFeatures(value: unknown): FeatureFlags {
  const map = value as Partial<Record<FeatureName, unknown>> | undefined;
  if (map !== undefined && (!map || typeof map !== 'object' || FEATURE_NAMES.some((key) => typeof map[key] !== 'boolean')
    || LATER_FEATURE_NAMES.some((key) => map[key] !== undefined && typeof map[key] !== 'boolean'))) {
    throw new Error('Invalid system feature capabilities');
  }
  const result = Object.fromEntries([...FEATURE_NAMES, ...LATER_FEATURE_NAMES].map((key) => [key, map?.[key] ?? true])) as FeatureFlags;
  result.collaboration = result.collaboration && result.tasks;
  return result;
}

const listeners = new Set<() => void>();
let identity: string | null = null;
let generation = 0;
let pending: { controller: AbortController; promise: Promise<Capabilities | null> } | null = null;
const emptyState = (): CapabilityState => ({ data: null, features: null, status: 'idle', loading: true, error: null, checkedAt: null, legacy: false, settled: null, refresh: refreshCapabilities });
let current = emptyState();

function publish(next: CapabilityState): void {
  current = next;
  listeners.forEach((listener) => listener());
}

/** Called synchronously at session transitions, before rendering the next authenticated identity. */
export function setCapabilitiesIdentity(next: string | null): void {
  if (next === identity) return;
  identity = next;
  generation += 1;
  pending?.controller.abort();
  pending = null;
  publish(emptyState());
}

export function capabilitiesSnapshot(): CapabilityState {
  return current;
}

export function featureEnabled(feature: FeatureName, state: CapabilityState = current): boolean {
  return state.status === 'ready' && state.features?.[feature] === true;
}

/** What a gate that mounts a surface (`FeatureGate`, a settings tab, a history-or-editor switch) decides on: the state
 * itself, except while a background re-read of a ready state runs, when it is that ready state. So only the first load is
 * unknown (a skeleton), and a re-read never unmounts the surface and its unsaved drafts; its answer decides (a switch
 * turned off, or a failed read, still hides the surface). Write actions keep `featureEnabled` on the live state, which is
 * off while the re-read runs. */
export function gateState(state: CapabilityState): CapabilityState {
  return state.status !== 'ready' && state.status !== 'error' && state.settled ? state.settled : state;
}

/** Only for a fresh operation's top-level choices. Never use on retries, saved snapshots, or template node policy. */
export function operationChoices(body: object): Record<string, unknown> {
  const result: Record<string, unknown> = { ...body };
  if (!featureEnabled('turbo_choice')) delete result.execution_policy;
  if (!featureEnabled('model_choice')) delete result.model_config_id;
  return result;
}

/** A fresh run may override node parameters; frozen model choices must also be removed at this boundary. */
export function runChoices(body: object): Record<string, unknown> {
  const result = operationChoices(body);
  if (!featureEnabled('model_choice') && result.params && typeof result.params === 'object' && !Array.isArray(result.params)) {
    result.params = Object.fromEntries(Object.entries(result.params).map(([node, value]) => [node,
      value && typeof value === 'object' && !Array.isArray(value)
        ? Object.fromEntries(Object.entries(value).filter(([key]) => key !== 'model_config_id'))
        : value,
    ]));
  }
  return result;
}

/** One response owns service status, limits, and features. Stale identity responses cannot update it. */
export function loadCapabilities(): Promise<Capabilities | null> {
  if (pending) return pending.promise;
  if (current.status === 'ready') return Promise.resolve(current.data);
  if (!identity) return Promise.resolve(null);
  const requestGeneration = generation;
  const controller = new AbortController();
  publish({ ...current, status: 'loading', loading: true, error: null, features: null });
  const promise = getCapabilities({ signal: controller.signal })
    .then((data) => {
      if (controller.signal.aborted || requestGeneration !== generation) return null;
      const features = capabilityFeatures(data.features);
      publish({ data, features, status: 'ready', loading: false, error: null, checkedAt: new Date(), legacy: data.features === undefined, settled: null, refresh: refreshCapabilities });
      return data;
    })
    .catch((error: unknown) => {
      if (!controller.signal.aborted && requestGeneration === generation) publish({ ...emptyState(), status: 'error', loading: false, error, checkedAt: new Date() });
      return null;
    })
    .finally(() => {
      if (requestGeneration === generation) pending = null;
    });
  pending = { controller, promise };
  return promise;
}

export function refreshCapabilities(): void {
  if (pending) return;
  publish({ ...current, status: 'idle', features: null, settled: current.status === 'ready' ? current : current.settled });
  void loadCapabilities();
}

function onVisible(): void {
  if (!document.hidden) refreshCapabilities();
}

let stopRefusals: (() => void) | null = null;

/** While the switches are shown, they are read again when the tab returns and when any request is refused as
 * `feature_disabled` (a rollback after they were read), so the page stops offering what the server turned off. */
function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisible);
    stopRefusals = onFeatureDisabled(refreshCapabilities);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisible);
    stopRefusals?.();
    stopRefusals = null;
  };
}

export function useCapabilities(): CapabilityState {
  const state = useSyncExternalStore(subscribe, capabilitiesSnapshot, capabilitiesSnapshot);
  useEffect(() => {
    if (state.status === 'idle') void loadCapabilities();
  }, [state]);
  return state;
}

/** Unknown, refreshing and failed capabilities all hide feature-specific write actions. */
export function useFeature(feature: FeatureName): boolean {
  return featureEnabled(feature, useCapabilities());
}

/** Whether a gate mounts the feature's surface: as `useFeature`, but a background re-read keeps the last ready answer
 * (`gateState`). Only for choosing which surface to mount, never for a write action. */
export function useFeatureGate(feature: FeatureName): boolean {
  return featureEnabled(feature, gateState(useCapabilities()));
}
