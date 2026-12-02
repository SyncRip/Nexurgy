// Small status pieces of the drafting workspace. Execution (output), engineering check and scale are separate
// chips; an unknown enum never renders as a success.

import { AlertTriangle, Ban, Bot, CheckCircle2, Clock, FlaskConical, HelpCircle, History, Link2, Loader, MinusCircle, PenLine, Ruler, ScanLine, UserCheck, XCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import type { EntityOrigin, FieldBinding, FieldStatus, LedgerStatus, OutputStatus, ScaleStatus, VersionBrief } from '../../api/drafting';
import type { RecognitionPageStatus, RecognitionRunStatus } from '../../api/recognition';
import { CheckStatusChip, PolicyChip, UnverifiedChip } from '../../components/engineering/EngineeringChips';
import { unverifiedBesideCheck } from '../turbo/model';
import { Chip, type Tone } from '../../components/ui/Badges';
import { hasKey } from '../../i18n/core';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { READER_FAILED } from './recognition';

export function OutputChip({ status, dwg }: { status: OutputStatus | string; dwg?: string | null }) {
  const { t } = useI18n();
  if (status === 'succeeded') return <Chip tone="ok" icon={<CheckCircle2 aria-hidden />}>{t('dr.output.succeeded')}</Chip>;
  return (
    <Chip tone="warn" icon={<AlertTriangle aria-hidden />} title={t('dr.output.partialHint')}>
      {t('dr.output.partial')}
      {dwg ? ` · DWG ${dwg === 'failed' ? t('dr.dwg.failed') : dwg === 'unavailable' ? t('dr.dwg.unavailable') : dwg === 'unverified' ? t('dr.dwg.unverified') : dwg}` : ''}
    </Chip>
  );
}

const SCALE_TONE = { native: 'ok', calibrated: 'ok', assumed: 'warn', unknown: 'err' } as const;

export function ScaleChip({ status }: { status: ScaleStatus | string }) {
  const { t } = useI18n();
  const tone = SCALE_TONE[status as ScaleStatus] ?? 'stale';
  const known = status in SCALE_TONE;
  return (
    <Chip tone={tone} icon={<Ruler aria-hidden />} title={known ? t(`dr.scale.${status as ScaleStatus}.hint`) : undefined}>
      {known ? t(`dr.scale.${status as ScaleStatus}`) : status}
    </Chip>
  );
}

export function SimulatedChip() {
  const { t } = useI18n();
  return (
    <Chip tone="stale" icon={<FlaskConical aria-hidden />} title={t('dr.simulated.hint')}>
      {t('dr.simulated')}
    </Chip>
  );
}

export function OriginTag({ origin, modified }: { origin: EntityOrigin | string; modified?: boolean }) {
  const { t } = useI18n();
  const key = (['source', 'ai', 'person', 'generated'] as const).includes(origin as EntityOrigin) ? origin : 'generated';
  return (
    <span className={`dr-origin dr-origin-${key}`}>
      {origin === 'ai' ? <Bot aria-hidden /> : origin === 'source' ? <ScanLine aria-hidden /> : null}
      {t(`dr.origin.${key as EntityOrigin}`)}
      {modified ? ` · ${t('dr.origin.modified')}` : ''}
    </span>
  );
}

// ─── recognition ───────────────────────────────────────────────────────────

type RunLikeStatus = RecognitionRunStatus | RecognitionPageStatus | LedgerStatus;
const RUN_TONE: Record<RunLikeStatus, Tone> = { queued: 'pending', running: 'accent', partial: 'warn', needs_review: 'warn', failed: 'err', canceled: 'stale', succeeded: 'ok', not_selected: 'pending' };
const RUN_ICON: Record<RunLikeStatus, ReactNode> = {
  queued: <Clock aria-hidden />,
  running: <Loader aria-hidden />,
  partial: <AlertTriangle aria-hidden />,
  needs_review: <AlertTriangle aria-hidden />,
  failed: <XCircle aria-hidden />,
  canceled: <Ban aria-hidden />,
  succeeded: <CheckCircle2 aria-hidden />,
  not_selected: <MinusCircle aria-hidden />,
};

/** Status of a recognition run, run page or ledger page; an unknown value is shown as it is, never as success. */
export function RecognitionStatusChip({ status }: { status: RunLikeStatus | string }) {
  const { t } = useI18n();
  const known = status in RUN_TONE;
  return (
    <Chip tone={known ? RUN_TONE[status as RunLikeStatus] : 'pending'} icon={known ? RUN_ICON[status as RunLikeStatus] : undefined}>
      {known ? t(`dr.rec.status.${status as RunLikeStatus}`) : status}
    </Chip>
  );
}

/** A front-end condition of a page in words (`reader_failed:<reader>` or a profile limit); an unknown code as it is. */
export function conditionText(t: TFunction, code: string): string {
  const named = (key: string, fallback: string) => (hasKey(key) ? t(key) : fallback);
  if (!code.startsWith(READER_FAILED)) return named(`dr.rec.cond.${code}`, code);
  const reader = code.slice(READER_FAILED.length);
  return t('dr.rec.issue.reader_failed', { reader: named(`dr.rec.reader.${reader}`, reader) });
}

/** A page condition: it keeps the page from an exact claim until a person acknowledges it or the page is read again. */
export function ConditionChip({ code }: { code: string }) {
  const { t } = useI18n();
  return (
    <Chip tone="warn" icon={<AlertTriangle aria-hidden />}>
      {conditionText(t, code)}
    </Chip>
  );
}

const FIELD_TONE: Record<FieldStatus, Tone> = { auto_accepted: 'ok', confirmed: 'ok', corrected: 'ok', needs_review: 'warn', stale: 'stale', unsupported: 'warn', rejected: 'pending' };
const FIELD_ICON: Record<FieldStatus, ReactNode> = {
  auto_accepted: <CheckCircle2 aria-hidden />,
  confirmed: <UserCheck aria-hidden />,
  corrected: <PenLine aria-hidden />,
  needs_review: <AlertTriangle aria-hidden />,
  stale: <History aria-hidden />,
  unsupported: <HelpCircle aria-hidden />,
  rejected: <Ban aria-hidden />,
};

export function FieldStatusChip({ status }: { status: FieldStatus | string }) {
  const { t } = useI18n();
  const known = status in FIELD_TONE;
  return (
    <Chip tone={known ? FIELD_TONE[status as FieldStatus] : 'pending'} icon={known ? FIELD_ICON[status as FieldStatus] : undefined}>
      {known ? t(`dr.rec.field.${status as FieldStatus}`) : status}
    </Chip>
  );
}

const BINDING_TONE: Record<FieldBinding, Tone> = { resolved: 'ok', ambiguous: 'warn', unbound: 'err', stale: 'stale', unsupported: 'warn', not_applicable: 'pending' };

export function BindingChip({ binding }: { binding: FieldBinding | string }) {
  const { t } = useI18n();
  const known = binding in BINDING_TONE;
  return (
    <Chip tone={known ? BINDING_TONE[binding as FieldBinding] : 'pending'} icon={<Link2 aria-hidden />}>
      {known ? t(`dr.rec.binding.${binding as FieldBinding}`) : binding}
    </Chip>
  );
}

/** Policy, check, verification and output chips of one version. */
export function VersionChips({ v, compact }: { v: VersionBrief; compact?: boolean }) {
  return (
    <span className="dr-chips">
      <PolicyChip policy={v.execution_policy} />
      <CheckStatusChip status={v.check_status} />
      {unverifiedBesideCheck(v.verification, v.check_status) && v.execution_policy === 'turbo' && <UnverifiedChip />}
      {!compact && <ScaleChip status={v.scale_status} />}
      {v.output_status !== 'succeeded' && <OutputChip status={v.output_status} dwg={v.dwg_status} />}
      {v.simulated && <SimulatedChip />}
    </span>
  );
}
