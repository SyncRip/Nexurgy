// Pure helpers of the evaluation tab: the flag, the view list, form drafts and their bounds, price and duration
// formatting, which jobs may be cancelled, the scoreboard's window draft, reasons and interval bars, a benchmark run's
// variant text, and a reviewer test's tokens and lower-bound bar. Rendering lives in the view components.

import type { CapabilityState } from '../../api/capabilities';
import { EVAL_MIN_RESULTS_RANGE, EVAL_REASON_MAX, EVAL_REVIEWER_RULE, EVAL_WINDOW_RANGE, type EvalJob, type EvalKind, type EvalKindWindowIn, type EvalMode, type EvalPrice, type EvalScoreboard, type EvalSettings, type EvalSettingsIn, type EvalTokens, type EvalWorker } from '../../api/evaluation';
import type { MessageKey } from '../../i18n/en';

/** The `evaluation` switch, read from the raw capability map: off unless the server names it on (an older server omits
 * it, and an absent flag must never read as on, so it is not one of `LATER_FEATURE_NAMES`). */
export function evaluationEnabled(state: Pick<CapabilityState, 'status' | 'data'>): boolean {
  const raw = state.data?.features as Partial<Record<string, unknown>> | undefined;
  return state.status === 'ready' && raw?.evaluation === true;
}

/** The tab's views, in order; the first visible one is the default. A later slice appends its view here, names its flag
 * in `VIEW_FLAG` and adds its label and component to the tab's maps. */
export const EVALUATION_VIEWS = ['settings', 'models', 'prices', 'queue', 'scoreboard', 'runs', 'reviewers', 'lists-order', 'takeovers', 'proposals'] as const;
export type EvaluationView = (typeof EVALUATION_VIEWS)[number];

/** The switches a view can depend on; the tab exists for an administrator while either is on. */
export type ViewFlag = 'evaluation' | 'routing';
export type ViewFlags = Record<ViewFlag, boolean>;

/** The switch each view is shown behind. */
export const VIEW_FLAG: Record<EvaluationView, ViewFlag> = {
  settings: 'evaluation',
  models: 'evaluation',
  prices: 'evaluation',
  queue: 'evaluation',
  scoreboard: 'evaluation',
  runs: 'evaluation',
  reviewers: 'evaluation',
  'lists-order': 'routing',
  takeovers: 'routing',
  proposals: 'routing',
};

/** The views whose switch is on, in tab order. */
export function visibleViews(flags: ViewFlags): EvaluationView[] {
  return EVALUATION_VIEWS.filter((view) => flags[VIEW_FLAG[view]]);
}

/** `?view=` of the tab; an unknown, missing or hidden value is the first visible view. */
export function evaluationView(raw: string | null | undefined, visible: readonly EvaluationView[] = EVALUATION_VIEWS): EvaluationView {
  return (visible as readonly string[]).includes(raw ?? '') ? (raw as EvaluationView) : visible[0] ?? EVALUATION_VIEWS[0];
}

/** What the tab is named after: `routing` while every view it shows is a routing view (evaluation off, routing on: it holds
 * only "Lists and order", "Takeovers" and "Proposals"), else `evaluation`. Only the name follows it; the URL stays `?section=evaluation`, so links keep
 * working whichever flags are on. */
export function tabTopic(flags: ViewFlags): ViewFlag {
  const shown = visibleViews(flags);
  return shown.length > 0 && shown.every((view) => VIEW_FLAG[view] === 'routing') ? 'routing' : 'evaluation';
}

/** The tab's name in the Settings tab bar and its view bar's accessible name, by `tabTopic`. */
export const TAB_NAMES: Record<ViewFlag, { tab: MessageKey; views: MessageKey }> = {
  evaluation: { tab: 'eval.tab', views: 'eval.views' },
  routing: { tab: 'routing.tab', views: 'routing.views' },
};

// ─── whole numbers typed into a field ──────────────────────────────────────

/** A whole number in [min, max] typed as plain digits; null for anything else (empty, decimals, signs, out of range). */
export function parseWhole(text: string, min: number, max: number): number | null {
  const s = text.trim();
  if (!/^\d+$/.test(s)) return null;
  const n = Number(s);
  return Number.isSafeInteger(n) && n >= min && n <= max ? n : null;
}

// ─── settings ──────────────────────────────────────────────────────────────

/** The writable numeric settings and their bounds (the server's `SettingsIn`). */
export const SETTINGS_BOUNDS = {
  parallel_limit: [0, 16],
  reviewers_per_result: [0, 3],
  max_wait_redo_s: [300, 604800],
  max_wait_review_s: [300, 604800],
  detail_days: [7, 30],
} as const;
export type SettingsNumberField = keyof typeof SETTINGS_BOUNDS;
export const SETTINGS_NUMBER_FIELDS = Object.keys(SETTINGS_BOUNDS) as SettingsNumberField[];

/** The form as typed: the mode and each number as text, so a half-typed value is never written as a number; the expiry
 * dry run as ticked. */
export type SettingsDraft = { mode: EvalMode; expiry_dry_run: boolean } & Record<SettingsNumberField, string>;

export function settingsDraft(s: EvalSettings): SettingsDraft {
  return {
    mode: s.mode,
    expiry_dry_run: s.expiry_dry_run,
    parallel_limit: String(s.parallel_limit),
    reviewers_per_result: String(s.reviewers_per_result),
    max_wait_redo_s: String(s.max_wait_redo_s),
    max_wait_review_s: String(s.max_wait_review_s),
    detail_days: String(s.detail_days),
  };
}

export function settingsDirty(saved: EvalSettings, draft: SettingsDraft): boolean {
  const base = settingsDraft(saved);
  return draft.mode !== base.mode || draft.expiry_dry_run !== base.expiry_dry_run
    || SETTINGS_NUMBER_FIELDS.some((f) => draft[f].trim() !== base[f]);
}

/** The field's number, or null when its text is not a whole number within its bounds. */
export function settingValue(draft: SettingsDraft, field: SettingsNumberField): number | null {
  const [min, max] = SETTINGS_BOUNDS[field];
  return parseWhole(draft[field], min, max);
}

/** The fields whose text is not a whole number within its bounds. */
export function settingsInvalid(draft: SettingsDraft): SettingsNumberField[] {
  return SETTINGS_NUMBER_FIELDS.filter((f) => settingValue(draft, f) === null);
}

/** The PUT body naming the version the draft was made from (`saved`); null while a field is invalid. `expiry_dry_run`
 * is sent only when the draft changes it (absent, the server copies it); `false` there turns deletion on. */
export function settingsBody(draft: SettingsDraft, saved: Pick<EvalSettings, 'version' | 'expiry_dry_run'>): EvalSettingsIn | null {
  const values: Partial<Record<SettingsNumberField, number>> = {};
  for (const f of SETTINGS_NUMBER_FIELDS) {
    const n = settingValue(draft, f);
    if (n === null) return null;
    values[f] = n;
  }
  const dryRun = draft.expiry_dry_run !== saved.expiry_dry_run ? { expiry_dry_run: draft.expiry_dry_run } : {};
  return { expected_version: saved.version, mode: draft.mode, ...(values as Record<SettingsNumberField, number>), ...dryRun };
}

// ─── durations ─────────────────────────────────────────────────────────────

export type DurationUnit = 'd' | 'h' | 'min' | 's';
const UNITS: [DurationUnit, number][] = [['d', 86400], ['h', 3600], ['min', 60], ['s', 1]];

/** Rounded seconds as the largest unit that fits and the unit after it, zero parts left out ("6 h", "1 min 30 s",
 * "1 d 1 h"); 0 is `0 s`. A negative or unreadable value is null (the caller shows it as unknown). */
export function durationParts(seconds: number | null | undefined): { unit: DurationUnit; n: number }[] | null {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return null;
  let rest = Math.round(seconds);
  const start = UNITS.findIndex(([, size]) => rest >= size);
  if (start < 0) return [{ unit: 's', n: 0 }];
  const parts: { unit: DurationUnit; n: number }[] = [];
  for (const [unit, size] of UNITS.slice(start, start + 2)) {
    const n = Math.floor(rest / size);
    rest -= n * size;
    if (n > 0) parts.push({ unit, n });
  }
  return parts;
}

// ─── prices ────────────────────────────────────────────────────────────────

/** The server's upper bound of a price (an Integer column). */
export const MAX_PRICE = 2_000_000_000;

/** A price field: empty is unknown (null), otherwise a whole number of fen per million tokens; 0 is a real price (free). */
export function parsePrice(text: string): { ok: true; value: number | null } | { ok: false } {
  if (text.trim() === '') return { ok: true, value: null };
  const n = parseWhole(text, 0, MAX_PRICE);
  return n === null ? { ok: false } : { ok: true, value: n };
}

/** The text a price field starts with: empty for unknown, never "0". */
export function priceField(value: number | null): string {
  return value === null ? '' : String(value);
}

/** Whether a stored price is known; unknown is shown as "unknown", never as 0. */
export function priceKnown(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function priceBody(p: Pick<EvalPrice, 'price_id'>, inText: string, outText: string) {
  const a = parsePrice(inText);
  const b = parsePrice(outText);
  if (!a.ok || !b.ok) return null;
  return { expected_price_id: p.price_id, in_fen_per_mtok: a.value, out_fen_per_mtok: b.value };
}

// ─── per-kind model lists ──────────────────────────────────────────────────

/** config id → takes part, as saved. */
export function kindDraft(kind: Pick<EvalKind, 'models'>): Record<string, boolean> {
  return Object.fromEntries(kind.models.map((m) => [m.config_id, m.takes_part]));
}

export function kindDirty(kind: Pick<EvalKind, 'models'>, draft: Record<string, boolean>): boolean {
  return kind.models.some((m) => (draft[m.config_id] ?? m.takes_part) !== m.takes_part);
}

/** The whole desired list of the kind (every configuration named), with the kind's version. */
export function kindBody(kind: Pick<EvalKind, 'models' | 'version'>, draft: Record<string, boolean>) {
  return {
    expected_version: kind.version,
    models: kind.models.map((m) => ({ config_id: m.config_id, takes_part: draft[m.config_id] ?? m.takes_part })),
  };
}

// ─── queue ─────────────────────────────────────────────────────────────────

/** A queued job, or a running one not asked to stop yet. */
export function cancellable(job: Pick<EvalJob, 'status' | 'cancel_requested'>): boolean {
  return job.status === 'queued' || (job.status === 'running' && !job.cancel_requested);
}

/** A running job asked to stop and not ended yet. The server also marks a queued job it cancels, and an ended job keeps
 * the mark: those show their status only, so a stop never reads as still pending. */
export function stopPending(job: Pick<EvalJob, 'status' | 'cancel_requested'>): boolean {
  return job.status === 'running' && job.cancel_requested;
}

/** The presence rows split by the server's freshness window (`worker_fresh_s`, the fallback gate's): seen within it is
 * running, seen earlier has stopped (its row stays until the daily prune). The server's order (most recently seen first)
 * is kept in each part. */
export function splitWorkers<W extends Pick<EvalWorker, 'seen_s'>>(workers: W[], freshS: number): { running: W[]; stopped: W[] } {
  const running = workers.filter((w) => w.seen_s < freshS);
  return { running, stopped: workers.filter((w) => !(w.seen_s < freshS)) };
}

/** The offset to show after the list shrank: the start of the last page when the current one is past the end. */
export function clampOffset(total: number, limit: number, offset: number): number {
  if (total <= 0 || limit <= 0) return 0;
  if (offset < total) return offset;
  return Math.floor((total - 1) / limit) * limit;
}

// ─── scoreboard ────────────────────────────────────────────────────────────

/** The kind's scoreboard window (seconds) and minimum of results, as the server bounds them (`PATCH /kinds/{kind}`). */
export const WINDOW_BOUNDS = { window_s: EVAL_WINDOW_RANGE, min_results: EVAL_MIN_RESULTS_RANGE } as const;
export type WindowField = keyof typeof WINDOW_BOUNDS;
export const WINDOW_FIELDS = Object.keys(WINDOW_BOUNDS) as WindowField[];
/** The window form as typed (text, so a half-typed value is never sent as a number). */
export type WindowDraft = Record<WindowField, string>;

export function windowDraft(board: Pick<EvalScoreboard, WindowField>): WindowDraft {
  return { window_s: String(board.window_s), min_results: String(board.min_results) };
}

export function windowValue(draft: WindowDraft, field: WindowField): number | null {
  const [min, max] = WINDOW_BOUNDS[field];
  return parseWhole(draft[field], min, max);
}

export function windowInvalid(draft: WindowDraft): WindowField[] {
  return WINDOW_FIELDS.filter((f) => windowValue(draft, f) === null);
}

export function windowDirty(saved: Pick<EvalScoreboard, WindowField>, draft: WindowDraft): boolean {
  return WINDOW_FIELDS.some((f) => draft[f].trim() !== String(saved[f]));
}

/** The PATCH body: the changed fields only, with the kind's version the draft was made from; null while a field is
 * invalid or nothing changed. */
export function windowBody(saved: Pick<EvalScoreboard, WindowField>, draft: WindowDraft, expectedVersion: number): EvalKindWindowIn | null {
  const body: EvalKindWindowIn = { expected_version: expectedVersion };
  for (const f of WINDOW_FIELDS) {
    const n = windowValue(draft, f);
    if (n === null) return null;
    if (n !== saved[f]) body[f] = n;
  }
  return body.window_s === undefined && body.min_results === undefined ? null : body;
}

/** A reset's or a reassessment's reason, trimmed; null unless 1-500 characters. */
export function scoreReason(text: string): string | null {
  const s = text.trim();
  return s.length >= 1 && s.length <= EVAL_REASON_MAX ? s : null;
}

/** Where an interval [lo, hi] sits on a bar from `min` to `max`, in percent of the bar (clamped), and where 0 is. */
export function barGeometry(interval: readonly [number, number], min: number, max: number): { left: number; width: number; zero: number | null } {
  const span = max - min;
  const at = (v: number) => Math.min(100, Math.max(0, ((v - min) / span) * 100));
  const [lo, hi] = interval[0] <= interval[1] ? interval : [interval[1], interval[0]];
  const left = at(lo);
  return { left, width: Math.max(0, at(hi) - left), zero: min < 0 && max > 0 ? at(0) : null };
}

// ─── benchmark runs ────────────────────────────────────────────────────────

/** A run's variant as `name: value` entries joined by `, ` (values as JSON), null when empty. The spaces are where the
 * narrow Setup cell may wrap it, so it never breaks one character per line. */
export function variantText(variant: Record<string, unknown>): string | null {
  const entries = Object.entries(variant);
  return entries.length ? entries.map(([name, value]) => `${name}: ${JSON.stringify(value) ?? 'null'}`).join(', ') : null;
}

// ─── reviewers (scoring E5) ────────────────────────────────────────────────

/** A reviewer test's tokens as the shared format reads them: unknown (never 0) when either count is null. */
export function testTokens(test: { tokens_in: number | null; tokens_out: number | null }): EvalTokens {
  const known = test.tokens_in !== null && test.tokens_out !== null;
  return { in: test.tokens_in, out: test.tokens_out, status: known ? 'known' : 'unknown' };
}

/** The lower-bound bar, in percent of a bar from 0 to 1: filled up to the Wilson lower bound, with P17's pass mark; null
 * without a bound (no counted wrong item, or the test still runs). */
export function lowerBoundBar(lowerBound: number | null | undefined, mark: number = EVAL_REVIEWER_RULE.minLowerBound): { width: number; mark: number; passes: boolean } | null {
  if (typeof lowerBound !== 'number' || !Number.isFinite(lowerBound)) return null;
  const { width } = barGeometry([0, lowerBound], 0, 1);
  return { width, mark: barGeometry([0, mark], 0, 1).width, passes: lowerBound >= mark };
}
