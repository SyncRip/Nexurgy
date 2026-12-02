// Start-page examples by input type (11-27-ux-first-minutes F2, design §8): five cards — text, a drawing image, a PDF
// drawing, a DXF / DWG drawing, a STEP to change. A click only fills the composer (through the caller) and says which
// file to attach; nothing is ever sent from here.

import { useState } from 'react';
import { useI18n } from '../../i18n/I18nProvider';
import type { MessageKey } from '../../i18n/en';

export type StartExampleKind = 'text' | 'image' | 'pdf' | 'cad' | 'step';

/** The repository file each example names (none for text). The texts of `fm.examples.<kind>.*` are written for them. */
export const START_EXAMPLES: readonly { kind: StartExampleKind; file: string | null }[] = [
  { kind: 'text', file: null },
  { kind: 'image', file: 'validation/autonomous-pdf/cases/plate-bracket/drawing.pdf' },
  { kind: 'pdf', file: 'validation/autonomous-pdf/cases/plate-bracket/drawing.pdf' },
  { kind: 'cad', file: 'samples/cad/2d-drawings/BHD1-200／1140(660)- 4G(1).dwg' },
  { kind: 'step', file: 'validation/autonomous-pdf/cases/plate-bracket/truth.step' },
];

const key = (kind: StartExampleKind, part: 'title' | 'prompt' | 'attach') => `fm.examples.${kind}.${part}` as MessageKey;

/** `onPick(text)` fills the composer and focuses it; the card then says which file to attach. */
export function StartExamples({ onPick }: { onPick: (text: string) => void }) {
  const { t } = useI18n();
  const [picked, setPicked] = useState<StartExampleKind | null>(null);
  const attach = (kind: StartExampleKind, file: string | null) => t(key(kind, 'attach'), file ? { file } : undefined);
  const chosen = START_EXAMPLES.find((e) => e.kind === picked) ?? null;

  return (
    <section className="fm-examples" aria-label={t('fm.examples.title')}>
      <h3>{t('fm.examples.title')}</h3>
      <p className="fm-examples-hint">{t('fm.examples.hint')}</p>
      <div className="fm-examples-grid">
        {START_EXAMPLES.map(({ kind, file }) => (
          <button key={kind} type="button" className="fm-example" data-example={kind} aria-pressed={picked === kind}
            onClick={() => { setPicked(kind); onPick(t(key(kind, 'prompt'))); }}>
            <span className="fm-example-title">{t(key(kind, 'title'))}</span>
            <span className="fm-example-prompt">{t(key(kind, 'prompt'))}</span>
            <span className="fm-example-attach">{attach(kind, file)}</span>
          </button>
        ))}
      </div>
      <p className="fm-examples-filled" role="status">
        {chosen ? t('fm.examples.filled', { title: t(key(chosen.kind, 'title')), attach: attach(chosen.kind, chosen.file) }) : ''}
      </p>
    </section>
  );
}
