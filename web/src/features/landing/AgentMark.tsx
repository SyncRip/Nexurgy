// Identity mark for an AI employee: the job icon tells what it does, the sparkle badge tells it is AI.
// While the employee is working, a light runs around the mark's outline (static ring without @property support).
import { Sparkles } from 'lucide-react';
import { AgentRoleIcon } from '../agent-team/AgentRole';
import type { FlowRole } from './artifacts';

export function AgentMark({ role, working = false }: { role: FlowRole; working?: boolean }) {
  return (
    <span className="agent-mark" data-working={working || undefined}>
      <AgentRoleIcon role={role} />
      <span className="agent-mark-ai" aria-hidden>
        <Sparkles />
      </span>
    </span>
  );
}
