// Recognition entry of the New drawing dialog: the full page catalog of a PDF / image file version with thumbnails
// and per-page selection (default: every readable page; the total is always shown, nothing is dropped silently; a
// page that cannot be read is shown failed and cannot be chosen), the switch for the AI model as a second reader,
// for an image source how it was captured, and the sheet size the person states (an image, or a PDF's scanned pages).

import { useEffect, useRef, useState } from 'react';
import { getPageCatalog, pageThumbnailUrl, SHEET_SIZES, type CaptureKind, type CatalogPage, type PageCatalog, type SheetSize } from '../../api/recognition';
import { ErrorNotice, Spinner } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { fmtNum } from './geometry';
import { selectablePages } from './recognition';

export interface RecognitionChoice {
  catalog: PageCatalog | null;
  pages: number[];
  model: boolean;
  /** Pages per run allowed for this source (null while unknown: the server checks). */
  maxPages: number | null;
  /** Image sources only (the server refuses it for a PDF). */
  capture: CaptureKind;
  /** An image's sheet, or a PDF's scanned pages (a scanner's page box is never the sheet's size). */
  sheetSize: SheetSize | null;
}

/** The create-run options of a choice: capture goes only with an image source, a stated sheet size with any. */
export function captureOptions(v: RecognitionChoice): { capture?: CaptureKind; sheet_size?: SheetSize } {
  const size = v.sheetSize ? { sheet_size: v.sheetSize } : {};
  return v.catalog?.kind === 'image' ? { capture: v.capture, ...size } : size;
}

/** Lazily loaded thumbnail (fetched when scrolled into view; the object URL is revoked on unmount). */
export function PageThumb({ load, label }: { load: (signal: AbortSignal) => Promise<string>; label: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (typeof IntersectionObserver === 'undefined') {
      setVisible(true);
      return;
    }
    const io = new IntersectionObserver((entries) => entries.some((x) => x.isIntersecting) && setVisible(true), { rootMargin: '120px' });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  useEffect(() => {
    if (!visible) return;
    const ctrl = new AbortController();
    let made: string | null = null;
    loadRef.current(ctrl.signal).then(
      (u) => {
        made = u;
        if (ctrl.signal.aborted) URL.revokeObjectURL(u);
        else setUrl(u);
      },
      () => !ctrl.signal.aborted && setFailed(true),
    );
    return () => {
      ctrl.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [visible]);
  return (
    <div ref={ref} className="dr-thumb" aria-hidden={!url}>
      {url ? <img src={url} alt={label} /> : <span className="faint small">{failed ? '—' : '…'}</span>}
    </div>
  );
}

function pageSize(p: CatalogPage): string {
  return p.width_mm && p.height_mm ? `${fmtNum(p.width_mm, 0)}×${fmtNum(p.height_mm, 0)} mm` : '';
}

export function RecognitionSetup({ projectId, fileVersionId, value, onChange }: { projectId: string; fileVersionId: string; value: RecognitionChoice; onChange: (v: RecognitionChoice) => void }) {
  const { t } = useI18n();
  const catalog = useResource((signal) => getPageCatalog(projectId, fileVersionId, { signal }), [projectId, fileVersionId]);
  const latest = useRef(value);
  latest.current = value;
  // mounted per file version (keyed by the dialog), so a catalog here always belongs to `fileVersionId`
  useEffect(() => {
    const c = catalog.data;
    if (c) onChange({ ...latest.current, catalog: c, pages: selectablePages(c), maxPages: c.limits.max_run_pages });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalog.data]);

  const c = value.catalog;
  const maxPages = value.maxPages;
  const selected = new Set(value.pages);
  const toggle = (i: number) => onChange({ ...value, pages: c!.pages.map((p) => p.index).filter((x) => (x === i ? !selected.has(x) : selected.has(x))) });
  const over = maxPages != null && value.pages.length > maxPages;

  return (
    <div className="stack-sm dr-rec-setup">
      <label className="check">
        <input type="checkbox" checked={value.model} onChange={(e) => onChange({ ...value, model: e.target.checked })} /> {t('dr.rec.new.model')}
      </label>
      <p className="faint small">{t(value.model ? 'dr.rec.new.modelOn' : 'dr.rec.new.modelOff')}</p>
      {catalog.error != null && <ErrorNotice error={catalog.error} onRetry={catalog.reload} />}
      {!c && !catalog.error && <Spinner label={t('dr.rec.new.cataloguing')} />}
      {c && (
        <>
          <div className="form-grid">
            {c.kind === 'image' && (
              <div className="field">
                <span>{t('dr.rec.new.capture')}</span>
                <div className="seg" role="group" aria-label={t('dr.rec.new.capture')}>
                  {(['scan', 'photo'] as const).map((k) => (
                    <button key={k} type="button" className="seg-btn" aria-pressed={value.capture === k} onClick={() => onChange({ ...value, capture: k })}>
                      {t(`dr.rec.new.capture.${k}`)}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <label className="field">
              <span>{t('dr.rec.new.sheetSize')}</span>
              <select className="input" value={value.sheetSize ?? ''} onChange={(e) => onChange({ ...value, sheetSize: (e.target.value || null) as SheetSize | null })}>
                <option value="">{t('dr.rec.new.sheetSize.none')}</option>
                {SHEET_SIZES.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </label>
          </div>
          <p className="faint small">{t(c.kind === 'image' ? 'dr.rec.new.photoHint' : 'dr.rec.new.pdfSizeHint')}</p>
        </>
      )}
      {c && (
        <>
          <div className="dr-row wrap dr-rec-pagebar">
            <b>{t('dr.rec.new.selected', { n: value.pages.length, total: c.page_count })}</b>
            <button type="button" className="btn sm ghost" onClick={() => onChange({ ...value, pages: selectablePages(c) })}>
              {t('dr.rec.new.all')}
            </button>
            <button type="button" className="btn sm ghost" onClick={() => onChange({ ...value, pages: [] })}>
              {t('dr.rec.new.none')}
            </button>
            {maxPages != null && <span className="faint small">{t('dr.rec.new.max', { n: maxPages })}</span>}
          </div>
          {c.pages.length < c.page_count && <p className="callout err small">{t('dr.rec.new.catalogShort', { n: c.pages.length, total: c.page_count })}</p>}
          {over && <p className="callout err small" role="alert">{t('dr.rec.new.tooMany', { n: value.pages.length, max: maxPages! })}</p>}
          {!value.pages.length && <p className="faint small">{t('dr.rec.new.pickOne')}</p>}
          <ul className="dr-rec-pages" aria-label={t('dr.rec.new.pages')}>
            {c.pages.map((p) => {
              const failed = p.status === 'failed';
              return (
                <li key={p.index} className={failed ? 'is-failed' : selected.has(p.index) ? 'is-on' : ''}>
                  <label>
                    <input type="checkbox" checked={selected.has(p.index)} disabled={failed} onChange={() => toggle(p.index)} aria-label={t('dr.rec.new.pageN', { id: p.page_id })} />
                    {failed ? <div className="dr-thumb" aria-hidden /> : <PageThumb load={(signal) => pageThumbnailUrl(projectId, fileVersionId, p.index, 160, { signal })} label={p.page_id} />}
                    <span className="mono small">{p.page_id}</span>
                    <span className="faint small">{failed ? t('dr.rec.status.failed') : pageSize(p)}</span>
                    {p.error && <span className="small dr-rec-err">{p.error.message || p.error.code}</span>}
                  </label>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}
