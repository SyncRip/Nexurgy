// The model stage timeline (task 11-05-model-stage-layout, parent design §6): a pure projection of the operation's
// modeling record (or, for an assembly, of its run's saved parts) into ordered events on six lanes. The order is the
// order the loop works in, so replay shows the same events in the same order while live polling only appends:
// per race (each LLM round's first race opens it with its plan event) the members, the diagnosis and H2 of a race no
// member built, the review (eligible, agreement, winner), H1 of the winner; then a modify's operations with their H3
// edits; then the saved outcome. Nothing here writes or reinterprets a status.

import type { AiOperation, AiOperationStatus, CadResult } from '../../../api/assistant';
import { AI_TERMINAL } from '../../../api/assistant';
import type { Finding, HealRecord, ModelingCandidate, ModelingRecord, ModelingStatus } from '../../../api/cadTools';
import { previewShown, type PreviewRef } from '../../../api/modelStage';
import type { ConformScope } from '../../cad/ResultState';
import type { RunProgress } from '../../../api/progress';

export const LANES = ['plan', 'race', 'review', 'heal', 'diagnosis', 'saved'] as const;
export type Lane = (typeof LANES)[number];
export type Tone = 'ok' | 'err' | 'warn' | 'pending';

export type StageEvent = { key: string; lane: Lane; tone: Tone; preview: PreviewRef | null } & (
  | { kind: 'plan'; round: number }
  | { kind: 'operation'; n: number; purpose: string }
  | { kind: 'member'; race: number; tool: string; status: string; category: string | null }
  | { kind: 'review'; race: number; winner: string | null; tool: string | null; groups: number; candidates: number }
  | { kind: 'heal'; step: HealRecord['step']; accepted: boolean; op: string | null }
  | { kind: 'diagnosis'; n: number; findings: Finding[] }
  | { kind: 'saved'; status: ModelingStatus; revision: string | null; scope: ConformScope }
  | { kind: 'part'; partId: string; revisionId: string; title: string; reused: boolean | null }
  | { kind: 'assembly'; assemblyId: string; revisionId: string; label: string });

/** Operation kinds that open the stage: a model, a surface (a model_create on surface ops) or an assembly. */
export const STAGE_KINDS: ReadonlySet<string> = new Set(['model_create', 'model_modify', 'assembly_create']);
const ACTIVE: ReadonlySet<AiOperationStatus> = new Set(['pending', 'running']);

type WithPreview = { preview?: PreviewRef | null };
const ref = (x: object | undefined | null): PreviewRef | null => (x as WithPreview | null | undefined)?.preview ?? null;

/** A stage-worthy operation: an assembly, or a model request that froze a CAD tool policy (it has a record). */
export const stageWorthy = (op: Pick<AiOperation, 'kind' | 'request'>) =>
  STAGE_KINDS.has(op.kind) && (op.kind === 'assembly_create' || !!op.request?.cad_tools);

/** `saved`: the revision the operation saved (its result's cad_result), named on the saved event so the stage shows
 * which revision it belongs to (a later manual revision of the part never changes it); `scope`: its check's scope, which
 * a "meets the generated requirements" carries (RC08-A02: ok only for a full check). */
export function engineEvents(record: ModelingRecord | null, saved?: Pick<CadResult, 'object_type' | 'version_label'> | null,
  scope: ConformScope = 'unknown'): StageEvent[] {
  if (!record) return [];
  const out: StageEvent[] = [];
  const cands = new Map(record.candidates.map((c) => [c.g, c as ModelingCandidate & WithPreview]));
  const heals = record.heals as (HealRecord & WithPreview)[];
  const healPreview = (h: HealRecord & WithPreview) => ref(h) ?? ref(h.candidate ? cands.get(h.candidate) : null);
  const done = new Set<string>();
  const once = (key: string) => !done.has(key) && !!done.add(key);
  const heal = (h: HealRecord & WithPreview) => {
    if (once(`heal:${h.n}`)) out.push({ key: `heal:${h.n}`, lane: 'heal', kind: 'heal', step: h.step, accepted: h.accepted, op: h.op,
      tone: h.accepted ? 'ok' : 'warn', preview: healPreview(h) });
  };
  for (const race of record.races) {
    if (once(`plan:${race.round}`)) out.push({ key: `plan:${race.round}`, lane: 'plan', kind: 'plan', round: race.round, tone: 'pending', preview: null });
    for (const id of race.attempts) {
      const a = record.attempts.find((x) => x.id === id);
      if (!a) continue;
      const c = record.candidates.find((x) => x.attempt === id && x.executor === 'worker');
      out.push({ key: `member:${id}`, lane: 'race', kind: 'member', race: race.n, tool: a.tool, status: a.status,
        category: a.error?.category ?? null, tone: a.status === 'ok' ? 'ok' : 'err', preview: ref(c) });
    }
    for (const d of record.diagnoses) {
      if (d.round === race.round && once(`diagnosis:${d.n}`)) {
        out.push({ key: `diagnosis:${d.n}`, lane: 'diagnosis', kind: 'diagnosis', n: d.n, findings: d.findings,
          tone: d.findings.length ? 'warn' : 'ok', preview: ref(d as WithPreview) });
      }
    }
    heals.filter((h) => h.step === 'H2' && h.round === race.round).forEach(heal);
    const winner = race.winner ? cands.get(race.winner) ?? null : null;
    out.push({ key: `review:${race.n}`, lane: 'review', kind: 'review', race: race.n, winner: race.winner, tool: winner?.tool ?? null,
      groups: race.groups.filter((g) => g.length).length, candidates: race.candidates.length,
      tone: race.winner ? 'ok' : 'err', preview: ref(winner) });
    heals.filter((h) => h.step === 'H1' && h.round === race.round).forEach(heal);
  }
  for (const o of record.operations) {
    out.push({ key: `operation:${o.n}`, lane: 'plan', kind: 'operation', n: o.n, purpose: o.purpose,
      tone: o.status === 'accepted' ? 'ok' : o.status === 'failed' ? 'err' : 'pending', preview: null });
    heals.filter((h) => o.attempts.includes(h.attempt)).forEach(heal);
  }
  heals.forEach(heal);
  record.diagnoses.forEach((d) => {
    if (once(`diagnosis:${d.n}`)) out.push({ key: `diagnosis:${d.n}`, lane: 'diagnosis', kind: 'diagnosis', n: d.n, findings: d.findings,
      tone: d.findings.length ? 'warn' : 'ok', preview: ref(d as WithPreview) });
  });
  if (record.status) {
    const sha = (record as { acceptance?: { final_step_sha256?: string | null } }).acceptance?.final_step_sha256;
    const final = record.candidates.find((c) => record.status === 'fully_conformant' ? c.step_sha256 === sha : c.g === record.best?.g);
    out.push({ key: 'saved', lane: 'saved', kind: 'saved', status: record.status, preview: ref(final),
      revision: saved?.object_type === 'part_model' ? saved.version_label : null, scope,
      tone: record.status === 'fully_conformant' && scope === 'full' ? 'ok' : record.status === 'failed' ? 'err' : record.status === 'cancelled' ? 'pending' : 'warn' });
  }
  return out;
}

/** An assembly run: each part as its revision is saved (`reused`: a revision this run did not model, as progress says;
 * null when an older server does not say), then the assembly once the operation saved it. */
export function assemblyEvents(op: Pick<AiOperation, 'result'>, progress: RunProgress | null): StageEvent[] {
  const out: StageEvent[] = [];
  const seen = new Set<string>();
  for (const stage of progress?.stages ?? []) {
    for (const u of stage.units) {
      if (u.status !== 'built' || !u.revision || seen.has(u.revision.id)) continue;
      seen.add(u.revision.id);
      out.push({ key: `part:${u.revision.id}`, lane: 'saved', kind: 'part', partId: u.revision.part_id, revisionId: u.revision.id,
        title: u.title || u.revision.label, reused: u.reused ?? null, tone: 'ok', preview: null });
    }
  }
  const saved = op.result?.cad_result;
  if (saved?.object_type === 'assembly') {
    out.push({ key: `assembly:${saved.version_id}`, lane: 'saved', kind: 'assembly', assemblyId: saved.object_id,
      revisionId: saved.version_id, label: saved.version_label, tone: 'ok', preview: null });
  }
  return out;
}

/** The newest stage-worthy operation that is active and not yet seen (marking every stage-worthy one seen). */
export function newlyStarted(ops: readonly AiOperation[], seen: Set<string>): AiOperation | null {
  let found: AiOperation | null = null;
  for (const op of ops) {
    if (!stageWorthy(op) || seen.has(op.id)) continue;
    seen.add(op.id);
    if (ACTIVE.has(op.status) && (!found || op.created_at >= found.created_at)) found = op;
  }
  return found;
}

/** The finished stage-worthy operations at first sight: never treated as just started. */
export const finishedStageOps = (ops: readonly AiOperation[]) =>
  new Set(ops.filter((op) => stageWorthy(op) && AI_TERMINAL.has(op.status)).map((op) => op.id));

/** The newest stage-worthy operation (the header button replays it). */
export const latestStageOp = (ops: readonly AiOperation[]): AiOperation | null =>
  ops.filter(stageWorthy).reduce<AiOperation | null>((a, op) => (!a || op.created_at >= a.created_at ? op : a), null);

/** A finding's MapShapes numbers as viewer indices (faces / edges of the diagnosed file's preview). */
export function findingSelection(f: Finding | null): { faces: number[]; edges: number[] } | null {
  if (!f) return null;
  const faces = (f.entities.face ?? []).map((i) => i - 1);
  const edges = (f.entities.edge ?? []).map((i) => i - 1);
  return faces.length || edges.length ? { faces, edges } : null;
}

/** The geometry shown at `index`: its own stored preview, else the nearest earlier one (shown dimmed). */
export function shownPreview(events: readonly StageEvent[], index: number): { ref: PreviewRef; own: boolean } | null {
  for (let i = Math.min(index, events.length - 1); i >= 0; i--) {
    const p = events[i].preview;
    if (previewShown(p)) return { ref: p, own: i === index };
  }
  return null;
}
