import { AlertCircle, Box, CheckCircle2, FileText, Loader2, Paperclip, RotateCcw, Target, X } from 'lucide-react';
import { useRef } from 'react';
import { describeError } from '../../i18n/errors';
import { useI18n } from '../../i18n/I18nProvider';
import { refIdentity, type PendingReference } from './pageContext';
import type { useComposerUploads } from './useComposerUploads';
import './composerAttachments.css';

type Uploads = ReturnType<typeof useComposerUploads>;
function megabytes(bytes: number): string { return Number((bytes / 1024 / 1024).toFixed(1)).toString(); }

export function ComposerAttachmentPicker({ uploads, disabled }: { uploads: Uploads; disabled: boolean }) {
  const { t } = useI18n();
  const input = useRef<HTMLInputElement>(null);
  const { policy } = uploads;
  const unavailable = disabled || policy.loading || !policy.data || !!policy.error;
  return <>
    <input ref={input} className="as-upload-input" type="file" multiple hidden
      aria-label={t('as.upload.choose')} accept={policy.data?.extensions.map((ext) => ext.startsWith('.') ? ext : `.${ext}`).join(',')}
      disabled={unavailable} onChange={(event) => {
        uploads.add(Array.from(event.target.files ?? []));
        event.target.value = '';
      }} />
    <button type="button" className="btn sm ghost as-upload-trigger" aria-label={t('as.upload.add')} disabled={unavailable}
      title={policy.loading ? t('as.upload.policyLoading') : t('as.upload.hint')} onClick={() => input.current?.click()}>
      {policy.loading ? <Loader2 className="spin-icon" aria-hidden /> : <Paperclip aria-hidden />}<span>{t('as.upload.short')}</span>
    </button>
  </>;
}

export function ComposerAttachmentPolicy({ uploads }: { uploads: Uploads }) {
  const { t } = useI18n();
  const { policy } = uploads;
  if (policy.error) return <div className="as-upload-policy is-error" role="alert"><AlertCircle aria-hidden /><span>{t('as.upload.policyError')}</span>
    <button type="button" className="linkish" onClick={policy.reload}>{t('as.upload.policyRetry')}</button></div>;
  if (policy.loading && !policy.data) return <p className="as-upload-policy" role="status">{t('as.upload.policyLoading')}</p>;
  if (!policy.data) return null;
  return <p className="as-upload-policy">{t('as.upload.formats', { max: policy.data.max_files, size: megabytes(policy.data.max_upload_bytes) })}
    <span>{t('as.upload.coverage', { pages: policy.data.pdf_max_pages, size: megabytes(policy.data.max_visual_bytes) })}</span></p>;
}

export function ComposerAttachments({ pending, uploads, disabled, onRemove }: {
  pending: PendingReference[]; uploads: Uploads; disabled: boolean; onRemove: (identity: string) => void;
}) {
  const { t } = useI18n();
  const readyJobs = new Map(uploads.jobs.filter((job) => job.reference).map((job) => [refIdentity(job.reference!.input), job]));
  const entries = [
    ...pending.filter((ref) => ref.input.kind === 'file_version').map((ref) => ({ id: refIdentity(ref.input), ref, job: readyJobs.get(refIdentity(ref.input)) })),
    ...uploads.jobs.filter((job) => !job.reference).map((job) => ({ id: `upload:${job.id}`, ref: undefined, job })),
  ];
  if (!entries.length) return null;
  return <div className="as-uploads" role="list" tabIndex={0} aria-label={t('as.upload.list')}>{entries.map(({ id, ref, job }) => {
    const status = job?.status ?? 'ready';
    const name = job?.name ?? ref!.label;
    const label = ref?.label ?? name;
    const error = job?.issue ? t(`as.upload.issue.${job.issue}`, {
      max: uploads.policy.data?.max_files ?? 0,
      size: megabytes(job.issue === 'visual_too_large' ? uploads.policy.data?.max_visual_bytes ?? 0 : uploads.policy.data?.max_upload_bytes ?? 0),
    }) : job?.error ? t(describeError(job.error).key) : null;
    return <div className={`as-upload-item is-${status}`} role="listitem" key={id}>
      {job?.preview ? <img className="as-upload-preview" src={job.preview} alt={name} />
        : <span className="as-upload-file" aria-hidden>{/\.(step|stp)(?:\s|$)/i.test(name) ? <Box /> : <FileText />}</span>}
      <div className="as-upload-info"><span className="as-upload-name" title={label}>{ref?.target && <Target size={12} aria-label={t('core.context.target')} />}{label}</span>
        <span className="as-upload-state" role="status">{status === 'uploading' ? <Loader2 className="spin-icon" aria-hidden /> : status === 'ready' ? <CheckCircle2 aria-hidden /> : <AlertCircle aria-hidden />}
          {t(`as.upload.${status === 'error' ? 'failed' : status}`)}</span>
        {error && <span className="as-upload-error">{error}</span>}
      </div>
      <div className="as-upload-actions">
        {status === 'error' && !job?.issue && <button type="button" className="as-icon-btn" disabled={disabled} onClick={() => uploads.retry(job!.id)} aria-label={t('as.upload.retry', { name })} title={t('as.upload.retry', { name })}><RotateCcw /></button>}
        <button type="button" className="as-icon-btn" disabled={disabled} aria-label={t('as.upload.remove', { name })} title={t('as.upload.remove', { name })} onClick={() => {
          if (job) uploads.remove(job.id);
          if (ref) onRemove(refIdentity(ref.input));
        }}><X /></button>
      </div>
    </div>;
  })}</div>;
}
