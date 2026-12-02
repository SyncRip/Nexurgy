// C09: the readiness of a saved spec value as three separate counts — buildable definitions, definitions blocked by
// questions (the readiness gate; Turbo skips it, so none are blocked there) and unanswered blocking questions.

import type { SpecValue } from '../../api/orchestration';

/** An open question of the spec value; ``blocking`` / ``answer`` are absent on values recorded without them. */
type OpenQuestion = SpecValue['open_questions'][number] & { blocking?: boolean | null; answer?: unknown };

export interface SpecReadinessCounts {
  buildable: number;
  blocked: number;
  /** Open questions that block (the server's ``question_blocks``) and have no answer. */
  unanswered: number;
  /** The definitions those questions affect. */
  affected: string[];
}

export function specReadinessCounts(spec: SpecValue): SpecReadinessCounts | null {
  const r = spec.readiness;
  if (!r) return null;
  // Whether a question blocks is the server's decision; a value recorded without the flag counts its open questions
  // as blocking, so an unanswered question never reads as nothing left to answer.
  const open = (spec.open_questions as OpenQuestion[]).filter((q) => q.blocking !== false && !q.answer);
  return {
    buildable: r.buildable_definitions.length,
    blocked: r.blocked_definitions.length,
    unanswered: open.length,
    affected: [...new Set(open.flatMap((q) => q.affects ?? []))],
  };
}
