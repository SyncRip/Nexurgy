import { describe,expect,it } from 'vitest';
import { PROVIDERS,type ModelConfig } from '../../api/types';
import { en } from '../../i18n/en';
import { zh } from '../../i18n/zh';
import {
DEFAULT_ENV,
GATEWAY_ENV,
GEMINI_OPENAI_BASE_URL,
OPENAI_BASE_URL,
PRESETS,
formFromConfig,
keyRoutePreview,
needsKey,
normalizeEnvName,
presetForm,
revocableOld,
toCreate,
toListRequest,
toPatch,
validateForm,
withProvider,
} from './modelConfigForm';

const existing: ModelConfig = {
  id: 'm1',
  label: 'GPT',
  provider: 'openai_compatible',
  model_id: 'gpt-6.1-sol',
  base_url: 'https://gateway.example/v1',
  secret_ref: 'env:OPENAI_API_KEY',
  capabilities: { text: true, vision: true, structured: true },
  is_default: true,
  enabled: true,
  key_present: true,
  ready: true,
  issues: [],
  last_test: null,
};

describe('model config form', () => {
  it('GPT preset defaults to the Responses protocol without a custom endpoint', () => {
    const f = presetForm('gpt', true);
    expect(f.model_id).toBe('gpt-6-astra');
    expect(f.provider).toBe('openai');
    expect(f.base_url).toBe('');
    expect(f.is_default).toBe(true);
    expect(validateForm(f)).toEqual({});
    expect(toCreate(f)).toMatchObject({ base_url: null, secret_ref: 'env:OPENAI_API_KEY' });
  });

  it('only accepts an environment variable name for the key', () => {
    const f = presetForm('gpt', false);
    expect(validateForm({ ...f, env_name: 'sk-live-abc123' })).toEqual({ env_name: 'invalid_env' });
    expect(validateForm({ ...f, env_name: '' })).toEqual({ env_name: 'required' });
    expect(normalizeEnvName(' env:my_key ')).toBe('MY_KEY');
    expect(validateForm({ ...f, env_name: 'env:MY_KEY' })).toEqual({});
  });

  it('requires a base URL for OpenAI-compatible gateways and checks its form', () => {
    const f = { ...presetForm('gpt', false), provider: 'openai_compatible' as const };
    expect(validateForm({ ...f, base_url: '' })).toEqual({ base_url: 'required' });
    expect(validateForm({ ...presetForm('gpt', false), base_url: '' })).toEqual({});
    expect(validateForm({ ...f, base_url: 'gateway.example' })).toEqual({ base_url: 'invalid_url' });
    expect(validateForm({ ...presetForm('gemini', false), base_url: '' })).toEqual({});
    expect(validateForm({ ...f, base_url: 'https://gateway.example/v1', label: ' ', model_id: '' })).toEqual({ label: 'required', model_id: 'required' });
  });

  it("OpenAI-compatible: a new configuration stores OpenAI's standard address; an existing one keeps its own", () => {
    expect(OPENAI_BASE_URL).toBe('https://api.openai.com/v1');
    const fresh = withProvider(presetForm('gpt', false), 'openai_compatible');
    expect(fresh.base_url).toBe(OPENAI_BASE_URL);
    expect(toCreate(fresh).base_url).toBe(OPENAI_BASE_URL);
    // the field is read-only; whatever the form holds, a create sends the standard address
    expect(toCreate({ ...fresh, base_url: 'https://other.example/v1' }).base_url).toBe(OPENAI_BASE_URL);
    expect(toListRequest(fresh)?.base_url).toBe(OPENAI_BASE_URL);
    // an existing configuration shows and keeps its stored address: nothing to patch for it
    const f = formFromConfig(existing);
    expect(f.base_url).toBe(existing.base_url);
    expect(toPatch(f, existing)).toEqual({});
    expect(toPatch({ ...f, label: 'Renamed' }, existing)).toEqual({ label: 'Renamed' });
    // a stored null (never written by the server) shows the standard address
    expect(formFromConfig({ ...existing, base_url: null }).base_url).toBe(OPENAI_BASE_URL);
  });

  it('patches only what changed', () => {
    const f = formFromConfig(existing);
    expect(toPatch(f, existing)).toEqual({});
    expect(toPatch({ ...f, enabled: false }, existing)).toEqual({ enabled: false });
    expect(toPatch({ ...f, base_url: '' }, existing)).toEqual({ base_url: null });
    expect(toPatch({ ...f, default_for: ['assistant'] }, existing)).toEqual({ default_for: ['assistant'] });
    expect(toCreate(f)).not.toHaveProperty('capabilities');
    expect(toPatch({ ...f, env_name: 'OTHER_KEY' }, existing)).toEqual({ secret_ref: 'env:OTHER_KEY' });
  });
});

const KEY = 'sk-test-W1-form-0123456789abcdef';
const direct: ModelConfig = {
  ...existing,
  id: 'm2',
  secret_ref: null,
  credential_source: 'direct',
  credential_status: 'active',
  credential_version: 3,
  config_version: 5,
  credential_versions: [
    { version: 3, source: 'direct', status: 'active', created_at: null, replaced_at: null, revoked_at: null, cleared_at: null },
    { version: 2, source: 'direct', status: 'replaced', created_at: null, replaced_at: null, revoked_at: null, cleared_at: null },
    { version: 1, source: 'direct', status: 'revoked', created_at: null, replaced_at: null, revoked_at: null, cleared_at: null },
  ],
};

describe('direct API key (W1)', () => {
  it('creates with a write-only key and refuses the mask or an empty key', () => {
    const f = { ...presetForm('gpt', false), credential_source: 'direct' as const, api_key: ` ${KEY} ` };
    expect(validateForm(f)).toEqual({});
    const body = toCreate(f);
    expect(body.credential).toEqual({ api_key: KEY });
    expect(body.secret_ref).toBeUndefined();
    expect(validateForm({ ...f, api_key: '' })).toEqual({ api_key: 'required' });
    expect(validateForm({ ...f, api_key: '••••••••' })).toEqual({ api_key: 'masked' });
    expect(validateForm({ ...f, api_key: 'sk-…cdef' })).toEqual({ api_key: 'masked' });
    expect(validateForm({ ...f, api_key: 'has space inside' })).toEqual({ api_key: 'invalid_key' });
  });

  it('keeps a stored key unless replace or clear is chosen explicitly', () => {
    const f = formFromConfig(direct);
    expect(f.stored_direct).toBe(true);
    expect(f.api_key).toBe('');
    expect(validateForm(f)).toEqual({});
    expect(needsKey(f)).toBe(false);
    expect(toPatch(f, direct)).toEqual({});
    expect(toPatch({ ...f, label: 'Renamed' }, direct)).toEqual({ label: 'Renamed' });
    const replace = { ...f, key_action: 'replace' as const };
    expect(validateForm(replace)).toEqual({ api_key: 'required' });
    expect(toPatch({ ...replace, api_key: KEY }, direct)).toEqual({ credential: { api_key: KEY } });
    expect(toPatch({ ...f, key_action: 'clear' }, direct)).toEqual({ credential: { clear: true } });
    // A cleared / revoked config has nothing to keep: a key is required.
    const cleared = formFromConfig({ ...direct, credential_status: 'cleared', credential_version: null });
    expect(cleared.stored_direct).toBe(false);
    expect(validateForm(cleared)).toEqual({ api_key: 'required' });
  });

  it('switches sources explicitly and lists the replaced versions that can be revoked', () => {
    const toEnv = { ...formFromConfig(direct), credential_source: 'env' as const, env_name: 'GATEWAY_KEY' };
    expect(toPatch(toEnv, direct)).toEqual({ secret_ref: 'env:GATEWAY_KEY' });
    const toDirect = { ...formFromConfig(existing), credential_source: 'direct' as const };
    expect(validateForm(toDirect)).toEqual({ api_key: 'required' });
    expect(toPatch({ ...toDirect, api_key: KEY }, existing)).toEqual({ credential: { api_key: KEY } });
    expect(revocableOld(direct)).toEqual([2]);
  });
});

describe('fetch models request', () => {
  it('uses the named variable, a typed key, or the saved key of the edited config', () => {
    const f = presetForm('gpt', false);
    expect(toListRequest(f)).toEqual({ provider: 'openai', base_url: null, credential: { env_name: 'OPENAI_API_KEY' } });

    const direct = { ...f, credential_source: 'direct' as const, api_key: '' };
    expect(toListRequest(direct)).toBeNull(); // no key typed yet
    expect(toListRequest({ ...direct, api_key: '••••••••••' })).toBeNull(); // the mask is never a key
    expect(toListRequest({ ...direct, api_key: ' sk-typed-key-123 ' })?.credential).toEqual({ api_key: 'sk-typed-key-123' });

    const saved: ModelConfig = { ...existing, secret_ref: null, credential_source: 'direct', credential_status: 'active' };
    expect(toListRequest(formFromConfig(saved), saved)).toEqual({
      provider: 'openai_compatible', base_url: 'https://gateway.example/v1', config_id: 'm1', credential: { keep: true },
    });
    expect(toListRequest({ ...formFromConfig(saved), key_action: 'clear' }, saved)).toBeNull();
  });
});

// Dummy keys only (shapes of the two Google key formats and a third-party key); never a real key.
const AQ_KEY = 'AQ.Ab-dummy-key-0001';
const AIZA_KEY = 'AIzaDummyKey000000000001';
const SK_KEY = 'sk-dummy-key-0001';

describe('Gemini — OpenAI-compatible (key-routed)', () => {
  it('preset sets the routed kind, gemini-3.8-flash, GEMINI_API_KEY and the fixed address (AC1)', () => {
    expect(PRESETS.map((p) => p.id)).toEqual(['gpt', 'gemini', 'gemini_openai']);
    const f = presetForm('gemini_openai', false);
    expect(f).toMatchObject({
      label: 'Gemini — OpenAI-compatible',
      provider: 'gemini_openai_compatible',
      model_id: 'gemini-3.8-flash',
      base_url: 'https://generativelanguage.googleapis.com/v1beta/openai/',
      env_name: 'GEMINI_API_KEY',
      credential_source: 'env',
    });
    expect(DEFAULT_ENV.gemini_openai_compatible).toBe('GEMINI_API_KEY');
    expect(validateForm(f)).toEqual({});
  });

  it('create payload sends the fixed address with an env reference or a direct key (AC1, AC2)', () => {
    const f = presetForm('gemini_openai', true);
    expect(toCreate(f)).toEqual({
      label: 'Gemini — OpenAI-compatible',
      provider: 'gemini_openai_compatible',
      model_id: 'gemini-3.8-flash',
      base_url: GEMINI_OPENAI_BASE_URL,
      default_for: [],
      is_default: true,
      enabled: true,
      secret_ref: 'env:GEMINI_API_KEY',
    });
    const direct = toCreate({ ...f, credential_source: 'direct', api_key: ` ${SK_KEY} ` });
    expect(direct.base_url).toBe(GEMINI_OPENAI_BASE_URL);
    expect(direct.credential).toEqual({ api_key: SK_KEY });
    expect(direct.secret_ref).toBeUndefined();
  });

  it('choosing the kind fills the fixed address; choosing another kind clears it (AC1)', () => {
    const gpt = presetForm('gpt', false);
    const routed = withProvider(gpt, 'gemini_openai_compatible');
    expect(routed).toMatchObject({ provider: 'gemini_openai_compatible', base_url: GEMINI_OPENAI_BASE_URL, env_name: 'GEMINI_API_KEY' });
    expect(validateForm(routed)).toEqual({});

    const compatible = withProvider(routed, 'openai_compatible');
    expect(compatible).toMatchObject({ provider: 'openai_compatible', base_url: OPENAI_BASE_URL, env_name: GATEWAY_ENV });
    expect(validateForm(compatible)).toEqual({});
    expect(withProvider(routed, 'gemini')).toMatchObject({ provider: 'gemini', base_url: '', env_name: 'GEMINI_API_KEY' });
    expect(withProvider(routed, 'openai').base_url).toBe('');
    expect(withProvider(compatible, 'openai').base_url).toBe('');
    expect(withProvider(compatible, 'gemini_openai_compatible').base_url).toBe(GEMINI_OPENAI_BASE_URL);

    // Other kinds keep their own address; a custom key variable survives every switch.
    expect(withProvider(gpt, 'gemini').base_url).toBe(gpt.base_url);
    expect(withProvider(gpt, 'openai_compatible').base_url).toBe(OPENAI_BASE_URL);
    expect(withProvider({ ...gpt, env_name: 'MY_GEMINI_KEY' }, 'gemini_openai_compatible').env_name).toBe('MY_GEMINI_KEY');
  });

  it('accepts only the fixed address for the routed kind (D4)', () => {
    const f = presetForm('gemini_openai', false);
    expect(validateForm({ ...f, base_url: 'https://gw.invalid/v1' })).toEqual({ base_url: 'invalid_url' });
    expect(validateForm({ ...f, base_url: '' })).toEqual({ base_url: 'invalid_url' });
    expect(validateForm({ ...f, base_url: ` ${GEMINI_OPENAI_BASE_URL} ` })).toEqual({});
  });

  it('editing keeps the fixed address and patches nothing for it (AC2)', () => {
    const saved: ModelConfig = {
      ...existing,
      id: 'g1',
      label: 'Gemini OAI',
      provider: 'gemini_openai_compatible',
      model_id: 'gemini-3.8-flash',
      base_url: GEMINI_OPENAI_BASE_URL,
      secret_ref: 'env:GEMINI_API_KEY',
    };
    const f = formFromConfig(saved);
    expect(f.base_url).toBe(GEMINI_OPENAI_BASE_URL);
    expect(validateForm(f)).toEqual({});
    expect(toPatch(f, saved)).toEqual({});
    expect(toPatch({ ...f, model_id: 'gemini-2.5-pro' }, saved)).toEqual({ model_id: 'gemini-2.5-pro' });
    // A stored null still shows (and validates) the fixed address; the server treats sending it as a no-op.
    expect(formFromConfig({ ...saved, base_url: null }).base_url).toBe(GEMINI_OPENAI_BASE_URL);
  });

  it('fetch models names the routed kind and its fixed address; the server routes by key (AC1)', () => {
    const f = presetForm('gemini_openai', false);
    expect(toListRequest(f)).toEqual({ provider: 'gemini_openai_compatible', base_url: GEMINI_OPENAI_BASE_URL, credential: { env_name: 'GEMINI_API_KEY' } });
    expect(toListRequest({ ...f, credential_source: 'direct', api_key: AQ_KEY })?.credential).toEqual({ api_key: AQ_KEY });
  });

  it('previews the route of a typed direct key only (display only; the server decides)', () => {
    const f = { ...presetForm('gemini_openai', false), credential_source: 'direct' as const };
    expect(keyRoutePreview({ ...f, api_key: AQ_KEY })).toBe('official');
    expect(keyRoutePreview({ ...f, api_key: AIZA_KEY })).toBe('official');
    expect(keyRoutePreview({ ...f, api_key: `  ${AQ_KEY} ` })).toBe('official'); // trimmed, like the server
    expect(keyRoutePreview({ ...f, api_key: SK_KEY })).toBe('gateway');
    expect(keyRoutePreview({ ...f, api_key: AQ_KEY.toLowerCase() })).toBe('gateway'); // prefixes are case-sensitive
    expect(keyRoutePreview({ ...f, api_key: `x${AIZA_KEY}` })).toBe('gateway');
    // Nothing to classify: no key yet, the mask, an env reference, a kept stored key, or another kind.
    expect(keyRoutePreview({ ...f, api_key: '' })).toBeNull();
    expect(keyRoutePreview({ ...f, api_key: '••••••••' })).toBeNull();
    expect(keyRoutePreview({ ...f, credential_source: 'env', api_key: AQ_KEY })).toBeNull();
    expect(keyRoutePreview({ ...f, stored_direct: true, key_action: 'keep', api_key: '' })).toBeNull();
    expect(keyRoutePreview({ ...f, stored_direct: true, key_action: 'replace', api_key: SK_KEY })).toBe('gateway');
    expect(keyRoutePreview({ ...f, provider: 'openai_compatible', api_key: AQ_KEY })).toBeNull();
    expect(keyRoutePreview({ ...f, provider: 'gemini', api_key: AQ_KEY })).toBeNull();
  });

  it('labels every provider kind in both languages (AC10)', () => {
    for (const p of PROVIDERS) {
      expect(en[`provider.${p}`]).toBeTruthy();
      expect(zh[`provider.${p}`]).toBeTruthy();
      expect(en[`cred.protocol.${p}`]).toBeTruthy();
      expect(zh[`cred.protocol.${p}`]).toBeTruthy();
    }
    expect(en['provider.gemini_openai_compatible']).toBe('Gemini — OpenAI-compatible');
    expect(zh['provider.gemini_openai_compatible']).toBe('Gemini — OpenAI 兼容');
  });
});
