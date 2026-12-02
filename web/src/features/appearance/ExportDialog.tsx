// Derived STEP export: the user picks the protocol (AP203 geometry only, AP214 with the shown appearance) and what
// happens when a color cannot be written; the server creates (or reuses) the derived file, the browser downloads it
// under the server's name and the dialog shows what the manifest says was actually written (which appearance, which
// geometry). The canonical original download stays a separate button and never goes through here.

import { Download, FileDown } from 'lucide-react';
import { useId, useState } from 'react';
import { downloadDerivedExport, type ColorLossPolicy, type ExportResult, type StepProtocol } from '../../api/appearance';
import { Dialog } from '../../components/ui/Dialog';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import './appearance.css';
import { APPEARANCE_ERRORS } from './hooks';

export interface ExportChoice {
  kind: 'step' | 'parts_zip';
  protocol: StepProtocol;
  /** Sent as chosen: AP203 is geometry only on the server whatever this says. */
  on_color_loss: ColorLossPolicy;
  /** Assembly STEP only: the selected sub-tree (a part set is always the whole assembly). */
  path?: string;
}

const describe = (x: unknown): string => {
  if (typeof x === 'string') return x;
  if (x && typeof x === 'object') {
    const o = x as Record<string, unknown>;
    const parts = [o.code ?? o.reason, o.path ?? o.part ?? o.region, o.srgb].filter((v) => typeof v === 'string' && v);
    if (parts.length) return parts.join(' · ');
  }
  return JSON.stringify(x);
};

const short = (sha: string | null | undefined) => (sha ? sha.slice(0, 12) : '—');

function ManifestSummary({ result }: { result: ExportResult }) {
  const { t } = useI18n();
  const { manifest } = result;
  const losses = manifest.color?.losses ?? [];
  const rb = manifest.readback;
  const look = manifest.appearance;
  return (
    <ul className="look-manifest small">
      <li>{look ? t('look.export.appearance', { seq: look.seq, sha: short(look.sha) }) : t('look.export.noAppearance')}</li>
      {!!manifest.part_appearances?.length && <li>{t('look.export.partAppearances', { n: manifest.part_appearances.length })}</li>}
      <li className="mono">{t('look.export.geometry', { fingerprint: short(manifest.geometry?.fingerprint) })}</li>
      {result.cached && <li>{t('look.export.cached')}</li>}
      <li>
        {manifest.actual_protocol === manifest.requested_protocol
          ? t('look.export.protocolLine', { protocol: manifest.actual_protocol })
          : <strong className="look-warn-text">{t('look.export.switched', { requested: manifest.requested_protocol, actual: manifest.actual_protocol })}</strong>}
      </li>
      <li>{t('look.export.schema', { list: (manifest.file_schema ?? []).join(', ') })}</li>
      <li>{t('look.export.written', { n: manifest.color?.written?.length ?? 0 })}</li>
      <li className={losses.length ? 'look-warn-text' : undefined}>
        {t('look.export.losses', { n: losses.length })}
        {losses.length > 0 && <ul>{losses.map((l, i) => <li key={i}><code>{describe(l)}</code></li>)}</ul>}
      </li>
      {rb && (
        <li>
          {t('look.export.readback', { status: rb.status })}
          {typeof rb.max_channel_error === 'number' ? ` · ${t('look.export.readbackErr', { err: rb.max_channel_error.toFixed(4) })}` : ''}
        </li>
      )}
      {manifest.files?.length > 1 && <li>{t('look.export.files', { n: manifest.files.length })}</li>}
      <li className="faint">{t('look.export.sameKernel')}</li>
    </ul>
  );
}

export function StepExportDialog({ title, assembly, create, onClose }: {
  title: string;
  /** Assembly exports choose the file and may be limited to the selected instance. */
  assembly?: { scopePath: string | null };
  create: (choice: ExportChoice) => Promise<ExportResult>;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const uid = useId();
  const [kind, setKind] = useState<ExportChoice['kind']>('step');
  const [protocol, setProtocol] = useState<StepProtocol>('AP214');
  const [loss, setLoss] = useState<ColorLossPolicy>('reject');
  const [scoped, setScoped] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<ExportResult | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const path = kind === 'step' && scoped ? assembly?.scopePath : null;
      const r = await create({ kind, protocol, on_color_loss: loss, ...(path ? { path } : {}) });
      setResult(r);
      await downloadDerivedExport(r);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  const radio = <V extends string>(name: string, value: V, current: V, set: (v: V) => void, label: string, hint?: string) => (
    <label key={value} className="check look-mode">
      <input type="radio" name={`${uid}-${name}`} checked={current === value} onChange={() => set(value)} disabled={busy} />
      <span>
        <strong>{label}</strong>
        {hint && <span className="faint small"> {hint}</span>}
      </span>
    </label>
  );

  return (
    <Dialog title={title} onClose={onClose} busy={busy} onSubmit={() => void run()}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>{t('common.close')}</button>
          {result && (
            <button type="button" className="btn" disabled={busy} onClick={() => void downloadDerivedExport(result).catch(setError)}>
              <Download aria-hidden /> {t('look.export.again')}
            </button>
          )}
          <button type="submit" className="btn primary" disabled={busy}>
            <FileDown aria-hidden /> {t('look.export.run')}
          </button>
        </>
      }>
      <div className="stack-sm">
        {assembly && (
          <fieldset className="look-fieldset">
            <legend className="small strong">{t('look.export.kind')}</legend>
            {radio('kind', 'step', kind, setKind, t('look.export.kind.step'))}
            {radio('kind', 'parts_zip', kind, setKind, t('look.export.kind.parts_zip'))}
            {assembly.scopePath && kind === 'step' && (
              <label className="check">
                <input type="checkbox" checked={scoped} onChange={(e) => setScoped(e.target.checked)} disabled={busy} />
                <span>{t('look.export.scope', { path: assembly.scopePath })}</span>
              </label>
            )}
          </fieldset>
        )}
        <fieldset className="look-fieldset">
          <legend className="small strong">{t('look.export.protocol')}</legend>
          {radio('protocol', 'AP214', protocol, setProtocol, t('look.export.ap214'), t('look.export.ap214Hint'))}
          {radio('protocol', 'AP203', protocol, setProtocol, t('look.export.ap203'), t('look.export.ap203Hint'))}
        </fieldset>
        {protocol === 'AP214' && (
          <fieldset className="look-fieldset">
            <legend className="small strong">{t('look.export.loss')}</legend>
            {radio('loss', 'reject', loss, setLoss, t('look.export.reject'))}
            {radio('loss', 'allow', loss, setLoss, t('look.export.allow'))}
          </fieldset>
        )}
        <ErrorNotice error={error} overrides={APPEARANCE_ERRORS} />
        {result && (
          <div className="callout ok slim stack-sm" role="status">
            <strong>{t('look.export.done', { file: result.filename })}</strong>
            <ManifestSummary result={result} />
          </div>
        )}
      </div>
    </Dialog>
  );
}
