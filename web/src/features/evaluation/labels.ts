// Translated labels of the evaluation views: durations, prices, kinds, statuses and reasons (expiry's too). Unknown codes
// from a newer server are shown as the raw code rather than hidden.

import { useMemo } from 'react';
import type { EvalDetailKind, EvalExpiryReason, EvalJobKind, EvalJobStatus, EvalNotRunReason, EvalTaskKind, EvalWorkerRole } from '../../api/evaluation';
import { PROVIDERS } from '../../api/types';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { durationParts, priceKnown } from './model';

export function useEvalLabels() {
  const { t, fmt } = useI18n();
  return useMemo(() => {
    const coded = (prefix: string, code: string) => (hasKey(`${prefix}${code}`) ? t(`${prefix}${code}` as MessageKey) : code);
    return {
      /** "6 h", "1 min 30 s"; unknown for a missing or negative value. */
      duration: (seconds: number | null | undefined) => {
        const parts = durationParts(seconds);
        return parts ? parts.map((p) => t(`eval.dur.${p.unit}`, { n: fmt.number(p.n) })).join(' ') : t('eval.unknown');
      },
      /** A price in fen per million tokens; null is "unknown", never 0. */
      price: (value: number | null | undefined) => (priceKnown(value) ? t('eval.prices.value', { value: fmt.number(value) }) : t('eval.unknown')),
      taskKind: (kind: EvalTaskKind | string) => coded('eval.kind.', kind),
      jobKind: (kind: EvalJobKind | string) => coded('eval.jobKind.', kind),
      status: (status: EvalJobStatus | string) => coded('eval.status.', status),
      reason: (reason: EvalNotRunReason | string) => coded('eval.reason.', reason),
      role: (role: EvalWorkerRole | string) => coded('eval.role.', role),
      expiryReason: (reason: EvalExpiryReason | string) => coded('eval.expiryReason.', reason),
      detailKind: (kind: EvalDetailKind | string) => coded('eval.detailKind.', kind),
      slot: (slot: string) => coded('core.purpose.', slot),
      provider: (provider: string) => ((PROVIDERS as readonly string[]).includes(provider) ? coded('provider.', provider) : provider),
    };
  }, [t, fmt]);
}
