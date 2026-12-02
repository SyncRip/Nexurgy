// Formatting of the scoreboard and runs views: policies, ranking states, verdicts, rates and intervals, tokens, cost and
// times. Unknown tokens, cost or time read "unknown", never 0; a code a newer server sends is shown raw.

import { useMemo } from 'react';
import type { EvalCost, EvalTokens } from '../../api/evaluation';
import { hasKey } from '../../i18n/core';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';

const DASH = '—';

export function useScoreFormat() {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  return useMemo(() => {
    const coded = (prefix: string, code: string) => (hasKey(`${prefix}${code}`) ? t(`${prefix}${code}` as MessageKey) : code);
    const pct = (v: number | null | undefined) => (typeof v === 'number' && Number.isFinite(v) ? fmt.number(v, { style: 'percent', maximumFractionDigits: 0 }) : DASH);
    const signed = (v: number | null | undefined) => (typeof v === 'number' && Number.isFinite(v) ? fmt.number(v, { maximumFractionDigits: 2, signDisplay: 'exceptZero' }) : DASH);
    return {
      policy: (p: string) => coded('eval.sb.policy.', p),
      state: (s: string) => coded('eval.sb.state.', s),
      apart: (r: string) => coded('eval.sb.apart.', r),
      basis: (b: string) => coded('eval.sb.verdictBasis.', b),
      outcome: (c: string) => coded('eval.sb.class.', c),
      note: (n: string) => coded('eval.sb.note.', n),
      timeBasis: (b: string | undefined) => (b ? coded('eval.sb.timeBasis.', b) : DASH),
      runStatus: (s: string) => coded('eval.runs.status.', s),
      /** A review's verdict (`pass`, `fail`, `unknown`, `invalid`; scoring E5). */
      reviewVerdict: (v: string) => coded('eval.rv.verdict.', v),
      pct,
      signed,
      /** A rate interval as percentages ("27% to 64%"). */
      rateRange: (iv: readonly [number, number] | null | undefined) => (iv ? t('eval.sb.range', { lo: pct(iv[0]), hi: pct(iv[1]) }) : DASH),
      /** The interval of a mean d (-1 to +1). */
      dRange: (iv: readonly [number, number] | null | undefined) => (iv ? t('eval.sb.interval', { lo: signed(iv[0]), hi: signed(iv[1]) }) : DASH),
      /** "in 1,200 · out 300", or "unknown" when any result lacks its tokens. */
      tokens: (tk: EvalTokens | null | undefined) => (tk && tk.status === 'known' && tk.in !== null && tk.out !== null
        ? t('eval.sb.tokens', { in: fmt.number(tk.in), out: fmt.number(tk.out) }) : t('eval.unknown')),
      /** Fen, or "unknown" without a price or with unknown tokens. */
      cost: (c: EvalCost | null | undefined) => (c && c.status === 'known' && c.fen !== null ? t('eval.sb.fen', { value: fmt.number(c.fen) }) : t('eval.unknown')),
      /** A median in milliseconds as a duration; null (too few timed results) is "unknown". */
      ms: (ms: number | null | undefined) => (typeof ms === 'number' && Number.isFinite(ms) ? labels.duration(ms / 1000) : t('eval.unknown')),
      verdict: (v: string | null) => (v === 'PASSED' ? t('eval.sb.passed') : v === 'FAILED' ? t('eval.sb.failed') : t('eval.sb.noVerdict')),
    };
  }, [t, fmt, labels]);
}
