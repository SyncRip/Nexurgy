type Task = (signal: AbortSignal) => Promise<void>;

/**
 * At most one task in flight. `request()` asks for `load`: while a task runs it
 * becomes a single follow-up after it settles, never an abort + resend (the
 * server would keep running the aborted one). `run(task)` sends a one-off task
 * only when idle. `dispose()` aborts the task in flight and drops the follow-up.
 * Tasks report their own errors.
 */
export function singleFlight(load: Task) {
  let current: AbortController | null = null;
  let again = false;
  let closed = false;
  const start = (task: Task) => {
    const ctrl = (current = new AbortController());
    if (task === load) { again = false; flight.startedAt = Date.now(); }
    const settle = () => {
      if (current !== ctrl) return;
      current = null;
      if (again && !closed) start(load);
    };
    task(ctrl.signal).then(settle, settle);
  };
  const flight = {
    /** When `load` last started (epoch ms). */
    startedAt: -Infinity,
    request() { if (closed) return; if (current) again = true; else start(load); },
    run(task: Task) { if (closed || current) return false; start(task); return true; },
    dispose() { closed = true; current?.abort(); },
  };
  return flight;
}
