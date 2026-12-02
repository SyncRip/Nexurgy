import { request } from './client';

/** `evaluation_mark` (scoring E4): a comparison waiting for the requester's mark; sent only while the `evaluation` flag is on.
 * `routing_proposal` (routing R4): an open proposal of a new first model; sent only to administrators, with the flags
 * `routing` and `evaluation` on and no project filter. It belongs to no project and names no model. */
export const TODO_SOURCES = ['engineering_approval', 'agent_confirmation', 'question', 'spec_question', 'turbo_assumption', 'evaluation_mark', 'routing_proposal'] as const;
export type TodoSource = (typeof TODO_SOURCES)[number];
export interface TodoItem {
  key: string;
  source: TodoSource;
  source_id: string;
  /** Null for an item that belongs to no project (`routing_proposal`). */
  project: { id: string; code: string; name: string } | null;
  object: { type: 'part' | 'run' | 'conversation' | 'engineering_spec' | 'assembly' | 'routing_kind'; id: string; label: string };
  version: { type: 'model_revision' | 'drawing' | 'intake' | 'process_plan' | 'quote' | 'engineering_spec_version' | 'assembly_revision' | 'workflow_run' | 'ai_operation' | 'routing_proposal'; id: string; label: string | null } | null;
  title: string;
  reason: { code: string; summary: string; count: number };
  created_at: string;
  updated_at: string;
  target_hash: string | null;
  location: { href: string; request_id?: string; conversation_id?: string; operation_id?: string; step?: number; run_id?: string; node_run_id?: string; node_id?: string; spec_version_id?: string; question_ids?: string[]; assumption_id?: string; proposal_id?: string };
  allowed_actions: ['open'];
}
/** `counts.evaluation_mark` is absent with the `evaluation` flag off, `counts.routing_proposal` whenever the source does
 * not apply to the reader: read them as `counts.<source> ?? 0`. */
export type TodoCounts = Record<Exclude<TodoSource, 'evaluation_mark' | 'routing_proposal'>, number> & { evaluation_mark?: number; routing_proposal?: number };
export interface TodosOut { items: TodoItem[]; total: number; counts: TodoCounts; next_cursor: string | null; as_of: string }
export const listTodos = (query: { project_id?: string; cursor?: string; limit?: number } = {}, o: { signal?: AbortSignal } = {}) =>
  request<TodosOut>('/todos', { query, signal: o.signal });

/** Aggregate links can navigate within the app, never execute or redirect outside it. */
export function todoHref(item: TodoItem): string | null {
  const href = item.location.href;
  if (!href.startsWith('/') || href.startsWith('//') || /[\\\u0000-\u0020]/.test(href)) return null;
  const url = new URL(href, 'https://partroute.invalid');
  if (item.location.question_ids?.length) url.searchParams.set('questions', item.location.question_ids.join(','));
  return `${url.pathname}${url.search}${url.hash}`;
}
