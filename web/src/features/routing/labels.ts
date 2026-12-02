// Translated labels of the routing views: kinds, slots, providers, issue codes, warnings, skips, version sources, the
// hourly check's codes, proposal types and statuses, and route tags. A code the web does not know (a newer server) is
// shown as the raw code rather than hidden.

import { useMemo } from 'react';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from '../evaluation/labels';
import { routeTag } from './model';

export function useRoutingLabels() {
  const { t } = useI18n();
  const evalLabels = useEvalLabels();
  return useMemo(() => {
    const coded = (prefix: string, code: string) => (hasKey(`${prefix}${code}`) ? t(`${prefix}${code}` as MessageKey) : code);
    /** An issue code: routing's own, else the registry's diagnosis text, else the code itself. */
    const code = (c: string) => (hasKey(`routing.code.${c}`) ? t(`routing.code.${c}` as MessageKey) : coded('diag.code.', c));
    return {
      kind: evalLabels.taskKind,
      slot: evalLabels.slot,
      provider: evalLabels.provider,
      code,
      codes: (list: readonly string[]) => list.map(code).join(t('routing.listSep')),
      warning: (w: string) => coded('routing.warning.', w),
      skip: (s: string) => coded('routing.skip.', s),
      stepSource: (s: string) => coded('routing.stepSource.', s),
      source: (s: string) => coded('routing.source.', s),
      /** A code of the hourly check or of a proposal's "now" (routing R4); null: nothing recorded. */
      outcome: (c: string | null) => (c ? coded('routing.outcome.', c) : t('routing.outcome.none')),
      proposalType: (type: string) => coded('routing.prop.type.', type),
      proposalStatus: (status: string) => coded('routing.prop.status.', status),
      /** "route 0123ab", from the route id only. */
      route: (id: string | null | undefined) => {
        const tag = routeTag(id);
        return tag ? t('routing.route', { tag }) : t('routing.route.none');
      },
    };
  }, [t, evalLabels]);
}
