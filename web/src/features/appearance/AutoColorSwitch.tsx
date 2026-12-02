// Project setting for automatic coloring of new work, next to the default Turbo switch. A project that never set it
// follows the profile default (on). Turning it off stops new automatic colors and never clears existing ones.

import '../turbo/policy.css';
import { Palette } from 'lucide-react';
import { useI18n } from '../../i18n/I18nProvider';

export function AutoColorSwitch({ value, effective, onChange, disabled }: { value: boolean | null; effective: boolean; onChange: (on: boolean) => void; disabled?: boolean }) {
  const { t } = useI18n();
  const checked = value ?? effective;
  return (
    <label className="pol-switch">
      <input type="checkbox" role="switch" checked={checked} aria-checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="pol-switch-title">
        <Palette aria-hidden /> {t('look.setting.title')} · {value === null && checked ? t('look.setting.onDefault') : checked ? t('look.setting.on') : t('look.setting.off')}
      </span>
      <span className="pol-switch-desc">{t('look.setting.hint')}</span>
    </label>
  );
}
