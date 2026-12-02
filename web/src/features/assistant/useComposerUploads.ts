import { useEffect, useRef, useState } from 'react';
import { getAiAttachmentPolicy, type AiAttachmentPolicy } from '../../api/assistant';
import { ApiError } from '../../api/client';
import { uploadFile } from '../../api/endpoints';
import { useResource } from '../../hooks/useResource';
import { refIdentity, type PendingReference } from './pageContext';

type UploadIssue = 'unsupported' | 'empty' | 'too_large' | 'too_many' | 'visual_too_large';
interface Owner { key: string; generation: symbol }
export interface ComposerUpload {
  id: number;
  name: string;
  file: File;
  owner: Owner;
  status: 'uploading' | 'ready' | 'error';
  preview?: string;
  reference?: PendingReference;
  issue?: UploadIssue;
  error?: unknown;
  controller: AbortController;
}

function extension(name: string): string {
  const at = name.lastIndexOf('.');
  return at < 0 ? '' : name.slice(at).toLowerCase();
}
function visual(file: File): boolean { return ['.png', '.jpg', '.jpeg', '.webp'].includes(extension(file.name)); }

/** File payloads only: ordinary clipboard text keeps the browser's paste behavior. */
export function clipboardFiles(data: Pick<DataTransfer, 'files' | 'items'>): File[] {
  const files = Array.from(data.files ?? []);
  return files.length ? files : Array.from(data.items ?? []).flatMap((item) => {
    const file = item.kind === 'file' ? item.getAsFile() : null;
    return file ? [file] : [];
  });
}

/** Binary jobs are transient; only completed, exact file-version references reach drafts. */
export function useComposerUploads({ scopeKey, projectId, pending, enabled, onReady }: {
  scopeKey: string; projectId: string | null; pending: PendingReference[]; enabled: boolean;
  onReady: (reference: PendingReference) => void;
}) {
  const ownerRef = useRef<Owner>({ key: scopeKey, generation: Symbol() });
  if (ownerRef.current.key !== scopeKey) ownerRef.current = { key: scopeKey, generation: Symbol() };
  const owner = ownerRef.current;
  const jobsRef = useRef(new Map<number, ComposerUpload>());
  const nextId = useRef(0);
  const [snapshot, setSnapshot] = useState<ComposerUpload[]>([]);
  const policy = useResource((signal) => getAiAttachmentPolicy({ signal }), [scopeKey], { enabled: !!projectId && enabled });
  const availablePolicy = !policy.loading && !policy.error ? policy.data : undefined;
  const latest = useRef({ pending, enabled, projectId, onReady, policy: availablePolicy });
  latest.current = { pending, enabled, projectId, onReady, policy: availablePolicy };
  const jobs = snapshot.filter((job) => job.owner === owner);
  const publish = () => setSnapshot([...jobsRef.current.values()]);
  const dispose = (job: ComposerUpload) => {
    job.controller.abort();
    if (job.preview) URL.revokeObjectURL(job.preview);
    jobsRef.current.delete(job.id);
  };
  useEffect(() => () => {
    for (const job of jobsRef.current.values()) if (job.owner === owner) dispose(job);
  }, [owner]);

  const live = (job: ComposerUpload) => ownerRef.current === job.owner && !job.controller.signal.aborted && jobsRef.current.get(job.id) === job;
  const active = () => [...jobsRef.current.values()].filter((job) => job.owner === ownerRef.current);
  const validate = (file: File, policy: AiAttachmentPolicy, omit?: number): UploadIssue | undefined => {
    if (!policy.extensions.map((item) => item.toLowerCase().replace(/^([^\.])/, '.$1')).includes(extension(file.name))) return 'unsupported';
    if (!file.size) return 'empty';
    if (file.size > policy.max_upload_bytes) return 'too_large';
    const others = active().filter((job) => job.id !== omit);
    const pendingIds = new Set(latest.current.pending.filter((ref) => ref.input.kind === 'file_version').map((ref) => refIdentity(ref.input)));
    const notReady = others.filter((job) => !job.reference || !pendingIds.has(refIdentity(job.reference.input)));
    if (pendingIds.size + notReady.length >= policy.max_files) return 'too_many';
    const images = others.filter((job) => !job.issue && visual(job.file)).reduce((sum, job) => sum + job.file.size, 0);
    if (visual(file) && images + file.size > policy.max_visual_bytes) return 'visual_too_large';
  };
  const start = (job: ComposerUpload) => {
    const pid = latest.current.projectId;
    if (!pid) return;
    void uploadFile(pid, { file: job.file }, { signal: job.controller.signal }).then((file) => {
      if (!live(job)) return;
      const version = file.versions[0];
      if (file.project_id !== pid || !version?.id || version.file_id !== file.id) throw new ApiError(502, 'bad_response', 'The upload response has no matching file version.');
      const reference: PendingReference = { input: { kind: 'file_version', object_id: version.id, project_id: pid },
        label: `${file.name || version.original_name} · v${version.version}`, origin: 'manual' };
      // Updating the ref before the state snapshot keeps simultaneous completions distinct.
      latest.current.onReady(reference);
      jobsRef.current.set(job.id, { ...job, status: 'ready', reference });
      publish();
    }).catch((error: unknown) => {
      if (!live(job)) return;
      jobsRef.current.set(job.id, { ...job, status: 'error', error });
      publish();
    });
  };
  const add = (files: File[]) => {
    const { policy, enabled, projectId } = latest.current;
    if (!enabled || !projectId || !policy) return;
    for (const original of files) {
      // Browser screenshot payloads may omit a name/extension, unlike selected files.
      const suffix = ({ 'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp' } as Record<string, string>)[original.type];
      const file = !extension(original.name) && suffix ? new File([original], `${original.name || 'image'}${suffix}`, { type: original.type }) : original;
      const issue = validate(file, policy);
      const job: ComposerUpload = { id: ++nextId.current, owner: ownerRef.current, file, name: file.name,
        status: issue ? 'error' : 'uploading', issue, controller: new AbortController(),
        ...(!issue && visual(file) ? { preview: URL.createObjectURL(file) } : {}) };
      jobsRef.current.set(job.id, job);
      if (!issue) start(job);
    }
    publish();
  };
  const retry = (id: number) => {
    const old = jobsRef.current.get(id);
    const policy = latest.current.policy;
    if (!old || old.owner !== ownerRef.current || !latest.current.enabled || !policy || old.status !== 'error') return;
    old.controller.abort();
    const issue = validate(old.file, policy, id);
    const job: ComposerUpload = { ...old, status: issue ? 'error' : 'uploading', issue, error: undefined, controller: new AbortController() };
    jobsRef.current.set(id, job);
    publish();
    if (!issue) start(job);
  };
  const remove = (id: number) => {
    const job = jobsRef.current.get(id);
    if (job) { dispose(job); publish(); }
  };
  const isBlocked = () => active().some((job) => job.status !== 'ready');
  return { jobs, policy, add, retry, remove, isBlocked, blocked: jobs.some((job) => job.status !== 'ready') };
}
