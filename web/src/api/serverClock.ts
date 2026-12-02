// RC10-A02: the server's clock as this client sees it. Any JSON response that carries `server_now` (api/client samples
// every one) gives one sample `server_now − received`; each sample is short of the true offset by that
// response's own delay, so the largest recent sample is the estimate. Durations of server events are measured against
// serverNow(), never against the client's own clock.

const SAMPLES = 8;
let samples: number[] = [];

/** One response's `server_now` (anything else is ignored), received at `receivedAt` (client ms). */
export function noteServerNow(value: unknown, receivedAt = Date.now()): void {
  if (typeof value !== 'string') return;
  const at = Date.parse(value);
  if (Number.isNaN(at)) return;
  samples = [...samples.slice(1 - SAMPLES), at - receivedAt];
}

export function clockOffsetMs(): number {
  return samples.length ? Math.max(...samples) : 0;
}

/** The server's time now (client ms + offset). */
export function serverNow(): number {
  return Date.now() + clockOffsetMs();
}

/** Tests: forget every sample. */
export function resetServerClock(): void {
  samples = [];
}
