// @vitest-environment jsdom
// F-P1 (AC35): a diagnostic is shown to every viewer of the request (a designer too, not only an administrator), so the
// texts looked up by its code and recovery name no server setting; model management has its own (mc.code.*).
import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { AiDiagnostic } from '../../api/types';
import { en } from '../../i18n/en';
import { I18nProvider } from '../../i18n/I18nProvider';
import { zh } from '../../i18n/zh';
import { AiFailureDetails } from './AiFailureDetails';

// What services/assistant.py's _diagnostic puts on a request that failed at selection on a gateway-routed key.
const GATEWAY: AiDiagnostic = {
  code: 'gateway_not_configured', stage: 'resolve', purpose: 'planning', config_id: null, config_version: null, call_ids: [],
  retryable: false, recovery: ['configure_gateway', 'choose_other_config'], provider_code: 'gateway_not_configured',
};

describe('AI failure diagnostics name no server setting (F-P1)', () => {
  it.each([['en', en], ['zh', zh]] as const)('the gateway diagnostic in %s', (lang, dict) => {
    localStorage.setItem('partroute.lang', lang);
    const { container } = render(<I18nProvider><AiFailureDetails diagnostic={GATEWAY} /></I18nProvider>);
    expect(container.textContent).toContain(dict['diag.code.gateway_not_configured']);
    expect(container.textContent).toContain(dict['diag.recovery.configure_gateway']);
    expect(container.textContent).not.toContain('PARTROUTE_');
  });

  it('no diagnostic text and no simulated label any viewer reads names one, in either language', () => {
    const viewer = (k: string) => k.startsWith('diag.') || k === 'collab.simulatedHint' || k === 'wf.simulated.title';
    for (const dict of [en, zh]) {
      expect(Object.entries(dict).filter(([k, v]) => viewer(k) && v.includes('PARTROUTE_')).map(([k]) => k)).toEqual([]);
    }
    expect(en['mc.code.gateway_not_configured']).toContain('PARTROUTE_AI_GATEWAY_URL_GEMINI'); // administrators keep it
  });
});
