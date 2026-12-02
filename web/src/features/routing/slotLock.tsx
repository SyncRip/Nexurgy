// The model slots a routing list sets (`GET /admin/routing/settings` → `slots`) and where routing uses a configuration
// (`routingUses`), as Model management shows them: a locked slot's checkbox is read-only with the routing list that sets
// it, a link to "Lists and order" and, in another configuration's dialog, the model that holds the slot now; the table's
// slot chip names the list; a refused write (409 `slot_set_by_routing`) names the slot and its list. `applied: false`
// means another model holds the slot now, and saving that list again applies its first model.

import { Link } from 'react-router-dom';
import { isApiError } from '../../api/client';
import type { RoutingSlotLock } from '../../api/routing';
import type { ModelPurpose } from '../../api/types';
import { paths } from '../../app/nav';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { Trans } from '../../i18n/Trans';
import { useEvalLabels } from '../evaluation/labels';
import type { RoutingUse } from './model';

/** slot → the list that sets it, or null / absent when the slot stays editable. */
export type SlotLocks = Partial<Record<ModelPurpose, RoutingSlotLock | null>>;

/** What Model management shows of routing while the flag is on (administrators): the name of the Settings tab that holds
 * "Lists and order" (it follows the flags, `TAB_NAMES`), the slots routing lists set and where routing uses each
 * configuration (`routingUses`). `slots` / `uses` are absent or null while unread or failed: nothing is locked or warned. */
export interface ModelsRouting { tab: MessageKey; slots?: SlotLocks; uses?: Record<string, RoutingUse> | null }

/** The "Lists and order" view (the tab's URL stays `section=evaluation` whatever its name). */
export const LISTS_ORDER_URL = `${paths.settings()}?section=evaluation&view=lists-order`;

type Lock = Pick<RoutingSlotLock, 'kind' | 'label' | 'applied'> & { config_id?: string };

/** A lock's message. `viewer` is the configuration whose dialog shows it (null: a new one): when that is not the list's
 * first model, the text names the model that holds the slot now. Without a viewer (a chip's title, a refusal) it does not. */
function useLockMessage() {
  const labels = useEvalLabels();
  return (lock: Lock, viewer?: string | null): { key: MessageKey; vars: { kind: string; label: string } } => ({
    key: !lock.applied ? 'routing.slot.notApplied'
      : viewer !== undefined && viewer !== lock.config_id && lock.label ? 'routing.slot.setByHeld' : 'routing.slot.setBy',
    vars: { kind: labels.taskKind(lock.kind), label: lock.label ?? '' },
  });
}

function usePlace(tab: MessageKey) {
  const { t } = useI18n();
  return t('routing.slot.place', { tab: t(tab), view: t('eval.view.listsOrder') });
}

/** "Set by the routing list of Part model (Evaluation → Lists and order)" as plain text, with the re-apply hint when
 * another model holds the slot. */
export function useSlotLockText(tab: MessageKey) {
  const { t } = useI18n();
  const message = useLockMessage();
  const place = usePlace(tab);
  return (lock: Lock) => {
    const { key, vars } = message(lock);
    return t(key, { ...vars, place });
  };
}

/** "Evaluation → Lists and order" as a link; `onFollow` runs first (the dialog closes, or it would stay over the tab). */
export function ListsOrderLink({ tab, onFollow }: { tab: MessageKey; onFollow?: () => void }) {
  return <Link to={LISTS_ORDER_URL} onClick={onFollow}>{usePlace(tab)}</Link>;
}

/** The lock under a read-only box, its place a link. */
export function SlotLockNote({ lock, viewer, tab, onFollow }: { lock: Lock; viewer: string | null; tab: MessageKey; onFollow?: () => void }) {
  const { key, vars } = useLockMessage()(lock, viewer);
  return <Trans k={key} values={{ ...vars, place: <ListsOrderLink tab={tab} onFollow={onFollow} /> }} />;
}

/** "final fallback; Part model list, position 2". */
export function useRoutingUseText() {
  const { t } = useI18n();
  const labels = useEvalLabels();
  return (use: RoutingUse) => [
    ...(use.fallback ? [t('routing.uses.fallback')] : []),
    ...use.lists.map((l) => t('routing.uses.list', { kind: labels.taskKind(l.kind), position: l.position })),
  ].join(t('routing.uses.sep'));
}

/** The details of a 409 `slot_set_by_routing` (shown under the error notice); nothing for any other error. */
export function SlotLockRefusal({ error, tab }: { error: unknown; tab: MessageKey }) {
  const { t } = useI18n();
  const labels = useEvalLabels();
  const text = useSlotLockText(tab);
  if (!isApiError(error) || error.code !== 'slot_set_by_routing') return null;
  const d = error.details as Partial<RoutingSlotLock> & { slot?: unknown };
  if (typeof d.slot !== 'string' || typeof d.kind !== 'string') return null;
  const lock = { kind: d.kind, label: typeof d.label === 'string' ? d.label : null, applied: d.applied !== false };
  return <p className="small faint" data-slot-refused={d.slot}>{t('routing.slot.refused', { slot: labels.slot(d.slot), text: text(lock) })}</p>;
}
