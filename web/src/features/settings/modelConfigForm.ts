// Model configuration form (R1.2 P3, Settings; W1 credentials): admins create and edit the server's model
// configurations. A key comes either from a server environment variable (the form names the variable,
// secret_ref "env:NAME") or is entered directly: then it is sent once, write-only, and the server stores it
// encrypted. The typed key lives only in this form's component state until submit — never in
// localStorage / sessionStorage, the URL or a later response. Editing a stored key is explicit:
// keep it, replace it with a new one, or clear it; the masked placeholder is never submitted.

import type { CredentialSource,KeyRoute,ModelConfig,ModelConfigCreate,ModelConfigPatch,ModelListRequest,ModelPurpose,Provider } from '../../api/types';

export type KeyAction = 'keep' | 'replace' | 'clear';

export interface ModelConfigForm {
  label: string;
  provider: Provider;
  model_id: string;
  base_url: string;
  /** Where the key comes from. */
  credential_source: CredentialSource;
  /** Variable name only, without the "env:" prefix. */
  env_name: string;
  /** A directly entered key (component state only; sent once on submit). */
  api_key: string;
  /** Editing: keep the stored key, replace it, or clear it (env: clear removes the reference). */
  key_action: KeyAction;
  /** The edited config currently has a usable stored direct key (keep is possible). */
  stored_direct: boolean;
  default_for: ModelPurpose[];
  is_default: boolean;
  enabled: boolean;
}

export type FormErrors = Partial<
  Record<'label' | 'model_id' | 'base_url' | 'env_name' | 'api_key', 'required' | 'invalid_env' | 'invalid_url' | 'masked' | 'invalid_key'>
>;

export interface Preset {
  id: 'gpt' | 'gemini' | 'gemini_openai';
  form: Omit<ModelConfigForm, 'is_default' | 'enabled' | 'credential_source' | 'api_key' | 'key_action' | 'stored_direct'>;
}

/** The key-routed Gemini kind: the server picks the endpoint from the key. */
export const GEMINI_ROUTED = 'gemini_openai_compatible' satisfies Provider;
/** Fixed base URL of the routed kind; mirrors GEMINI_OPENAI_BASE_URL in server/app/ai/providers/gemini_routing.py
 * (the server stores exactly this string and refuses any other value). */
export const GEMINI_OPENAI_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta/openai/';
/** The plain OpenAI-compatible kind: read-only in the dialog, and a new configuration always stores OpenAI's standard
 * address (mirrors OPENAI_BASE_URL in gemini_routing.py). The server's PARTROUTE_AI_GATEWAY_URL_OPENAI, when set, is
 * where its requests really go; an existing configuration keeps (and shows) its stored address. */
export const COMPATIBLE = 'openai_compatible' satisfies Provider;
export const OPENAI_BASE_URL = 'https://api.openai.com/v1';
/** Official Google key prefixes (case-sensitive, trimmed key), for the dialog's route preview only: the server
 * decides the real route (gemini_routing.py OFFICIAL_KEY_PREFIXES). */
export const OFFICIAL_KEY_PREFIXES = ['AQ.', 'AIza'] as const;

export const GATEWAY_ENV = 'PARTROUTE_AI_GATEWAY_KEY';
export const DEFAULT_ENV: Record<Provider, string> = {
  openai: 'OPENAI_API_KEY',
  openai_compatible: GATEWAY_ENV,
  gemini: 'GEMINI_API_KEY',
  gemini_openai_compatible: 'GEMINI_API_KEY',
};
/** Shown (as a placeholder, never as a value) where a stored key is kept. */
export const KEY_MASK = '••••••••••••';

/** GPT (the default family, gpt-6-astra) on the Responses protocol, native Gemini, and Gemini over Chat Completions
 * with key-based routing (official Google
 * keys to Google, other keys to the server's gateway). The protocol stays a choice in the form. */
export const PRESETS: Preset[] = [
  {
    id: 'gpt',
    form: {
      label: 'GPT 6 Astra',
      provider: 'openai',
      model_id: 'gpt-6-astra',
      base_url: '',
      env_name: 'OPENAI_API_KEY',
      default_for: [],
    },
  },
  {
    id: 'gemini',
    form: {
      label: 'Gemini',
      provider: 'gemini',
      model_id: 'gemini-2.5-pro',
      base_url: '',
      env_name: 'GEMINI_API_KEY',
      default_for: [],
    },
  },
  {
    id: 'gemini_openai',
    form: {
      label: 'Gemini — OpenAI-compatible',
      provider: GEMINI_ROUTED,
      model_id: 'gemini-3.8-flash',
      base_url: GEMINI_OPENAI_BASE_URL,
      env_name: 'GEMINI_API_KEY',
      default_for: [],
    },
  },
];

const ENV_RE = /^[A-Z][A-Z0-9_]{1,80}$/;
const MASK_CHARS = /^[•●*·…xX]+$/;

export function presetForm(id: Preset['id'], isFirst: boolean): ModelConfigForm {
  const p = PRESETS.find((x) => x.id === id)!;
  return {
    ...p.form,
    default_for: [...p.form.default_for],
    credential_source: 'env',
    api_key: '',
    key_action: 'keep',
    stored_direct: false,
    is_default: isFirst,
    enabled: true,
  };
}

function sourceOf(m: ModelConfig): CredentialSource {
  return m.credential_source ?? 'env';
}

export function formFromConfig(m: ModelConfig): ModelConfigForm {
  const source = sourceOf(m);
  return {
    label: m.label,
    provider: m.provider,
    model_id: m.model_id,
    // The routed kind's address is fixed (the server always stores this exact value); a compatible one shows its own.
    base_url: m.provider === GEMINI_ROUTED ? GEMINI_OPENAI_BASE_URL : m.provider === COMPATIBLE ? m.base_url || OPENAI_BASE_URL : m.base_url ?? '',
    credential_source: source,
    env_name: (m.secret_ref ?? '').replace(/^env:/, '') || (source === 'env' ? '' : DEFAULT_ENV[m.provider]),
    api_key: '',
    key_action: 'keep',
    stored_direct: source === 'direct' && (m.credential_status ?? 'active') === 'active',
    default_for: [...(m.default_for ?? [])],
    is_default: m.is_default,
    enabled: m.enabled,
  };
}

/** Accept "env:NAME" pasted as well as NAME; never anything that looks like a key value. */
export function normalizeEnvName(raw: string): string {
  return raw.trim().replace(/^env:/i, '').toUpperCase();
}

/** A direct key is needed: a new direct config, a switch to direct, a replacement, or no stored key to keep. */
export function needsKey(f: ModelConfigForm): boolean {
  return f.credential_source === 'direct' && (f.key_action === 'replace' || (!f.stored_direct && f.key_action !== 'clear'));
}

/** The masked placeholder (or any run of mask characters) is never a key. */
export function looksMasked(key: string): boolean {
  const k = key.trim();
  return MASK_CHARS.test(k) || k.includes('•') || k.includes('●') || k.includes('…') || k.includes('***');
}

export function validateForm(f: ModelConfigForm): FormErrors {
  const e: FormErrors = {};
  if (!f.label.trim()) e.label = 'required';
  if (!f.model_id.trim()) e.model_id = 'required';
  if (f.credential_source === 'env' && f.key_action !== 'clear') {
    const env = normalizeEnvName(f.env_name);
    if (!env) e.env_name = 'required';
    else if (!ENV_RE.test(env)) e.env_name = 'invalid_env';
  }
  if (needsKey(f)) {
    const key = f.api_key.trim();
    if (!key) e.api_key = 'required';
    else if (looksMasked(key)) e.api_key = 'masked';
    else if (key.length < 8 || key.length > 1000 || /\s/.test(key)) e.api_key = 'invalid_key';
  }
  const url = f.base_url.trim();
  if (f.provider === GEMINI_ROUTED) {
    // Always filled (read-only in the dialog); the server refuses any other address for this kind.
    if (url !== GEMINI_OPENAI_BASE_URL) e.base_url = 'invalid_url';
  } else if (f.provider === COMPATIBLE && !url) e.base_url = 'required';
  else if (url && !/^https?:\/\/[^\s/]+/i.test(url)) e.base_url = 'invalid_url';
  return e;
}

/** Switch the protocol (new configurations only). The routed and the compatible kind fill their fixed address; leaving
 * one clears that address (other kinds take their own URL or none). A custom key variable name is kept; only the
 * provider's usual one is swapped. */
export function withProvider(f: ModelConfigForm, p: Provider): ModelConfigForm {
  const fixed = [GEMINI_OPENAI_BASE_URL, OPENAI_BASE_URL].includes(f.base_url.trim());
  const base_url = p === GEMINI_ROUTED ? GEMINI_OPENAI_BASE_URL : p === COMPATIBLE ? OPENAI_BASE_URL : fixed ? '' : f.base_url;
  return {
    ...f,
    provider: p,
    base_url,
    env_name: Object.values(DEFAULT_ENV).includes(f.env_name) ? DEFAULT_ENV[p] : f.env_name,
  };
}

/** Display-only preview of where a typed direct key of the routed kind will go; null for any other kind, an env
 * reference, a kept / cleared key, or no usable typed key yet. The server classifies the key itself. */
export function keyRoutePreview(f: ModelConfigForm): KeyRoute | null {
  if (f.provider !== GEMINI_ROUTED || f.credential_source !== 'direct' || !needsKey(f)) return null;
  const key = f.api_key.trim();
  if (!key || looksMasked(key)) return null;
  return OFFICIAL_KEY_PREFIXES.some((prefix) => key.startsWith(prefix)) ? 'official' : 'gateway';
}

/** A new compatible configuration always stores OpenAI's standard address (the field is read-only). */
export function toCreate(f: ModelConfigForm): ModelConfigCreate {
  const base = {
    label: f.label.trim(),
    provider: f.provider,
    model_id: f.model_id.trim(),
    base_url: f.provider === COMPATIBLE ? OPENAI_BASE_URL : f.base_url.trim() || null,
    default_for: [...f.default_for],
    is_default: f.is_default,
    enabled: f.enabled,
  };
  return f.credential_source === 'direct'
    ? { ...base, credential: { api_key: f.api_key.trim() } }
    : { ...base, secret_ref: `env:${normalizeEnvName(f.env_name)}` };
}

/** Only the fields that changed (the server audits exactly what was sent; a key only on explicit replace). */
export function toPatch(f: ModelConfigForm, before: ModelConfig): ModelConfigPatch {
  const next = toCreate(f);
  const out: ModelConfigPatch = {};
  if (next.label !== before.label) out.label = next.label;
  if (next.model_id !== before.model_id) out.model_id = next.model_id;
  // the form's address, not toCreate's: an existing compatible configuration keeps the one it has
  const base_url = f.base_url.trim() || null;
  if (base_url !== (before.base_url ?? null)) out.base_url = base_url;
  const wasSource = sourceOf(before);
  if (f.key_action === 'clear') {
    if ((before.credential_status ?? 'active') === 'active') out.credential = { clear: true };
  } else if (f.credential_source === 'env') {
    if (wasSource !== 'env' || next.secret_ref !== before.secret_ref) out.secret_ref = next.secret_ref;
  } else if (needsKey(f)) {
    out.credential = { api_key: f.api_key.trim() };
  }
  if ([...(before.default_for ?? [])].sort().join(',') !== [...f.default_for].sort().join(',')) out.default_for = [...f.default_for];
  if (next.is_default !== before.is_default) out.is_default = next.is_default;
  if (next.enabled !== before.enabled) out.enabled = next.enabled;
  return out;
}

/** The "fetch models" request, or null while the form has no usable key yet: the named variable, the typed key
 * (sent once for this call only, like on save) or, when editing, the saved key of `config`. */
export function toListRequest(f: ModelConfigForm, config?: ModelConfig): ModelListRequest | null {
  const base = { provider: f.provider, base_url: f.base_url.trim() || null };
  if (f.key_action === 'clear') return null;
  if (f.credential_source === 'env') {
    const env = normalizeEnvName(f.env_name);
    return ENV_RE.test(env) ? { ...base, credential: { env_name: env } } : null;
  }
  if (needsKey(f)) {
    const key = f.api_key.trim();
    return key.length >= 8 && key.length <= 1000 && !/\s/.test(key) && !looksMasked(key) ? { ...base, credential: { api_key: key } } : null;
  }
  return config && f.stored_direct ? { ...base, config_id: config.id, credential: { keep: true } } : null;
}

/** Credential versions that were replaced but still serve operations frozen with them (revocable). */
export function revocableOld(m: ModelConfig): number[] {
  return (m.credential_versions ?? []).filter((v) => v.status === 'replaced').map((v) => v.version);
}
