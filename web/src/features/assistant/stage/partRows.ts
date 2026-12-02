// B1 of task 11-27-ux-first-minutes (.trellis/spec/frontend/assistant-first-minutes.md): one projection of an assembly
// request's part definitions into rows (name × count and a state), the phase it is in, n / N done and how long no server
// event changed it. Pure: the stage list, the chat card's header and (later) the request skeleton all read it. A state
// comes only from a server event (a run unit); a planned row says planned. No percentage.

import type { ProgressUnit, RunProgress } from '../../../api/progress';
import { runStep } from '../../progress/requestSkeleton';

/** A part definition of the adopted design, before (or beside) the run: the key the run's unit carries (`D-02` for the
 * unit `definition:D-02`), its name, its kind (`assembly` rows are not parts) and its instance count. */
export interface PlannedPart {
  key: string;
  name: string;
  kind: string;
  count: number;
}

export interface PartError {
  code?: string | null;
  failure_class?: string | null;
  diagnostic_code?: string | null;
  message?: string | null;
  checker_stage?: string | null;
}

export type PartRowState = 'planned' | 'queued' | 'modelling' | 'built' | 'reused' | 'failed' | 'not_started' | 'unknown';
export type PartPhase = 'design' | 'parts' | 'placement' | 'delivery' | 'done';

export interface PartRow {
  /** The definition key (`D-02`). */
  key: string;
  name: string;
  count: number | null;
  state: PartRowState;
  /** The run unit's own status (null for a planned row); a failed row's reason is read from it and `error`. */
  status: string | null;
  /** A failed row's error (the unit's, else its last failed model call's), as `progress/labels.ts` `failureLabel` reads it. */
  error: PartError | null;
  /** While modelling: the open execution's time so far at `now`, in seconds. */
  elapsedS: number | null;
  /** The saved revision of a built / reused row (its stage event is `part:<revisionId>`). */
  revisionId: string | null;
}

export interface PartRowsView {
  rows: PartRow[];
  phase: PartPhase;
  /** Rows built or reused. */
  done: number;
  total: number;
  /** ms since the latest server event known (null: none known). */
  quietFor: number | null;
}

const TERMINAL = new Set(['succeeded', 'failed', 'partial', 'cancelled']);
const FAILED = new Set(['failed', 'blocked', 'needs_clarification']);
const DONE: ReadonlySet<PartRowState> = new Set(['built', 'reused']);
const PREFIX = 'definition:';

const ms = (iso: string | null | undefined): number | null => {
  if (!iso) return null;
  const v = Date.parse(iso);
  return Number.isNaN(v) ? null : v;
};

function unitState(u: ProgressUnit, terminal: boolean): PartRowState {
  switch (u.status) {
    case 'pending': return terminal ? 'unknown' : u.budget?.running_since ? 'modelling' : 'queued';
    case 'built': return u.reused === true ? 'reused' : 'built';
    case 'not_started': return terminal ? 'not_started' : 'unknown';
    default: return FAILED.has(u.status) ? 'failed' : 'unknown';
  }
}

/** The open execution's time at `now`: the server's estimate advanced from its `server_now`, else since it started. */
function elapsedS(u: ProgressUnit, now: number): number | null {
  const b = u.budget;
  if (!b?.running_since) return null;
  const at = ms(b.server_now);
  if (b.elapsed_open_s != null && at != null) return Math.max(0, b.elapsed_open_s + Math.max(0, now - at) / 1000);
  const since = ms(b.running_since);
  return since == null ? null : Math.max(0, (now - since) / 1000);
}

/** The phase: `design` only while there is no run; once a run exists, the request skeleton's own step for that run
 * (`runStep`: build parts → parts, assemble and check → placement, deliver → delivery; parts until a stage started), so
 * the header and the skeleton on the same assembly card never name two phases. */
function phaseOf(progress: RunProgress | null, terminal: boolean): PartPhase {
  if (!progress) return 'design';
  if (terminal) return 'done';
  const step = runStep(progress);
  return step === 'assemble' ? 'placement' : step === 'deliver' ? 'delivery' : 'parts';
}

/** The latest server event time the progress carries (stage and attempt starts / ends, a part's modelling start, its
 * model calls' starts and ends) and the `since` times given (the request activity's, the operation's update). */
function latestEvent(progress: RunProgress | null, since: readonly (string | null | undefined)[]): number | null {
  const times: (number | null)[] = since.map(ms);
  if (progress) {
    times.push(ms(progress.started_at), ms(progress.finished_at));
    for (const s of progress.stages) {
      times.push(ms(s.started_at), ms(s.finished_at));
      for (const a of s.attempts ?? []) times.push(ms(a.started_at), ms(a.finished_at));
      for (const u of s.units) {
        times.push(ms(u.budget?.running_since));
        for (const c of u.calls?.details ?? []) {
          const start = ms(c.started_at);
          times.push(start, start != null && c.latency_ms != null ? start + c.latency_ms : null);
        }
      }
    }
  }
  const known = times.filter((v): v is number => v != null);
  return known.length ? Math.max(...known) : null;
}

/**
 * Rows from the run's part-definition units (`unit.kind === 'definition'`), in the run's order, then the planned parts
 * (`kind !== 'assembly'`) no unit carries, in plan order, reading `planned`. A unit and a planned part match by key
 * (`definition:D-02` ↔ `D-02`); the unit wins, the plan only fills a missing name or count. `since`: other server event
 * times (the request activity's `since`, the operation's `updated_at`) for `quietFor`.
 */
export function partRows(planned: readonly PlannedPart[] | null, progress: RunProgress | null, now: number,
  since: readonly (string | null | undefined)[] = []): PartRowsView {
  const terminal = !!progress && TERMINAL.has(progress.status);
  const plan = new Map((planned ?? []).filter((p) => p.kind !== 'assembly').map((p) => [p.key, p]));
  const rows: PartRow[] = [];
  const seen = new Set<string>();
  for (const s of progress?.stages ?? []) {
    for (const u of s.units) {
      if (u.kind !== 'definition' || !u.key.startsWith(PREFIX)) continue;
      const key = u.key.slice(PREFIX.length);
      if (seen.has(key)) continue;
      seen.add(key);
      const p = plan.get(key);
      const state = unitState(u, terminal);
      rows.push({
        key,
        name: (u.title && u.title !== key ? u.title : p?.name) || u.title || key,
        count: u.quantity ?? p?.count ?? null,
        state,
        status: u.status,
        error: state === 'failed' ? u.error ?? u.calls?.last_error ?? null : null,
        elapsedS: state === 'modelling' ? elapsedS(u, now) : null,
        revisionId: state === 'built' || state === 'reused' ? u.revision?.id ?? null : null,
      });
    }
  }
  for (const p of plan.values()) {
    if (seen.has(p.key)) continue;
    seen.add(p.key);
    rows.push({ key: p.key, name: p.name || p.key, count: p.count, state: 'planned', status: null, error: null, elapsedS: null, revisionId: null });
  }
  const last = latestEvent(progress, since);
  return {
    rows,
    phase: phaseOf(progress, terminal),
    done: rows.filter((r) => DONE.has(r.state)).length,
    total: rows.length,
    quietFor: last == null ? null : Math.max(0, now - last),
  };
}
