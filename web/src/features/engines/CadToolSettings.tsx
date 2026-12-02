// Project setting for the CAD tool policy of new modeling requests, next to the default Turbo switch. Requests freeze
// the policy when they start; changing it never affects running or finished ones.

import './engines.css';
import { Cpu } from 'lucide-react';
import type { CadToolPolicy, CadToolsSnapshot } from '../../api/cadTools';
import { ErrorNotice } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { ToolPolicyFields, useCadTools } from './ToolPolicyFields';

export function CadToolSettings({ value, onChange, disabled }: { value: CadToolsSnapshot; onChange: (next: CadToolPolicy) => void; disabled?: boolean }) {
  const { t } = useI18n();
  const tools = useCadTools();
  const policy: CadToolPolicy = { preferred_tool: value.preferred_tool, allowed_tools: value.allowed_tools };
  return (
    <section className="ct-settings" aria-label={t('ct.settings.title')}>
      <span className="ct-settings-title"><Cpu aria-hidden /> {t('ct.settings.title')}</span>
      <ToolPolicyFields value={policy} tools={tools.data} disabled={disabled} onChange={onChange} />
      <span className="ct-settings-desc">{t('ct.settings.hint')}</span>
      <ErrorNotice error={tools.error} onRetry={tools.reload} />
    </section>
  );
}
