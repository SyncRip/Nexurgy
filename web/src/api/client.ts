// Fetch wrapper for the Nexurgy API (design.md §6).
//
// - Base URL: VITE_API_BASE (default http://localhost:8000) + /api/v1.
// - Bearer token from a provider set by AuthProvider (the client never touches
//   localStorage itself, which keeps it testable in node).
// - Every failure becomes an ApiError {status, code, message, details}. The
//   backend's error body is {"error": {"code", "message", "details"}}; a fetch
//   that never reaches the server becomes code "network" with status 0.
// - A 401 on an authenticated request emits a global "unauthorized" event so
//   the AuthProvider can sign the user out; a `feature_disabled` refusal emits
//   one so the deployment switches are read again (api/capabilities).
// - Retry-After (AC06): a 503 / 429 that names one closes a shared gate — no
//   GET (every read and poll) reaches the server before that time; a GET that
//   got one is sent again after it, at most RETRY_ATTEMPTS attempts in all,
//   while its caller has not aborted. Other methods are never resent. A caller's signal (it may combine its own
//   total timeout, AbortSignal.any) ends a Retry-After wait and a request in flight with its reason (AC39).

import { noteServerNow } from './serverClock';

export const DEFAULT_API_ORIGIN = 'http://localhost:8000';

function readEnvBase(): string | undefined {
  try {
    return (import.meta as ImportMeta & { env?: Record<string, string | undefined> }).env?.VITE_API_BASE;
  } catch {
    return undefined;
  }
}

/** Origin of the API server without a trailing slash, e.g. http://localhost:8000. */
export const API_ORIGIN = (readEnvBase() || DEFAULT_API_ORIGIN).replace(/\/+$/, '');
/** Prefix for every versioned endpoint. */
export const API_BASE = `${API_ORIGIN}/api/v1`;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }

  /** True when the endpoint (or the resource) does not exist on this server. */
  get isNotFound(): boolean {
    return this.status === 404 || this.status === 405;
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
}

export function isAbortError(e: unknown): boolean {
  return typeof e === 'object' && e !== null && (e as { name?: string }).name === 'AbortError';
}

/** Code used when the backend gives no structured error body. */
export function fallbackCode(status: number): string {
  if (status === 401) return 'unauthorized';
  if (status === 403) return 'forbidden';
  if (status === 404) return 'not_found';
  if (status === 405) return 'method_not_allowed';
  if (status === 409) return 'conflict';
  if (status === 413) return 'file_too_large';
  if (status === 422) return 'validation_error';
  if (status >= 500) return 'server_error';
  return 'http_error';
}

/** Build an ApiError from a status and an already-read body (text). Pure, unit-tested. */
export function parseErrorBody(status: number, bodyText: string, statusText = ''): ApiError {
  let parsed: unknown = undefined;
  if (bodyText) {
    try {
      parsed = JSON.parse(bodyText);
    } catch {
      parsed = undefined;
    }
  }
  const err = (parsed as { error?: unknown } | undefined)?.error;
  if (err && typeof err === 'object') {
    const e = err as { code?: unknown; message?: unknown; details?: unknown };
    const code = typeof e.code === 'string' && e.code ? e.code : fallbackCode(status);
    const message = typeof e.message === 'string' ? e.message : statusText || code;
    const details = e.details && typeof e.details === 'object' ? (e.details as Record<string, unknown>) : {};
    return new ApiError(status, code, message, details);
  }
  // FastAPI's default {"detail": "..."} shape, just in case a route bypasses the handlers.
  const detail = (parsed as { detail?: unknown } | undefined)?.detail;
  const message = typeof detail === 'string' ? detail : statusText || (bodyText && bodyText.length < 300 ? bodyText : '') || `HTTP ${status}`;
  return new ApiError(status, fallbackCode(status), message, detail && typeof detail !== 'string' ? { detail } : {});
}

// ─── auth plumbing ─────────────────────────────────────────────────────────

type TokenProvider = () => string | null;
let tokenProvider: TokenProvider = () => null;

export function setTokenProvider(fn: TokenProvider): void {
  tokenProvider = fn;
}

type Listener = (err: ApiError) => void;
const unauthorizedListeners = new Set<Listener>();

/** Subscribe to 401 responses on authenticated requests. Returns an unsubscribe function. */
export function onUnauthorized(fn: Listener): () => void {
  unauthorizedListeners.add(fn);
  return () => unauthorizedListeners.delete(fn);
}

const featureDisabledListeners = new Set<Listener>();

/** Subscribe to `feature_disabled` refusals (any feature): a deployment switch was turned off after the page read the
 * switches. Returns an unsubscribe function. */
export function onFeatureDisabled(fn: Listener): () => void {
  featureDisabledListeners.add(fn);
  return () => featureDisabledListeners.delete(fn);
}

// ─── Retry-After ───────────────────────────────────────────────────────────

/** Attempts of one GET while the server answers 503 / 429 with a Retry-After (the first one included). */
const RETRY_ATTEMPTS = 3;
const MAX_RETRY_AFTER_MS = 60_000;
/** No GET is sent before this time (ms since the epoch): the latest Retry-After the server gave. */
let notBefore = 0;

/** The wait a Retry-After header asks for (ms; seconds or an HTTP date), capped at a minute; null without one. */
function retryAfterMs(header: string | null): number | null {
  if (!header) return null;
  const seconds = Number(header);
  const ms = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(header) - Date.now();
  return Number.isFinite(ms) ? Math.min(Math.max(ms, 0), MAX_RETRY_AFTER_MS) : null;
}

/** The response's Retry-After (a 503 / 429), recorded in the gate; null when it asks for none. */
function noteRetryAfter(res: Response): number | null {
  const ms = res.status === 503 || res.status === 429 ? retryAfterMs(res.headers.get('Retry-After')) : null;
  if (ms !== null) notBefore = Math.max(notBefore, Date.now() + ms);
  return ms;
}

/** Resolves once the gate is open (rejects with the caller's abort). */
function gateOpen(signal?: AbortSignal): Promise<void> {
  const wait = notBefore - Date.now();
  return wait > 0 ? pause(wait, signal) : Promise.resolve();
}

function pause(ms: number, signal?: AbortSignal): Promise<void> {
  const aborted = () => signal?.reason ?? new DOMException('The request was aborted', 'AbortError');
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(aborted());
    const onAbort = () => {
      clearTimeout(timer);
      reject(aborted());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

// ─── request ───────────────────────────────────────────────────────────────

export type QueryValue = string | number | boolean | null | undefined;
export type Query = Record<string, QueryValue>;

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  query?: Query;
  /** JSON body. */
  body?: unknown;
  /** Multipart body (uploads). Takes precedence over `body`. */
  form?: FormData;
  signal?: AbortSignal;
  /** Path is relative to the API origin instead of /api/v1 (e.g. /healthz). */
  root?: boolean;
  /** Do not send the bearer token. */
  anonymous?: boolean;
  /** Do not emit the global unauthorized event on 401 (login form). */
  quiet401?: boolean;
  /** Response handling. Default: JSON (undefined for 204). */
  as?: 'json' | 'blob' | 'response';
}

export function buildUrl(path: string, query?: Query, root = false): string {
  const base = root ? API_ORIGIN : API_BASE;
  const p = path.startsWith('/') ? path : `/${path}`;
  const qs = new URLSearchParams();
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v === undefined || v === null || v === '') continue;
      qs.append(k, String(v));
    }
  }
  const s = qs.toString();
  return `${base}${p}${s ? `?${s}` : ''}`;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = opts.method ?? (opts.body !== undefined || opts.form ? 'POST' : 'GET');
  const headers: Record<string, string> = { Accept: 'application/json' };
  const token = opts.anonymous ? null : tokenProvider();
  if (token) headers.Authorization = `Bearer ${token}`;
  let body: BodyInit | undefined;
  if (opts.form) {
    body = opts.form; // the browser sets the multipart boundary
  } else if (opts.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(opts.body);
  }

  const url = buildUrl(path, opts.query, opts.root);
  const read = method === 'GET';  // only a read waits at the gate and is sent again
  let res: Response;
  for (let attempt = 1; ; attempt++) {
    if (read) await gateOpen(opts.signal);
    try {
      res = await fetch(url, { method, headers, body, signal: opts.signal });
    } catch (e) {
      // A caller's (combined) signal ends the request with its own reason — e.g. a total timeout — never as "network".
      if (opts.signal?.aborted) throw opts.signal.reason ?? e;
      if (isAbortError(e)) throw e;
      throw new ApiError(0, 'network', e instanceof Error ? e.message : 'network request failed');
    }
    if (noteRetryAfter(res) === null || !read || attempt >= RETRY_ATTEMPTS) break;
  }
  const receivedAt = Date.now();

  if (!res.ok) {
    let text = '';
    try {
      text = await res.text();
    } catch {
      text = '';
    }
    const err = parseErrorBody(res.status, text, res.statusText);
    if (res.status === 401 && token && !opts.quiet401) unauthorizedListeners.forEach((fn) => fn(err));
    if (err.code === 'feature_disabled') featureDisabledListeners.forEach((fn) => fn(err));
    throw err;
  }

  if (opts.as === 'response') return res as unknown as T;
  if (opts.as === 'blob') return (await res.blob()) as unknown as T;
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (!text) return undefined as T;
  let parsed: T;
  try {
    parsed = JSON.parse(text) as T;
  } catch {
    throw new ApiError(res.status, 'bad_response', 'the server returned a response that is not JSON');
  }
  noteServerNow((parsed as { server_now?: unknown } | null)?.server_now, receivedAt);  // RC10-A02: the clock offset
  return parsed;
}

/** GET a server-sent event stream, read with fetch (EventSource cannot send the bearer token). It waits at the
 * Retry-After gate like every read, and a refusal's Retry-After closes the gate; null once the caller aborted, an
 * ApiError when the stream cannot be opened. */
export async function openStream(url: string, signal?: AbortSignal): Promise<Response | null> {
  const headers: Record<string, string> = { Accept: 'text/event-stream' };
  const token = tokenProvider();
  if (token) headers.Authorization = `Bearer ${token}`;
  let res: Response;
  try {
    await gateOpen(signal);
    res = await fetch(url, { headers, signal });
  } catch (e) {
    if (isAbortError(e)) return null;
    throw new ApiError(0, 'network', e instanceof Error ? e.message : 'network request failed');
  }
  if (!res.ok) {
    noteRetryAfter(res);
    throw parseErrorBody(res.status, await res.text().catch(() => ''), res.statusText);
  }
  return res;
}

/** Multipart helper: skips undefined / null / empty-string fields. */
export function toFormData(fields: Record<string, string | Blob | null | undefined>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) {
    if (v === undefined || v === null || v === '') continue;
    if (typeof v !== 'string' && typeof File !== 'undefined' && v instanceof File) fd.append(k, v, v.name);
    else fd.append(k, v);
  }
  return fd;
}

/** Current bearer token (for streaming helpers that call fetch themselves). */
export function currentToken(): string | null {
  return tokenProvider();
}
