import type { RunSummary } from '../../api/types';
import { laneOfRun, type Lane } from '../flows/board';

const PRIORITY: Record<Lane, number> = { attention: 0, running: 1, draft: 2, done: 3 };

/** 复用工作流看板的状态含义：待处理和进行中的运行优先，组内保留新近顺序。 */
export function workbenchRuns<T extends Pick<RunSummary, 'id' | 'status' | 'created_at'>>(runs: readonly T[]): T[] {
  return [...runs].sort((a, b) => PRIORITY[laneOfRun(a)] - PRIORITY[laneOfRun(b)] || b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id));
}
