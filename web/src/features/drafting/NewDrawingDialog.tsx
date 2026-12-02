// Manual drawing creation: a blank sheet, faithful DWG / DXF re-drawing, an image underlay, or recognition of a
// PDF / image drawing (a recognition run first; its results become a drawing on the run page).
// Text generation belongs to the assistant. The server freezes the project policy into version 1.

import { FilePlus2,FileText,Image as ImageIcon,ScanSearch,Upload } from 'lucide-react';
import { useMemo,useState,type ReactNode } from 'react';
import { useFeature } from '../../api/capabilities';
import { createDrawingDocument,type CreateMode,type DrawingDocument,type VersionFull } from '../../api/drafting';
import { listFiles,uploadFile } from '../../api/endpoints';
import { createRecognitionRun,type RecognitionRun } from '../../api/recognition';
import type { Project,ProjectFile } from '../../api/types';
import { Dialog } from '../../components/ui/Dialog';
import { ErrorNotice } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { captureOptions, RecognitionSetup, type RecognitionChoice } from './RecognitionSetup';

const IS_CAD = /\.(dxf|dwg)$/i;
const IS_IMAGE = /\.(png|jpe?g|webp|bmp|tiff?|gif)$/i;
/** Recognition inputs (design §0): PDF, PNG, JPEG, TIFF. The server decides by the bytes, never by the name. */
const IS_RECOGNIZABLE = /\.(pdf|png|jpe?g|tiff?)$/i;
type DialogMode = Exclude<CreateMode, 'text'> | 'recognize';

const NO_CHOICE: RecognitionChoice = { catalog: null, pages: [], model: true, maxPages: null, capture: 'scan', sheetSize: null };

export function NewDrawingDialog({ project, onClose, onCreated, onRecognitionStarted }: { project: Project; onClose: () => void; onCreated: (doc: DrawingDocument<VersionFull>) => void; onRecognitionStarted?: (run: RecognitionRun) => void }) {
  const { t } = useI18n();
  const recognitionEnabled = useFeature('drawing_recognition') && !!onRecognitionStarted;
  const [mode, setMode] = useState<DialogMode>('empty');
  const [title, setTitle] = useState('');
  const [number, setNumber] = useState('');
  const [size, setSize] = useState<'A4' | 'A3' | 'A2' | 'A1' | 'A0'>('A3');
  const [fileVersionId, setFileVersionId] = useState('');
  const [upload, setUpload] = useState<File | null>(null);
  const [choice, setChoice] = useState<RecognitionChoice>(NO_CHOICE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const recognize = mode === 'recognize';
  const needsFile = mode !== 'empty';
  const files = useResource((signal) => listFiles(project.id, {}, { signal }), [project.id], { enabled: needsFile });
  const choices = useMemo(() => {
    const re = mode === 'image' ? IS_IMAGE : recognize ? IS_RECOGNIZABLE : IS_CAD;
    return (files.data ?? []).filter((f: ProjectFile) => !f.archived_at && f.versions.length && re.test(f.versions[0].original_name || f.name));
  }, [files.data, mode, recognize]);

  const pickFile = (fv: string) => {
    setFileVersionId(fv);
    setChoice(NO_CHOICE);
  };
  const recognitionReady = !!fileVersionId && !!choice.catalog && choice.pages.length > 0 && (choice.maxPages == null || choice.pages.length <= choice.maxPages);
  const ready = recognize ? recognitionReady : title.trim() && (!needsFile || fileVersionId || upload);

  /** Recognition needs the file version before its pages can be listed: upload first, on an explicit click. */
  const uploadForRecognition = async () => {
    if (!upload || busy) return;
    setBusy(true);
    setError(null);
    try {
      const f = await uploadFile(project.id, { file: upload });
      setUpload(null);
      pickFile(f.versions[0].id);
      files.reload();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const submit = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      if (recognize) {
        const run = await createRecognitionRun(project.id, { file_version_id: fileVersionId, pages: choice.pages, readers: { model: choice.model }, ...captureOptions(choice) });
        onRecognitionStarted!(run);
        return;
      }
      let fv = fileVersionId;
      if (needsFile && upload) {
        const f = await uploadFile(project.id, { file: upload });
        fv = f.versions[0].id;
      }
      const doc = await createDrawingDocument(project.id, {
        title: title.trim(),
        ...(number.trim() ? { number: number.trim() } : {}),
        mode: mode as Exclude<DialogMode, 'recognize'>,
        ...(needsFile ? { file_version_id: fv } : {}),
        ...(mode === 'empty' ? { sheet: { size } } : {}),
      });
      onCreated(doc);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const modes: { id: DialogMode; icon: ReactNode }[] = [
    { id: 'empty', icon: <FilePlus2 /> },
    { id: 'file', icon: <FileText /> },
    { id: 'image', icon: <ImageIcon /> },
    ...(recognitionEnabled ? [{ id: 'recognize' as const, icon: <ScanSearch /> }] : []),
  ];

  return (
    <Dialog
      title={t('dr.new.title')}
      subtitle={t('dr.new.subtitle')}
      size="lg"
      busy={busy}
      onClose={onClose}
      onSubmit={() => void submit()}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="btn primary" disabled={!ready || busy}>
            {busy ? t('common.working') : t(recognize ? 'dr.rec.new.start' : 'dr.new.create')}
          </button>
        </>
      }
    >
      <div className="stack dr-new">
        <div className="seg dr-new-modes" role="group" aria-label={t('dr.new.mode')}>
          {modes.map((m) => (
            <button key={m.id} type="button" className="seg-btn" aria-pressed={mode === m.id} onClick={() => { setMode(m.id); pickFile(''); setUpload(null); }}>
              {m.icon} {t(`dr.new.mode.${m.id}`)}
            </button>
          ))}
        </div>
        <p className="faint small">{t(`dr.new.mode.${mode}.hint`)}</p>
        {!recognize && (
          <div className="form-grid">
            <label className="field">
              <span>{t('dr.new.docTitle')}</span>
              <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} data-autofocus />
            </label>
            <label className="field">
              <span>
                {t('dr.new.number')} <span className="opt">{t('dr.new.optional')}</span>
              </span>
              <input className="input mono" value={number} onChange={(e) => setNumber(e.target.value)} maxLength={80} placeholder="DD-0001" />
            </label>
          </div>
        )}
        {mode === 'empty' && (
          <label className="field">
            <span>{t('dr.sheet.size')}</span>
            <select className="input" value={size} onChange={(e) => setSize(e.target.value as typeof size)}>
              {['A4', 'A3', 'A2', 'A1', 'A0'].map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
        )}
        {needsFile && (
          <div className="stack-sm">
            <label className="field">
              <span>{t(mode === 'image' ? 'dr.new.pickImage' : recognize ? 'dr.rec.new.pick' : 'dr.new.pickCad')}</span>
              <select className="input" value={fileVersionId} onChange={(e) => { pickFile(e.target.value); setUpload(null); }} disabled={files.loading}>
                <option value="">{files.loading ? t('common.working') : choices.length ? t('dr.new.choose') : t('dr.new.noFiles')}</option>
                {choices.map((f) => (
                  <option key={f.id} value={f.versions[0].id}>
                    {f.name} · v{f.versions[0].version}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>
                <Upload aria-hidden /> {t('dr.new.upload')}
              </span>
              <input className="input file" type="file" accept={mode === 'image' ? 'image/*' : recognize ? '.pdf,.png,.jpg,.jpeg,.tif,.tiff' : '.dxf,.dwg'} onChange={(e) => { setUpload(e.target.files?.[0] ?? null); pickFile(''); }} />
            </label>
            {recognize && upload && (
              <button type="button" className="btn sm" disabled={busy} onClick={() => void uploadForRecognition()}>
                <Upload aria-hidden /> {t('dr.rec.new.upload')}
              </button>
            )}
          </div>
        )}
        {recognize && fileVersionId && <RecognitionSetup key={fileVersionId} projectId={project.id} fileVersionId={fileVersionId} value={choice} onChange={setChoice} />}

        {error != null && <ErrorNotice error={error} />}
      </div>
    </Dialog>
  );
}
