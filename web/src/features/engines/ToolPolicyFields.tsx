// The CAD tool policy fields over the server's tool table: the preferred tool (Auto or one allowed, available tool)
// and the allowed tools (checkboxes, at least one; an unavailable tool shows its reason). Used by the project setting
// and the running "change tools" control.

import { AlertTriangle } from 'lucide-react';
import { CAD_TOOLS, getCadTools, type CadTool, type CadToolCatalog, type CadToolPolicy } from '../../api/cadTools';
import { Field } from '../../components/ui/Form';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { reasonLabel, toolLabel } from './labels';

export const useCadTools = (enabled = true) => useResource((signal) => getCadTools({ signal }), [], { enabled });

/** The policy with one tool allowed or not; a preferred tool that is no longer allowed falls back to Auto. */
export function toggleAllowed(p: CadToolPolicy, tool: CadTool, on: boolean): CadToolPolicy {
  const allowed_tools = CAD_TOOLS.filter((x) => (x === tool ? on : p.allowed_tools.includes(x)));
  const keep = p.preferred_tool === 'auto' || allowed_tools.includes(p.preferred_tool);
  return { preferred_tool: keep ? p.preferred_tool : 'auto', allowed_tools };
}

export function ToolPolicyFields({ value, tools, disabled, onChange }: {
  value: CadToolPolicy;
  /** undefined while loading: the fields stay disabled. */
  tools: CadToolCatalog | undefined;
  disabled?: boolean;
  onChange: (next: CadToolPolicy) => void;
}) {
  const { t } = useI18n();
  const locked = disabled || !tools;
  const info = (id: CadTool) => tools?.tools.find((x) => x.id === id);
  const why = (id: CadTool) => {
    const x = info(id);
    return x && !x.available ? [reasonLabel(t, x.reason), x.reason?.detail].filter(Boolean).join(' · ') : null;
  };
  const preferred = value.preferred_tool === 'auto' ? null : info(value.preferred_tool);
  return (
    <div className="ct-fields">
      <Field label={t('ct.preferred.label')}>
        <select className="select" value={value.preferred_tool} disabled={locked} onChange={(e) => onChange({ ...value, preferred_tool: e.target.value as CadToolPolicy['preferred_tool'] })}>
          <option value="auto">{t('ct.tool.auto')}</option>
          {CAD_TOOLS.map((id) => {
            const allowed = value.allowed_tools.includes(id);
            const down = !!info(id) && !info(id)!.available;
            const label = toolLabel(t, id, info(id)?.label);
            return (
              <option key={id} value={id} disabled={!allowed || down}>
                {!allowed ? t('ct.option.notAllowed', { tool: label }) : down ? t('ct.option.unavailable', { tool: label, reason: reasonLabel(t, info(id)!.reason) }) : label}
              </option>
            );
          })}
        </select>
      </Field>
      <fieldset className="ct-allowed" disabled={locked}>
        <legend>{t('ct.allowed.label')}</legend>
        {CAD_TOOLS.map((id) => {
          const on = value.allowed_tools.includes(id);
          const reason = why(id);
          return (
            <label key={id} className="check ct-check">
              <input type="checkbox" checked={on} disabled={on && value.allowed_tools.length === 1} onChange={(e) => onChange(toggleAllowed(value, id, e.target.checked))} />
              <span>{toolLabel(t, id, info(id)?.label)}</span>
              {reason && <span className="faint small">{t('ct.unavailable', { reason })}</span>}
            </label>
          );
        })}
      </fieldset>
      {preferred && !preferred.available && (
        <p className="callout warn slim" role="status">
          <AlertTriangle aria-hidden /> <span className="grow">{t('ct.preferredOff', { tool: toolLabel(t, preferred.id, preferred.label) })}</span>
        </p>
      )}
    </div>
  );
}
