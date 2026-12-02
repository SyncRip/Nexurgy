// Revision strip: R1, R2 … with source / simulated / mesh-only / surface badges, plus
// downloads of the selected revision (the canonical original STEP, the exact BREP, the GLB
// and a derived STEP export with the chosen protocol and appearance), the import entry
// point and "Add to AI" (the selected saved revision, or the part while there is none).

import { Download,FileDown,FileInput,FileWarning,Layers,Plus } from 'lucide-react';
import { useState } from 'react';
import { createPartExport, type PartExportRequest } from '../../../api/appearance';
import { downloadBlob,saveBlob } from '../../../api/blobs';
import { getRevisionBrep } from '../../../api/endpoints';
import { useFeature } from '../../../api/capabilities';
import type { ModelRevision } from '../../../api/types';
import { ErrorText } from '../../../components/ui/States';
import { useToast } from '../../../components/ui/Toast';
import { useI18n } from '../../../i18n/I18nProvider';

import { StepExportDialog } from '../../appearance/ExportDialog';
import { ResultCheckChip } from '../../cad/ResultState';
import { GeomCheckChip } from '../../cad/Verdicts';
import { RevSourceChip,SimulatedBadge } from '../common';

export function isSimulated(rev: ModelRevision | null | undefined): boolean {
  return !!rev?.ai_summary && (rev.ai_summary as { simulated?: unknown }).simulated === true;
}

export function RevisionBar({
  revisions,
  selectedId,
  blank,
  partNumber,
  onSelect,
  onBlank,
  onImport,
  canDesign,
  ai,
  exportAppearance,
}: {
  revisions: ModelRevision[];
  selectedId: string | null;
  /** Editing a blank design (no base revision). */
  blank: boolean;
  partNumber: string;
  onSelect: (rev: ModelRevision) => void;
  onBlank: () => void;
  onImport: () => void;
  canDesign: boolean;
  /** Assistant entry: the project, the part, and whether the editor has unsaved edits. */
  ai?: { projectId: string; partId: string; dirty: boolean };
  /** The appearance a derived export writes: the one shown for the selected revision. */
  exportAppearance: PartExportRequest['appearance'];
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  // Derived (colored or explicitly-protocol) exports are appearance writes; the original download is not.
  const colorExports = useFeature('appearance');
  const sel = blank ? null : (revisions.find((r) => r.id === selectedId) ?? null);
  const latestId = revisions[0]?.id;

  const download = async (ext: string, save: (filename: string) => Promise<void>) => {
    if (!sel) return;
    setBusy(ext);
    try {
      await save(`${partNumber}_R${sel.rev_no}.${ext}`);
    } catch (e) {
      toast(
        <span>
          {t('error.downloadFailed')} <ErrorText error={e} />
        </span>,
        { tone: 'err' },
      );
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="ws-revbar">
      <div className="ws-revs" role="listbox" aria-label={t('ws.rev.list')} aria-orientation="horizontal">
        {revisions.map((r) => {
          const active = !blank && r.id === selectedId;
          return (
            <button
              key={r.id}
              type="button"
              role="option"
              aria-selected={active}
              className={`ws-rev ${active ? 'active' : ''}`}
              onClick={() => onSelect(r)}
              title={`${r.label} · ${fmt.dateTime(r.created_at)}${r.note ? ` — ${r.note}` : ''}${r.request_text ? ` — “${r.request_text}”` : ''}`}
            >
              <span className="ws-rev-top">
                <span className="mono strong">{r.label}</span>
                <RevSourceChip source={r.source} />
                {isSimulated(r) && <SimulatedBadge />}
                {r.mesh_only && (
                  <span className="chip pending sm" title={t('ws.rev.meshOnlyHint')}>
                    <FileWarning aria-hidden /> {t('rev.meshOnly')}
                  </span>
                )}
                {r.body_kind === 'surface' && (
                  <span className="chip measure sm" title={t('ws.rev.surfaceHint')}>
                    <Layers aria-hidden /> {t('ws.rev.surface')}
                  </span>
                )}
                {r.id === latestId && <span className="ws-rev-latest">{t('ws.rev.latest')}</span>}
              </span>
              <span className="ws-rev-meta faint">{fmt.relative(r.created_at)}</span>
              {/* RD-S09: the revision's checked stage with its scope (whole ordered state on hover); separate from acceptance. */}
              {r.result_state && (r.check_status || r.result_state.status === 'generated_with_failures') ? (
                <span className="ws-rev-check">
                  <ResultCheckChip state={r.result_state} />
                </span>
              ) : r.check_status ? (
                <span className="ws-rev-check">
                  <GeomCheckChip status={r.check_status} short scope={r.check_scope} />
                </span>
              ) : null}
            </button>
          );
        })}
        {canDesign && (
          <button type="button" className={`ws-rev ws-rev-new ${blank ? 'active' : ''}`} onClick={onBlank} title={t('ws.rev.blankHint')} aria-selected={blank} role="option">
            <span className="ws-rev-top">
              <Plus aria-hidden /> <span>{t('ws.rev.blank')}</span>
            </span>
            <span className="ws-rev-meta faint">{t('ws.rev.blankSub')}</span>
          </button>
        )}
      </div>
      <div className="ws-revbar-act">
        {ai &&
          (sel ? (
            <></>
          ) : (
            <></>
          ))}
        {sel && (
          <>
            <button type="button" className="btn sm" disabled={!sel.step_sha || busy === 'step'} onClick={() => sel.step_sha && void download('step', (f) => downloadBlob(sel.step_sha!, f))} title={sel.step_sha ? t('ws.rev.dlStep') : t('ws.rev.noStep')}>
              <Download /> {t('look.rev.original')}
            </button>
            {canDesign && colorExports && (
              <button type="button" className="btn sm" disabled={!sel.step_sha} onClick={() => setExporting(true)} title={sel.step_sha ? undefined : t('ws.rev.noStep')}>
                <FileDown /> {t('look.export.open')}
              </button>
            )}
            <button type="button" className="btn sm" disabled={!sel.step_sha || busy === 'brep'} onClick={() => void download('brep', async (f) => saveBlob(await getRevisionBrep(sel.id), f))} title={sel.step_sha ? t('ws.rev.dlBrep') : t('ws.rev.noStep')}>
              <Download /> BREP
            </button>
            <button type="button" className="btn sm" disabled={!sel.glb_sha || busy === 'glb'} onClick={() => sel.glb_sha && void download('glb', (f) => downloadBlob(sel.glb_sha!, f))} title={t('ws.rev.dlGlb')}>
              <Download /> GLB
            </button>
          </>
        )}
        {canDesign && (
          <button type="button" className="btn sm" onClick={onImport}>
            <FileInput /> {t('ws.import.open')}
          </button>
        )}
      </div>
      {exporting && sel && (
        <StepExportDialog title={`${t('look.export.title')} · ${partNumber} ${sel.label}`} onClose={() => setExporting(false)}
          create={(c) => createPartExport(sel.id, { protocol: c.protocol, appearance: exportAppearance, on_color_loss: c.on_color_loss })} />
      )}
    </div>
  );
}
