// CAP-08: an assembly revision's check chip — one rule for the page header, the checks tab, history and the list.

import type { RevisionBrief } from '../../api/assemblies';
import { CheckStatusChip } from '../../components/engineering/EngineeringChips';
import { ResultCheckChip } from '../cad/ResultState';
import { safeCheckStatus } from './model';

/** The check with its scope (or the failure headline) from the revision's one result state; its bare check status only
 * from a server without it. */
export function RevisionCheckChip({ rev }: { rev: Pick<RevisionBrief, 'check_status' | 'result_state'> }) {
  return rev.result_state ? <ResultCheckChip state={rev.result_state} /> : <CheckStatusChip status={safeCheckStatus(rev.check_status)} />;
}
