// Pure helpers of the "Lists and order" view: the `routing` flag, a kind's list draft (move, add, remove, dirty, body),
// the final fallback's draft and the proposal switches (routing R4), position roles, where routing uses a configuration
// (Model management) and the short route tag. Rendering
// lives in the view components; whether a model may serve a kind is the server's answer (the view shows it, never
// recomputes it).

import type { CapabilityState } from '../../api/capabilities';
import type { EvalSlot } from '../../api/evaluation';
import {
  ROUTING_MAX_ENTRIES, ROUTING_QUIET_RANGE, ROUTING_REASON_MAX,
  type RoutedKind, type RoutingKindView, type RoutingListIn, type RoutingModel, type RoutingServedRank, type RoutingSettings,
  type RoutingSettingsIn, type RoutingSlotLock,
} from '../../api/routing';
import { parseWhole } from '../evaluation/model';

/** The `routing` switch, read from the raw capability map: off unless the server names it on (an older server omits it,
 * and an absent flag must never read as on, so it is not one of `LATER_FEATURE_NAMES`). */
export function routingEnabled(state: Pick<CapabilityState, 'status' | 'data'>): boolean {
  const raw = state.data?.features as Partial<Record<string, unknown>> | undefined;
  return state.status === 'ready' && raw?.routing === true;
}

// ─── the reason ────────────────────────────────────────────────────────────

/** The reason as sent: stripped, 1-500 characters; null otherwise. */
export function reasonValue(text: string): string | null {
  const s = text.trim();
  return s.length >= 1 && s.length <= ROUTING_REASON_MAX ? s : null;
}

// ─── a kind's list ─────────────────────────────────────────────────────────

/** The draft of a list: configuration ids in order (position = index + 1). */
export type ListDraft = string[];

export function listDraft(view: Pick<RoutingKindView, 'entries'>): ListDraft {
  return view.entries.map((e) => e.config_id);
}

export function listDirty(view: Pick<RoutingKindView, 'entries'>, draft: ListDraft): boolean {
  const saved = listDraft(view);
  return saved.length !== draft.length || saved.some((id, i) => id !== draft[i]);
}

/** The draft with entry `index` moved one place up (`-1`) or down (`+1`); unchanged at either end. */
export function moveEntry(draft: ListDraft, index: number, by: -1 | 1): ListDraft {
  const to = index + by;
  if (index < 0 || index >= draft.length || to < 0 || to >= draft.length) return draft;
  const next = [...draft];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

/** The draft with `configId` added at the end; unchanged when it is already listed or the list is full. */
export function addEntry(draft: ListDraft, configId: string): ListDraft {
  if (!configId || draft.includes(configId) || draft.length >= ROUTING_MAX_ENTRIES) return draft;
  return [...draft, configId];
}

export function removeEntry(draft: ListDraft, index: number): ListDraft {
  return index < 0 || index >= draft.length ? draft : draft.filter((_, i) => i !== index);
}

/** The PUT body naming the version the draft was made from; null while the reason is missing or too long, or the list
 * would hold too many models or one twice. */
export function listBody(draft: ListDraft, expectedVersion: number, reasonText: string): RoutingListIn | null {
  const reason = reasonValue(reasonText);
  if (reason === null || draft.length > ROUTING_MAX_ENTRIES || new Set(draft).size !== draft.length) return null;
  return { expected_version: expectedVersion, config_ids: [...draft], reason };
}

/** What a position means: 1 is the first model, 2 the fallback (chain steps 1 and 2), later ones are allowed but never
 * in a chain. */
export type PositionRole = 'first' | 'fallback' | 'allowed';
export function positionRole(index: number): PositionRole {
  return index === 0 ? 'first' : index === 1 ? 'fallback' : 'allowed';
}

/** The models the add select offers: every configuration not on the draft yet, with whether it may serve the kind and
 * the server's reasons when it may not. */
export function addable(models: RoutingModel[], kind: RoutedKind, draft: ListDraft): { model: RoutingModel; usable: boolean; codes: string[] }[] {
  return models.filter((m) => !draft.includes(m.config_id))
    .map((model) => ({ model, usable: model.usable_for[kind] === true, codes: model.issue_codes_for[kind] ?? [] }));
}

/** slot → the routed kind whose list sets its default (from the kinds the server sent). */
export function slotOwners(kinds: Pick<RoutingKindView, 'kind' | 'owns_slot'>[]): Partial<Record<EvalSlot, RoutedKind>> {
  return Object.fromEntries(kinds.filter((k) => k.owns_slot).map((k) => [k.owns_slot, k.kind]));
}

/** Where routing uses a configuration: as the final fallback, and at a chain position (1 or 2) of each kind's saved list
 * (1-based). */
export interface RoutingUse { fallback: boolean; lists: { kind: RoutedKind; position: number }[] }

/** config id → where routing uses it (a configuration routing does not use has no entry); null until both replies are
 * read, so a failed read never shows a configuration as unused. A list entry counts only in a chain (the server's
 * `in_chain`): positions 3 and later are allowed but no chain holds them, so disabling one skips no step. */
export function routingUses(settings: Pick<RoutingSettings, 'final_fallback'> | null | undefined,
  kinds: { kinds: Pick<RoutingKindView, 'kind' | 'entries'>[] } | null | undefined): Record<string, RoutingUse> | null {
  if (!settings || !kinds) return null;
  const uses: Record<string, RoutingUse> = {};
  const of = (id: string) => (uses[id] ??= { fallback: false, lists: [] });
  if (settings.final_fallback) of(settings.final_fallback.entry.config_id).fallback = true;
  for (const k of kinds.kinds) {
    for (const e of k.entries) if (e.in_chain) of(e.config_id).lists.push({ kind: k.kind, position: e.position });
  }
  return uses;
}

/** The kind's list sets a slot that another model holds now: saving the same list again applies it. */
export function needsReapply(view: Pick<RoutingKindView, 'owns_slot'>, slots: RoutingSettings['slots'] | undefined): RoutingSlotLock | null {
  const lock = view.owns_slot ? slots?.[view.owns_slot] ?? null : null;
  return lock && !lock.applied ? lock : null;
}

// ─── the final fallback ────────────────────────────────────────────────────

/** The selected configuration id, '' for none. */
export function fallbackDraft(settings: Pick<RoutingSettings, 'final_fallback'>): string {
  return settings.final_fallback?.entry.config_id ?? '';
}

/** The proposal switches as a save sends them (routing R4): each only when the draft changes it (absent, the server keeps
 * the stored value); `quiet_period_s: null` sets "the kind's window". */
export interface ProposalSwitches { proposals_enabled?: boolean; quiet_period_s?: number | null }

/** The settings PUT body; `takeover` / `hangCover` (routing R2 part B) and the proposal switches (R4) only when the draft
 * changes that switch (absent, the server keeps the stored value, so a fallback-only save never sends them). */
export function fallbackBody(selected: string, expectedVersion: number, reasonText: string, takeover?: boolean,
  hangCover?: boolean, switches: ProposalSwitches = {}): RoutingSettingsIn | null {
  const reason = reasonValue(reasonText);
  if (reason === null) return null;
  const body: RoutingSettingsIn = { expected_version: expectedVersion, final_fallback_config_id: selected || null, reason };
  if (takeover !== undefined) body.takeover_enabled = takeover;
  if (hangCover !== undefined) body.hang_cover_enabled = hangCover;
  if (switches.proposals_enabled !== undefined) body.proposals_enabled = switches.proposals_enabled;
  if (switches.quiet_period_s !== undefined) body.quiet_period_s = switches.quiet_period_s;
  return body;
}

/** The quiet period's field in whole hours: 1-720 h is the server's 3600-2592000 s. */
export const QUIET_HOURS = { min: ROUTING_QUIET_RANGE.min / 3600, max: ROUTING_QUIET_RANGE.max / 3600 } as const;

/** The stored quiet period as the field shows it: hours, empty for "the kind's window" (null). */
export function quietDraft(seconds: number | null): string {
  return seconds === null ? '' : String(Math.round((seconds / 3600) * 100) / 100);
}

/** The field as sent: null when empty (the kind's window), seconds for whole hours in range, undefined when invalid. */
export function quietValue(text: string): number | null | undefined {
  if (text.trim() === '') return null;
  const hours = parseWhole(text, QUIET_HOURS.min, QUIET_HOURS.max);
  return hours === null ? undefined : hours * 3600;
}

/** The kinds a configuration may serve (it may be the final fallback when there is at least one). */
export function usableKinds(model: Pick<RoutingModel, 'usable_for'>): RoutedKind[] {
  return (Object.entries(model.usable_for) as [RoutedKind, boolean | undefined][]).filter(([, ok]) => ok === true).map(([kind]) => kind);
}

// ─── routes ────────────────────────────────────────────────────────────────

/** A route as shown: the first six characters of its id (the id hashes the provider kind, the host or route class and the
 * key reference; the view never shows any of them). */
export function routeTag(routeId: string | null | undefined): string | null {
  return routeId ? routeId.slice(0, 6) : null;
}

// ─── what served (the Takeovers view) ──────────────────────────────────────

/** `served_rank` → the chain step that served (1 first model, 2 the kind's fallback, 3 the final fallback). */
export const STEP_OF_RANK: Record<RoutingServedRank, 1 | 2 | 3> = { first: 1, fallback: 2, final: 3 };

/** The periods the view offers, in days (the server's default is 7 and its longest 92). */
export const SERVED_PERIODS = [1, 7, 30, 92] as const;
export type ServedPeriod = (typeof SERVED_PERIODS)[number];

/** The start of a period of `days` ending now, as the `from` query value. */
export function periodStart(days: number, now: number = Date.now()): string {
  return new Date(now - days * 86_400_000).toISOString();
}

/** A reason filter as sent: trimmed, 1-40 characters; null (no filter) otherwise. */
export function reasonFilter(text: string): string | null {
  const s = text.trim();
  return s.length >= 1 && s.length <= 40 ? s : null;
}
