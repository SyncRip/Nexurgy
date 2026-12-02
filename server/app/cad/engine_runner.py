"""CAD tool worker supervisor: one attempt = one fresh job folder + one worker process group (cad_engines/README.md).

:func:`run` writes ``request.json`` into a new folder under ``engine_job_root``, starts the tool's worker as its own
session (stdin closed, stdout/stderr to capped files, the minimal :func:`tool_registry.worker_env`) and polls every
0.1 s: the caller's ``interrupt()`` (cancelled / superseded), the wall clock and the resident memory of the whole
process group. Any of them kills the group (grandchildren included) and the attempt ends without reading anything
the worker wrote. A worker that exited on its own is trusted only after ``result.json`` echoes this job and every
artifact re-hashes to its declared SHA-256. The job folder is removed in every case. No database, no kernel lock
(the work runs in another process); thread-safe.

Modes (protocol 3, cad_engines/README.md §2a): ``mode`` None sends today's create / edit request unchanged; ``heal``,
``diagnose`` and ``inspect`` add their own fields (``labels``, ``focus``, ``entities``, ``renders``) and default to no
part outputs for diagnose / inspect and to their own timeouts (``diagnose_timeout_s``, ``inspect_timeout_s``; heal:
``engine_job_timeout_s``). The worker's mode section comes back on the attempt (:attr:`Attempt.heal`, ``findings``,
``inspect``), checked again with ``protocol.validate_result``; inspect render PNGs are re-hashed like any artifact
(:attr:`Attempt.renders`). Which tool runs a mode is the worker's rule (``protocol.MODE_TOOLS``), not the runner's.

Every job holds one of the process-wide worker slots (``engine_max_parallel_jobs``) while its process lives: race
members, single-member ``ocp`` builds and heal / diagnose / inspect jobs share that one bound (native OCP kernel design
§6.1; a modify request's edits are H3 heal jobs). :func:`race` runs one plan on several tools at once: one
:func:`run` per member in its own thread, all inside one window. It returns every attempt;
choosing among them is the caller's review. Holding a slot, a job's memory gate (:func:`_admit`, AC08) measures the
host's total and available memory and the other engine jobs of this process and records them (``memory``): a job
starts only while the host keeps a reserve for the API, the database and the web server (``engine_memory_reserve_ratio``)
plus the job's need available, less what the jobs already admitted are still due to take (the reading lags their
start); else it waits within its own time while other jobs of this process run, or is refused at once
(``resource_capacity``) when none does. The job's own memory cap ``engine_job_memory_mb`` (the RSS that kills it) never
reaches into that reserve.

Per-op STEP records (``steps``: op ids of the plan): the worker writes each named op's body before and after it and its
tool solids as BREP files (protocol STEP); the runner re-hashes them like artifacts and keeps them on the attempt
(:attr:`Attempt.steps`), also for a failed job (the ops it committed). A step whose files do not re-hash is dropped.

Hardening (``.trellis/spec/backend/long-cad-timeouts.md``, "Worker files, limits and orphans"): every file the worker
wrote is read through the job folder's own descriptor without following a link, as a regular file within a size cap
(``engine_result_max_bytes`` for ``result.json``, ``engine_artifact_max_mb`` per artifact / prefix / render / per-op
record, ``engine_attempt_artifacts_max_mb`` per attempt); the logs are sized and tailed through the supervisor's own open
descriptors; ``RLIMIT_FSIZE`` (the artifact cap) and ``RLIMIT_CORE`` 0 are set on the worker after its start where the
platform allows it. An owner record beside each job folder lets :func:`sweep_orphans` (run once when an API or worker
process starts) remove what a dead supervisor left, and kill its worker group only when that process is provably the
recorded one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import get_settings
from . import tool_registry

try:
    import resource
except ImportError:  # Windows: no rlimits
    resource = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

POLL_S = 0.1
LOG_LIMIT_BYTES = 8 << 20  # per stream; a worker that writes more is killed (crashed, output_limit)
INTERRUPTS = ("cancelled", "superseded")
_JOB_NAMES = ("request.json", "result.json", "result.json.tmp", "stdout.log", "stderr.log", "model.brep", "model.step",
              "prefix.brep")  # what the runner and the worker write into a job folder
_JOB_PREFIXES = ("input.", "tool.", "render-", "step-", ".")  # the input part, a boolean focus tool, inspect renders,
# per-op STEP records
OWNER_SCHEMA = "engine-job-owner/1"
OWNER_SUFFIX = ".owner.json"  # <root>/<job folder name>.owner.json, beside the folder (the worker writes inside it)
NO_RECORD_AGE_S = 24 * 3600  # a job folder without an owner record is removed once older than this
_JOB_DIR = re.compile(r"engine-[0-9a-f]{12}-[a-z0-9_]{8}")  # the names run() makes (mkdtemp's 8 random characters)
_OWNER_MAX_BYTES = 64 << 10


class _Refused(Exception):
    """A worker-written file that is not read: ``why`` is ``unsafe`` (a link, FIFO, directory, device, a name that is
    not a plain file name) or ``too_large`` (over its cap)."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


@dataclass
class Attempt:
    """One worker attempt. ``artifacts`` (format -> bytes) and ``renders`` (inspect view -> PNG bytes) are filled
    only when ``status`` is ``ok``; ``prefix`` (the BREP of the part before a failing op, re-hashed like an artifact)
    only when the worker failed with one; ``steps`` (op id -> {"before", "after", "tools"}: BREP bytes, before / tools
    None when the worker wrote none) for the requested ops the worker committed."""

    id: str
    tool: str
    kind: str  # create (no input) | edit (the exact input part) | heal | diagnose | inspect (the request's mode)
    started_at: str
    status: str = "ok"  # ok | failed | cancelled | superseded | timeout | crashed
    error: dict[str, Any] | None = None  # {category, message, op, code?, details?, detail?, stderr?}
    result: dict[str, Any] | None = None  # parsed result.json of a worker that exited on its own
    artifacts: dict[str, bytes] = field(default_factory=dict)
    runtime: dict[str, Any] | None = None
    input_sha256: str | None = None
    output: dict[str, str] = field(default_factory=dict)  # {"brep_sha256": ..., "step_sha256": ...}
    ms: int = 0
    peak_rss_mb: float = 0.0
    pid: int | None = None
    prefix: bytes | None = None
    waited_s: float | None = None  # seconds it waited for a worker slot (None: stopped before it waited)
    memory: dict[str, Any] | None = None  # its memory gate (_admit): required_mb, available_mb, total_mb, reserve_mb, ...
    finished_at: str | None = None  # race member only: when it ended (recorded, never used to choose)
    renders: dict[str, bytes] = field(default_factory=dict)  # inspect: view -> PNG of inspect.renders, re-hashed
    steps: dict[str, dict[str, bytes | None]] = field(default_factory=dict)  # per-op STEP records, re-hashed

    @property
    def heal(self) -> dict[str, Any] | None:
        """A heal job's report (protocol HEAL), also on a failed job (a rejection says why); None outside heal."""
        return (self.result or {}).get("heal")

    @property
    def findings(self) -> list[dict[str, Any]] | None:
        """A diagnose job's FINDINGs (every one, unbounded); None outside diagnose."""
        return (self.result or {}).get("findings")

    @property
    def inspect(self) -> dict[str, Any] | None:
        """An inspect job's section (summary, descriptors, sections, renders with sha256); None outside inspect."""
        return (self.result or {}).get("inspect")

    def fail(self, status: str, category: str, message: str, **extra: Any) -> Attempt:
        self.status, self.artifacts, self.output, self.renders = status, {}, {}, {}
        self.error = {"category": category, "message": message, "op": extra.pop("op", None), **extra}
        return self

    def record(self) -> dict[str, Any]:
        """The JSON AttemptRecord (README §5; a job that waited for a slot adds ``waited_s`` and ``finished_at``, set
        for a race member, and its memory gate ``memory``); artifact / prefix bytes and the full result stay out."""
        rec = {k: getattr(self, k) for k in ("id", "tool", "kind", "status", "error", "runtime", "input_sha256",
                                             "output", "started_at", "ms", "peak_rss_mb", "pid")}
        rec = rec if self.memory is None else {**rec, "memory": self.memory}
        return rec if self.waited_s is None else {**rec, "waited_s": self.waited_s, "finished_at": self.finished_at}


def run(tool: str, ops: list[dict[str, Any]], *, input: tuple[str, bytes] | None = None,
        outputs: Sequence[str] | None = None, timeout_s: float | None = None, memory_mb: float | None = None,
        interrupt: Callable[[], str | None] | None = None, prepare: str | None = None,
        files: Mapping[str, str | os.PathLike[str]] | None = None, mode: str | None = None,
        labels: list[dict[str, Any]] | None = None, focus: dict[str, Any] | None = None,
        entities: dict[str, list[int]] | None = None, renders: Sequence[str] | None = None,
        steps: Sequence[str] | None = None, input_kind: str = "solid") -> Attempt:
    """Run ``ops`` on ``tool`` in a fresh worker process and return the attempt.

    ``input`` is the exact part ``(format, bytes)`` an edit starts from (None: create); ``prepare`` its
    ``input.prepare`` (``"base"``: an imported base the worker fuses / fixes first, ``engine_plan.Plan.prepare``);
    ``input_kind`` its ``input.body_kind`` (``"surface"``: the part is a surface revision, read as it is; sent only for
    a surface, so a solid's request is unchanged).
    ``files`` (job file name -> local file, ``Plan.files``: a text op's font) are linked into the job folder, which
    stays the worker's only input; the worker checks each file's SHA-256 the op states. ``interrupt`` is called about
    every 0.1 s (keep it cheap): ``"cancelled"`` / ``"superseded"`` kills the worker and ends the attempt so.
    The job first waits for one of the process-wide worker slots (module doc), polling ``interrupt``; the wait counts
    against ``timeout_s`` (not against ``ms``) and is recorded (``waited_s``); no slot before the timeout is ``timeout``
    without a process, category ``environment_unavailable`` (``slot_wait``: the host is busy, not the tool).

    ``mode`` (None: create / edit by ``input``, the request as before) is sent with the fields given for it:
    ``labels`` (heal / diagnose: the input's face LABELs in MapShapes order), ``focus`` (diagnose: ``{op, kind,
    tool}`` with ``tool`` the boolean's other argument as ``(format, bytes)`` or None; written as ``tool.<format>``),
    ``entities`` and ``renders`` (inspect). ``outputs`` None: ``brep`` and ``step``, none for diagnose / inspect.
    ``timeout_s`` None: the mode's (module doc). ``steps``: op ids of ``ops`` whose per-op STEP records the worker
    writes (module doc)."""
    from cad_engines.protocol import PROTOCOL  # cad_engines ships beside app/; imported on use, like the workers

    for name in files or {}:
        if Path(name).name != name or name in _JOB_NAMES or name.startswith(_JOB_PREFIXES):
            raise ValueError(f"job file name {name!r} must be a plain file name the job folder does not use")
    settings = get_settings()
    if outputs is None:
        outputs = () if mode in ("diagnose", "inspect") else ("brep", "step")
    if timeout_s is None:
        timeout_s = {"diagnose": settings.diagnose_timeout_s,
                     "inspect": settings.inspect_timeout_s}.get(mode, settings.engine_job_timeout_s)
    memory_mb = settings.engine_job_memory_mb if memory_mb is None else memory_mb
    attempt = _attempt(tool, input, mode)
    argv = tool_registry.command(tool)
    reason = interrupt() if interrupt else None
    if reason:  # stopped before launch: no worker is started
        return attempt.fail(_interrupted(reason), _interrupted(reason), f"attempt {reason} before launch")
    root = Path(settings.engine_job_root or tempfile.gettempdir())
    root.mkdir(parents=True, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix=f"engine-{attempt.id[:12]}-", dir=root))
    started = time.monotonic()
    held, admitted = None, False  # the worker slots one of which this job holds; whether the memory gate counted it in
    owner, record = job.with_name(job.name + OWNER_SUFFIX), _owner_record(job.name)
    job_fd: int | None = None
    logs: list[Any] = []  # the supervisor's own stdout / stderr file objects, open until the job ends
    try:
        _write_owner(owner, record)
        job_fd = os.open(job, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        if (held := _hold_slot(attempt, started + timeout_s, interrupt)) is None or \
                not (admitted := _admit(attempt, settings.engine_admission_memory_mb, memory_mb, started + timeout_s,
                                        interrupt)):
            return attempt
        if (room := attempt.memory.get("cap_mb")) is not None:
            memory_mb = min(memory_mb, room)  # AC08: a job's RSS cap never reaches into the reserve
        req = {"protocol": PROTOCOL, "job_id": attempt.id, "tool": tool, "ops": ops, "input": None,
               "outputs": list(outputs)}
        if input is not None:
            req["input"] = {**_job_ref(job, "input", input), **({"prepare": prepare} if prepare else {}),
                            **({"body_kind": input_kind} if input_kind != "solid" else {})}
        if focus is not None and focus.get("tool") is not None:
            focus = {**focus, "tool": _job_ref(job, "tool", focus["tool"])}
        req |= {k: v for k, v in (("mode", mode), ("labels", labels), ("focus", focus), ("entities", entities),
                                  ("renders", None if renders is None else list(renders)),
                                  ("steps", list(steps) if steps else None)) if v is not None}
        for name, src in (files or {}).items():  # a link, not a copy: a CJK font collection is tens of MB
            os.symlink(os.path.abspath(src), job / name)
        (job / "request.json").write_text(json.dumps(req))
        # opened here, before the worker exists, and kept open: sizes and the stderr tail come from these descriptors,
        # never from the paths the worker can delete, rename or replace by a link
        logs = [open(job / "stdout.log", "w+b"), open(job / "stderr.log", "w+b")]  # noqa: SIM115
        try:
            proc = subprocess.Popen([*argv, str(job)], cwd=job, env=tool_registry.worker_env(job),
                                    stdin=subprocess.DEVNULL, stdout=logs[0], stderr=logs[1], start_new_session=True)
        except OSError as e:
            return attempt.fail("failed", "environment_unavailable", f"{argv[0]} cannot be started: {e}")
        attempt.pid = proc.pid
        fsize = settings.engine_artifact_max_mb << 20
        limited = _limit_worker(proc.pid, fsize)  # no preexec_fn: race members start from threads
        _write_owner(owner, {**record, "worker_pid": proc.pid, "worker_start": _proc_start(proc.pid)})
        try:
            killed = _supervise(proc, logs, attempt, started + timeout_s, memory_mb, interrupt)
        finally:  # stragglers of a finished worker, or the whole group when supervision itself raised
            _kill_group(proc.pid)
            if proc.returncode is None:
                _reap(proc, attempt, block=True)
        if killed:
            status, category, message, extra = killed
            attempt.fail(status, category, message, **extra)
        elif proc.returncode < 0:
            sig = -proc.returncode
            name = signal.Signals(sig).name if sig in signal.valid_signals() else str(sig)
            if sig == getattr(signal, "SIGXFSZ", None):
                attempt.fail("crashed", "crashed", "worker wrote a file larger than the file size limit",
                             detail="output_limit")
            else:
                attempt.fail("crashed", "crashed", f"worker killed by signal {name}", detail="signal",
                             stderr=_tail(logs[1]))
        elif limited and _over_file_limit(job_fd, fsize):  # a write the limit cut short (EFBIG: Python ignores SIGXFSZ)
            attempt.fail("crashed", "crashed", "worker wrote a file larger than the file size limit",
                         detail="output_limit")
        else:
            _read_result(_JobFiles(job_fd, settings), req, proc.returncode, attempt, logs[1])
        return attempt
    finally:
        if admitted:
            _leave(attempt.id)
        if held is not None:
            held.release()
        for fh in logs:
            fh.close()
        if job_fd is not None:
            os.close(job_fd)
        shutil.rmtree(job, ignore_errors=True)
        with contextlib.suppress(OSError):
            owner.unlink(missing_ok=True)
        attempt.ms = round((time.monotonic() - started - (attempt.waited_s or 0.0)
                            - ((attempt.memory or {}).get("waited_s") or 0.0)) * 1000)


_SLOTS: threading.BoundedSemaphore | None = None  # worker slots of this process (engine_max_parallel_jobs)
_SLOTS_LOCK = threading.Lock()
#: AC08: the jobs of this process the memory gate counted in whose run has not ended: attempt id -> the MB of its need
#: the host's reading does not show yet (its need less its resident memory). Guarded by _SLOTS_LOCK.
_ADMITTED: dict[str, float] = {}


def _slots() -> threading.BoundedSemaphore:
    """The process-wide worker slots, sized by ``engine_max_parallel_jobs`` on first use."""
    global _SLOTS
    with _SLOTS_LOCK:
        if _SLOTS is None:
            _SLOTS = threading.BoundedSemaphore(get_settings().engine_max_parallel_jobs)
        return _SLOTS


def _hold_slot(attempt: Attempt, deadline: float,
               interrupt: Callable[[], str | None] | None) -> threading.BoundedSemaphore | None:
    """Wait for a worker slot until ``deadline``, polling ``interrupt``: the slots once one is held (the caller releases
    it), else None and the attempt ends as before a launch (stopped, or ``timeout`` with category
    ``environment_unavailable``, ``slot_wait``). The wait is ``waited_s``."""
    pool, began, held, reason = _slots(), time.monotonic(), False, None
    while not held and not (reason := interrupt() if interrupt else None) and (left := deadline - time.monotonic()) > 0:
        held = pool.acquire(timeout=min(POLL_S, left))
    attempt.waited_s = round(time.monotonic() - began, 3)
    if reason:
        attempt.fail(_interrupted(reason), _interrupted(reason), f"attempt {reason} before launch")
    elif not held:
        attempt.fail("timeout", "environment_unavailable", "no worker slot was free before the job's time ran out",
                     detail="slot_wait")
    return pool if held else None


def _admit(attempt: Attempt, need_mb: float | None, memory_mb: float, deadline: float,
           interrupt: Callable[[], str | None] | None) -> bool:
    """The memory gate (AC08). Jobs may use the host's memory less a reserve kept for the API, the database and the web
    server (``engine_memory_reserve_ratio`` of the total, :func:`_host_memory_mb`). A job is counted in and starts once
    the available memory, less what the jobs already counted in are still due to take, is at least ``required_mb``: the
    reserve plus ``need_mb`` (the deployment profile's measured ``engine_admission_memory_mb``; unset: the reserve
    alone). Counted in, a job is due its need — unset: its RSS cap ``memory_mb`` within total less the reserve — until
    it ends, less what of it the reading shows already (:func:`_supervise`): jobs arriving together never share one
    reading. Below that it waits, polling ``interrupt``, while other jobs of this process run (their end frees memory),
    until ``deadline``: ``timeout``, ``environment_unavailable``, ``memory_wait``. With none running nothing here will
    free it: refused at once (``failed``, ``environment_unavailable``, ``resource_capacity``) — a first job too, never
    started below the reserve. Memory it cannot read takes the conservative path, one job at a time (``reason``
    ``memory_unreadable``). Reading the others and counting in are one step under the lock; the caller counts it out
    (:func:`_leave`). Recorded as ``attempt.memory`` {required_mb, available_mb, total_mb, reserve_mb (None:
    unreadable), need_mb (what it is due), others_due_mb (taken off available_mb), waited_s, others_running (at the last
    check), reason?}; ``cap_mb`` (total less the reserve) bounds the job's own RSS cap (:func:`run`)."""
    settings = get_settings()
    began, reason, required, reserve = time.monotonic(), None, None, None
    while True:
        total, free = _host_memory_mb()
        if total is not None:
            reserve = total * settings.engine_memory_reserve_ratio
            required = reserve + (need_mb or 0)
        need = need_mb or (memory_mb if total is None else min(memory_mb, total - reserve))
        with _SLOTS_LOCK:
            others, due = len(_ADMITTED), sum(_ADMITTED.values())
            if admitted := (not others if free is None or required is None else free - due >= required):
                _ADMITTED[attempt.id] = need
        short = not admitted and not others  # known insufficient: no job of this process will free memory
        if admitted or short or (reason := interrupt() if interrupt else None) or deadline - time.monotonic() <= 0:
            break
        time.sleep(min(POLL_S, max(0.0, deadline - time.monotonic())))
    attempt.memory = {"required_mb": _mb(required), "available_mb": _mb(free), "total_mb": _mb(total), "reserve_mb": _mb(reserve),
                      "cap_mb": None if total is None else _mb(total - reserve), "need_mb": _mb(need),
                      "others_due_mb": _mb(due), "waited_s": round(time.monotonic() - began, 3), "others_running": others,
                      **({"reason": "memory_unreadable"} if free is None or required is None else {})}
    if reason:
        attempt.fail(_interrupted(reason), _interrupted(reason), f"attempt {reason} before launch")
    elif short:
        attempt.fail("failed", "environment_unavailable", f"{free:.0f} MB of memory is available and no other engine job "
                     f"runs here to free more; a job needs {required:.0f} MB, {reserve:.0f} MB of it kept for the API, the "
                     "database and the web server (engine_memory_reserve_ratio)", detail="resource_capacity")
    elif not admitted:
        attempt.fail("timeout", "environment_unavailable", f"{others} other engine job(s) ran and the job needs "
                     + (f"{required:.0f} MB with {free:.0f} MB available, {due:.0f} MB of it still due to them"
                        if required is not None and free is not None
                        else "to run alone while the host's memory cannot be read")
                     + "; neither changed before the job's time ran out", detail="memory_wait")
    return admitted


def _mb(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _leave(attempt_id: str) -> None:
    """Count out a job :func:`_admit` counted in (its run ended)."""
    with _SLOTS_LOCK:
        _ADMITTED.pop(attempt_id, None)


def _host_memory_mb() -> tuple[float | None, float | None]:
    """(total, available) memory of this host for a new job (MB): Linux MemTotal / MemAvailable, both bounded by the
    cgroup's limit (v2, else v1; available: the limit less its usage without its reclaimable file cache, the working set
    docker reports); macOS the physical memory and free + inactive + speculative pages (vm_stat); None when it cannot
    be read."""
    try:
        if sys.platform.startswith("linux"):
            info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
            total, free = (int(info[k].split()[0]) / 1024 for k in ("MemTotal", "MemAvailable"))
            for d, limit, usage, cache in (("/sys/fs/cgroup", "memory.max", "memory.current", "inactive_file"),
                                           ("/sys/fs/cgroup/memory", "memory.limit_in_bytes", "memory.usage_in_bytes",
                                            "total_inactive_file")):
                cap = (Path(d) / limit).read_text().strip() if (Path(d) / limit).exists() else "max"
                if cap.isdigit() and int(cap) < 1 << 60:
                    stat = dict(line.split() for line in (Path(d) / "memory.stat").read_text().splitlines())
                    used = int((Path(d) / usage).read_text()) - int(stat.get(cache, 0))
                    return min(total, int(cap) / (1 << 20)), min(free, (int(cap) - used) / (1 << 20))
            return total, free
        if sys.platform == "darwin":
            out = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True, timeout=5).stdout
            page = int(out.split("page size of", 1)[1].split()[0])
            pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in (line.split(":", 1) for line in out.splitlines()[1:]
                                                                         if ":" in line)}
            return (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1 << 20),
                    sum(pages[k] for k in ("Pages free", "Pages inactive", "Pages speculative")) * page / (1 << 20))
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return None, None
    return None, None


def race(tools: Sequence[str], ops: list[dict[str, Any]], *, input: tuple[str, bytes] | None = None,
         prepare: str | None = None, files: Mapping[str, str | os.PathLike[str]] | None = None,
         outputs: Sequence[str] = ("brep", "step"), window_s: float | None = None,
         interrupt: Callable[[str], str | None] | None = None, memory_mb: float | None = None,
         steps: Sequence[str] | None = None) -> list[Attempt]:
    """Run ``ops`` on every tool of ``tools`` at once and return all their attempts, in ``tools`` order, once every
    member ended or the window closed (no early settle). Arguments as :func:`run`, plus:

    ``window_s`` (None: ``race_window_s``; the caller shortens it for a nearer root deadline) starts now. Each member
    is a :func:`run` whose timeout is the rest of the window (``engine_job_timeout_s`` does not apply):
    its slot wait counts against the window, a member with no slot before the window end is ``timeout`` without a
    process (``environment_unavailable``, ``slot_wait``), and one still running at the window end is ``timeout`` and
    its process group is killed. ``interrupt(tool)`` is polled about every 0.1 s from the calling thread (it sees the
    caller's context) for every member not yet ended: ``"cancelled"`` / ``"superseded"`` stops that member for good. Finish times are recorded
    (``finished_at``), never ranked. A member whose :func:`run` raised cancels the others; the first error is raised
    once every member ended."""
    if len(set(tools)) != len(tools):
        raise ValueError(f"race members must be distinct tools, got {list(tools)}")
    settings = get_settings()
    window_s = settings.race_window_s if window_s is None else window_s
    end = time.monotonic() + window_s
    stops: dict[str, str] = {}  # tool -> the interrupt that stopped it (written by the polling thread only)
    done: dict[str, Attempt] = {}
    errors: list[BaseException] = []

    def member(tool: str) -> None:
        try:
            attempt = run(tool, ops, input=input, outputs=outputs, timeout_s=end - time.monotonic(), memory_mb=memory_mb,
                          interrupt=lambda: stops.get(tool), prepare=prepare, files=files, steps=steps)
            attempt.finished_at = datetime.now(UTC).isoformat()
            done[tool] = attempt
        except BaseException as e:  # noqa: BLE001  (re-raised by the calling thread)
            errors.append(e)

    for tool in tools:  # a member already stopped (e.g. disallowed by a pending policy) never launches
        if interrupt and (reason := interrupt(tool)):
            stops[tool] = reason
    threads = {t: threading.Thread(target=member, args=(t,), name=f"engine-race-{t}", daemon=True) for t in tools}
    for th in threads.values():
        th.start()
    try:
        while live := [t for t, th in threads.items() if th.is_alive()]:
            for tool in (t for t in live if t not in stops and t not in done):
                reason = "cancelled" if errors else interrupt(tool) if interrupt else None
                if reason:
                    stops[tool] = reason
            threads[live[0]].join(POLL_S)
    except BaseException:  # the caller's interrupt raised (or the thread was interrupted): no member outlives it
        for tool in tools:
            stops.setdefault(tool, "cancelled")
        raise
    finally:
        for th in threads.values():
            th.join()
    if errors:
        raise errors[0]
    return [done[t] for t in tools]


def _attempt(tool: str, input: tuple[str, bytes] | None, mode: str | None) -> Attempt:
    attempt = Attempt(id=uuid.uuid4().hex, tool=tool, kind=mode or ("create" if input is None else "edit"),
                      started_at=datetime.now(UTC).isoformat())
    if input is not None:
        attempt.input_sha256 = hashlib.sha256(input[1]).hexdigest()
    return attempt


def _job_ref(job: Path, stem: str, part: tuple[str, bytes]) -> dict[str, str]:
    """Write ``part`` ``(format, bytes)`` as ``<stem>.<format>`` into the job folder; its protocol REF."""
    fmt, data = part
    (job / f"{stem}.{fmt}").write_bytes(data)
    return {"path": f"{stem}.{fmt}", "sha256": hashlib.sha256(data).hexdigest(), "format": fmt}


def _supervise(proc: subprocess.Popen, streams: Sequence[Any], attempt: Attempt, deadline: float, memory_mb: float,
               interrupt: Callable[[], str | None] | None) -> tuple[str, str, str, dict[str, str]] | None:
    """Poll until the worker exits (None) or had to be killed: (status, category, message, extra error fields).
    ``streams`` are the supervisor's own open log files (sized by ``fstat``: a deleted or renamed log cannot make the
    poll raise). A poll whose reading fails anyway ends this attempt ``crashed`` / ``supervisor_error``; it never
    raises out of a race member and so never stops the other members."""
    while not _reap(proc, attempt, block=False):
        reason = interrupt() if interrupt else None
        try:
            rss = _group_rss_mb(proc.pid)
            logs = max(os.fstat(fh.fileno()).st_size for fh in streams)
        except (OSError, ValueError) as e:
            _kill_group(proc.pid)
            _reap(proc, attempt, block=True)
            return ("crashed", "crashed", f"the supervisor could not read the worker's state ({type(e).__name__})",
                    {"detail": "supervisor_error"})
        with _SLOTS_LOCK:  # AC08: what the reading shows of its need is no longer due (_admit)
            _ADMITTED[attempt.id] = max(0.0, attempt.memory["need_mb"] - rss)
        attempt.peak_rss_mb = max(attempt.peak_rss_mb, round(rss, 1))
        if reason:
            why = (_interrupted(reason), _interrupted(reason), f"attempt {reason} while the worker ran", {})
        elif time.monotonic() > deadline:
            why = ("timeout", "timeout", "worker exceeded its wall-time limit", {})
        elif rss > memory_mb:
            why = ("crashed", "crashed", f"worker group used {rss:.0f} MB, limit {memory_mb:.0f} MB",
                   {"detail": "memory"})
        elif logs > LOG_LIMIT_BYTES:
            why = ("crashed", "crashed", "worker wrote more than the log limit", {"detail": "output_limit"})
        else:
            time.sleep(POLL_S)
            continue
        _kill_group(proc.pid)
        _reap(proc, attempt, block=True)
        return why
    return None


def _read_result(files: _JobFiles, req: dict[str, Any], code: int, attempt: Attempt, stderr: Any) -> None:
    """Trust a self-exited worker's result.json only when it echoes this job (and its mode), its mode sections are
    well formed and every artifact (inspect: every render) re-hashes. ``result.json`` is read as a regular file of at
    most ``engine_result_max_bytes`` (else ``invalid_result``, ``result_unsafe`` / ``result_too_large``); ``stderr``
    is the supervisor's own stderr file."""
    from cad_engines.protocol import validate_result

    try:
        raw = _open_regular(files.fd, "result.json", files.result_cap)
    except FileNotFoundError:
        attempt.fail("crashed", "crashed", f"worker exited with code {code} without result.json", detail="no_result",
                     stderr=_tail(stderr))
        return
    except _Refused as e:
        attempt.fail("failed", "invalid_result", "result.json is not a regular file" if e.why == "unsafe" else
                     f"result.json is larger than {files.result_cap} bytes (engine_result_max_bytes)",
                     detail=f"result_{e.why}")
        return
    try:
        result = json.loads(raw.decode())
    except (ValueError, UnicodeDecodeError):
        attempt.fail("failed", "invalid_result", "result.json is not valid JSON", stderr=_tail(stderr))
        return
    echo = ("protocol", "job_id", "tool", *(("mode",) if "mode" in req else ()))
    if not isinstance(result, dict) or any(result.get(k) != req[k] for k in echo):
        attempt.fail("failed", "invalid_result", "result.json does not echo this job's protocol, id and tool"
                     + (" and mode" if "mode" in req else ""))
        return
    try:
        validate_result(result)
    except Exception as e:  # noqa: BLE001  (an untrusted section of any shape is the worker's invalid result)
        attempt.fail("failed", "invalid_result", f"result.json mode section: {e}")
        return
    attempt.result, attempt.runtime = result, result.get("runtime")
    attempt.steps = _steps(files, result.get("steps"))
    if not result.get("ok"):
        err = result.get("error") if isinstance(result.get("error"), dict) else {}
        attempt.fail("failed", err.get("category") or "internal", err.get("message") or "worker reported failure",
                     op=err.get("op"), **{k: err[k] for k in ("code", "details") if err.get(k) is not None})
        prefix = result.get("prefix")
        if isinstance(prefix, dict):  # evidence of the failure: kept only when it re-hashes, never fails the attempt
            data = _job_file(files, prefix)
            if data is None:
                attempt.error["prefix_rejected"] = "prefix.brep is not the file result.prefix declares"
            else:
                attempt.prefix, attempt.output = data, {"prefix_brep_sha256": prefix["sha256"]}
        return
    if code != 0:
        attempt.fail("failed", "invalid_result", f"worker reported ok but exited with code {code}")
        return
    arts = result.get("artifacts") if isinstance(result.get("artifacts"), list) else []
    renders = {r["path"]: r for r in (result.get("inspect") or {}).get("renders") or []}  # validated: inspect only
    # an artifact is named by its format, a render PNG by its path
    declared = {a.get("path") if a.get("format") == "png" else a.get("format"): a for a in arts if isinstance(a, dict)}
    want = [*req["outputs"], *renders]
    if len(arts) != len(want) or set(declared) != set(want):
        attempt.fail("failed", "invalid_result", f"artifacts must be exactly {want}")
        return
    artifacts, output, pngs = {}, {}, {}
    for key, art in declared.items():
        files.refused = None
        data, render = _job_file(files, art), renders.get(key)
        if data is None or (render is not None and render.get("sha256") != art["sha256"]):
            attempt.fail("failed", "invalid_result", f"{key} artifact {art.get('path')!r} is not a file in the job "
                                                     "folder matching its declared sha256 / size",
                         **({"detail": f"artifact_{files.refused}"} if files.refused else {}))
            return
        if render is None:
            artifacts[key], output[f"{key}_sha256"] = data, art["sha256"]
        else:
            pngs[render["view"]], output[f"render_{render['view']}_sha256"] = data, art["sha256"]
    attempt.artifacts, attempt.output, attempt.renders = artifacts, output, pngs


def _steps(files: _JobFiles, steps: list[dict[str, Any]] | None) -> dict[str, dict[str, bytes | None]]:
    """The per-op STEP records (validated by ``validate_result``) whose every file re-hashes."""
    out = {}
    for s in steps or []:
        got = {k: None if s[k] is None else _job_file(files, s[k]) for k in ("before", "after", "tools")}
        if all((got[k] is None) == (s[k] is None) for k in got):
            out[s["op"]] = got
    return out


class _JobFiles:
    """Reads of one attempt's worker-written files: the job folder's descriptor, the caps (settings at the read) and
    what the attempt may still read in total; ``refused`` names the last refusal (``unsafe`` / ``too_large``)."""

    def __init__(self, fd: int, settings: Any) -> None:
        self.fd, self.result_cap = fd, settings.engine_result_max_bytes
        self.each, self.left = settings.engine_artifact_max_mb << 20, settings.engine_attempt_artifacts_max_mb << 20
        self.refused: str | None = None


def _job_file(files: _JobFiles, art: dict[str, Any]) -> bytes | None:
    """The bytes of a file the worker declared (``path`` a plain name in the job folder, a regular file read without
    following a link, within the artifact cap and the attempt's total), None unless they re-hash to its ``sha256`` and
    ``bytes``. A refusal is kept in ``files.refused``."""
    name = art.get("path")
    if not isinstance(name, str):
        return None
    try:
        data = _open_regular(files.fd, name, min(files.each, files.left))
    except FileNotFoundError:
        return None
    except _Refused as e:
        files.refused = e.why
        return None
    files.left -= len(data)
    return data if hashlib.sha256(data).hexdigest() == art.get("sha256") and len(data) == art.get("bytes") else None


def _open_regular(dir_fd: int, name: str, cap: int) -> bytes:
    """The bytes of the plain file ``name`` in the folder ``dir_fd``: opened without following a link (the folder's
    own descriptor, so a renamed or replaced folder path redirects nothing) and non-blocking (a FIFO never hangs),
    refused unless it is a regular file of at most ``cap`` bytes, of which at most ``cap + 1`` are ever read.
    ``FileNotFoundError`` when it does not exist; :class:`_Refused` otherwise."""
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise _Refused("unsafe")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0), dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as e:  # ELOOP: a link; anything else is not a file we read either
        raise _Refused("unsafe") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Refused("unsafe")
        if st.st_size > cap:
            raise _Refused("too_large")
        chunks, left = [], cap + 1
        while left > 0 and (chunk := os.read(fd, min(left, 1 << 20))):
            chunks.append(chunk)
            left -= len(chunk)
        if left <= 0:  # it grew past the cap after fstat
            raise _Refused("too_large")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _limit_worker(pid: int, fsize: int) -> bool:
    """``RLIMIT_FSIZE`` = ``fsize`` and ``RLIMIT_CORE`` = 0 on the started worker (inherited by its children), best
    effort as ``cad/dwg.py``: skipped where ``resource.prlimit`` does not exist (macOS), a refused or late call ignored.
    No ``RLIMIT_AS``: the polled group RSS stays the memory control (an address-space limit turns OCCT exhaustion into
    SIGSEGV). True when the file size limit was set."""
    prlimit = getattr(resource, "prlimit", None) if resource is not None else None
    if prlimit is None:
        return False
    applied = False
    for which, value in ((resource.RLIMIT_FSIZE, fsize), (resource.RLIMIT_CORE, 0)):
        try:
            prlimit(pid, which, (value, value))
            applied = applied or which == resource.RLIMIT_FSIZE
        except (OSError, ValueError):  # the worker already ended, or the limit is not allowed here
            pass
    return applied


def _over_file_limit(dir_fd: int, fsize: int) -> bool:
    """Whether a regular file in the job folder reached the file size limit (a write the limit cut short; links and
    other kinds are not followed)."""
    try:
        with os.scandir(dir_fd) as entries:
            return any(e.is_file(follow_symlinks=False) and e.stat(follow_symlinks=False).st_size >= fsize
                       for e in entries)
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Owner records and the start-up orphan sweep
# --------------------------------------------------------------------------- #


def _proc_start(pid: int) -> int | None:
    """Start time of ``pid`` in clock ticks since boot (field 22 of ``/proc/<pid>/stat``): with the boot id it names
    one process for good (a reused pid has another); None without ``/proc`` or when it does not exist."""
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
    except OSError:
        return None


def _owner_record(job: str) -> dict[str, Any]:
    pid = os.getpid()
    return {"schema": OWNER_SCHEMA, "job": job, "supervisor_pid": pid, "supervisor_start": _proc_start(pid),
            "boot_id": _boot_id(), "host": socket.gethostname(), "created_at": datetime.now(UTC).isoformat()}


def _write_owner(path: Path, record: dict[str, Any]) -> None:
    """Write the owner record atomically (temporary name, then ``os.replace``). Best effort: without it the sweep
    treats the folder as an unowned one (removed only after :data:`NO_RECORD_AGE_S`), so a failed write never fails
    the job."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(record))
        os.replace(tmp, path)
    except OSError:
        log.warning("engine job owner record %s could not be written", path.name, exc_info=True)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _read_owner(root_fd: int, name: str) -> dict[str, Any] | None:
    """An owner record, or None when it is missing, not a regular file, too large or not a record of this schema."""
    try:
        rec = json.loads(_open_regular(root_fd, name, _OWNER_MAX_BYTES).decode())
    except (OSError, _Refused, ValueError, UnicodeDecodeError):
        return None
    return rec if isinstance(rec, dict) and rec.get("schema") == OWNER_SCHEMA else None


def _alive(pid: Any, start: Any, proc: bool) -> bool:
    """Whether the recorded process lives: with ``/proc`` (``proc``) the pid must exist with the recorded start ticks;
    without it only ``kill(pid, 0)`` can tell (a reused pid then reads as alive, which only keeps a folder)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if proc and isinstance(start, int):
        return _proc_start(pid) == start
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _created(rec: dict[str, Any], fallback: float) -> float:
    try:
        return datetime.fromisoformat(rec["created_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return fallback


def sweep_orphans(root: str | os.PathLike[str] | None = None, now: float | None = None) -> dict[str, Any]:
    """Remove the job folders a dead supervisor left under the job root (``engine_job_root``, else the system temp
    dir), once, when an API or worker process starts; never raises (an error is logged).

    Only direct entries named as :func:`run` names them are looked at (no recursion, no link followed). A folder with an
    owner record of this host and boot whose supervisor lives (same pid and start ticks) is a live sibling's: kept. Its
    supervisor gone and the record older than ``orphan_age_s`` (the longest job timeout + 60 s): the recorded worker is
    killed with its group only when that pid lives with the recorded start ticks and leads its own group, then folder
    and record are removed. Another boot of this host (no process of it lives): removed once older than
    ``orphan_age_s``. Another host's record (a shared root): kept, never judged. Without ``/proc`` (start ticks cannot be
    checked): removed when ``kill(pid, 0)`` finds no supervisor and older than ``orphan_age_s``; nothing is killed. No
    readable record: removed once the folder is older than :data:`NO_RECORD_AGE_S`. A record whose folder is gone, and a
    stale temporary record, are removed. Returns and logs (INFO) ``{seen, kept_live, kept_recent, kept_foreign,
    removed, killed, removed_jobs}``."""
    out: dict[str, Any] = {"seen": 0, "kept_live": 0, "kept_recent": 0, "kept_foreign": 0, "removed": 0, "killed": 0,
                           "removed_jobs": []}
    try:
        settings = get_settings()
        base = Path(root if root is not None else settings.engine_job_root or tempfile.gettempdir())
        now = time.time() if now is None else now
        age = max(settings.race_window_s, settings.engine_job_timeout_s, settings.diagnose_timeout_s,
                  settings.inspect_timeout_s) + 60
        try:
            root_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return out
        try:
            _sweep(root_fd, now, age, out)
        finally:
            os.close(root_fd)
        log.info("engine job sweep of %s: seen=%d kept_live=%d kept_recent=%d kept_foreign=%d removed=%d killed=%d "
                 "removed_jobs=%s", base, out["seen"], out["kept_live"], out["kept_recent"], out["kept_foreign"],
                 out["removed"], out["killed"], out["removed_jobs"])
    except Exception:  # noqa: BLE001  (a sweep never stops a process from starting)
        log.exception("engine job sweep failed")
    return out


def _sweep(root_fd: int, now: float, age: float, out: dict[str, Any]) -> None:
    names = os.listdir(root_fd)
    host, boot, proc = socket.gethostname(), _boot_id(), _proc_start(os.getpid()) is not None
    jobs = {n for n in names if _JOB_DIR.fullmatch(n)}
    jobs |= {n[:-len(OWNER_SUFFIX)] for n in names if n.endswith(OWNER_SUFFIX) and _JOB_DIR.fullmatch(n[:-len(OWNER_SUFFIX)])}
    for name in names:  # a temporary record a crash left between write and replace
        if name.endswith(OWNER_SUFFIX + ".tmp") and _JOB_DIR.fullmatch(name[:-len(OWNER_SUFFIX + ".tmp")]):
            with contextlib.suppress(OSError):
                if now - os.stat(name, dir_fd=root_fd, follow_symlinks=False).st_mtime > NO_RECORD_AGE_S:
                    os.unlink(name, dir_fd=root_fd)
    for job in sorted(jobs):
        try:
            _sweep_one(root_fd, job, now, age, host, boot, proc, out)
        except Exception:  # noqa: BLE001  (one entry never stops the others)
            log.warning("engine job sweep could not judge %s", job, exc_info=True)


def _sweep_one(root_fd: int, job: str, now: float, age: float, host: str, boot: str | None, proc: bool,
               out: dict[str, Any]) -> None:
    record_name = job + OWNER_SUFFIX
    try:
        st = os.stat(job, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        st = None
    if st is not None and not stat.S_ISDIR(st.st_mode):
        return  # not a folder run() made (a link or a file of that name): never touched
    rec = _read_owner(root_fd, record_name)
    if st is None:  # an owner record whose folder is gone
        with contextlib.suppress(FileNotFoundError):
            os.unlink(record_name, dir_fd=root_fd)
        return
    out["seen"] += 1
    if rec is None:
        if now - st.st_mtime > NO_RECORD_AGE_S:
            _remove(root_fd, job, record_name, out)
        else:
            out["kept_recent"] += 1
        return
    if rec.get("host") != host:
        out["kept_foreign"] += 1
        return
    old = now - _created(rec, st.st_mtime) > age
    same_boot = boot is not None and rec.get("boot_id") == boot
    if boot is not None and rec.get("boot_id") is not None and not same_boot:  # another boot: none of its processes lives
        if old:
            _remove(root_fd, job, record_name, out)
        else:
            out["kept_recent"] += 1
        return
    checked = proc and same_boot and isinstance(rec.get("supervisor_start"), int)
    if _alive(rec.get("supervisor_pid"), rec.get("supervisor_start"), checked):
        out["kept_live"] += 1
        return
    if not old:
        out["kept_recent"] += 1
        return
    worker, start = rec.get("worker_pid"), rec.get("worker_start")
    if checked and isinstance(start, int) and _alive(worker, start, True):
        with contextlib.suppress(OSError):
            if os.getpgid(worker) == worker:  # the recorded worker still leads its own group
                os.killpg(worker, signal.SIGKILL)
                out["killed"] += 1
    _remove(root_fd, job, record_name, out)


def _remove(root_fd: int, job: str, record_name: str, out: dict[str, Any]) -> None:
    shutil.rmtree(job, dir_fd=root_fd)  # never follows a link inside the folder
    with contextlib.suppress(FileNotFoundError):
        os.unlink(record_name, dir_fd=root_fd)
    out["removed"] += 1
    out["removed_jobs"].append(job)


def _interrupted(reason: str) -> str:
    return reason if reason in INTERRUPTS else "cancelled"


def _reap(proc: subprocess.Popen, attempt: Attempt, *, block: bool) -> bool:
    """Collect an exited worker (its own peak RSS from rusage, which the group samples can miss); False if running."""
    pid, status, usage = os.wait4(proc.pid, 0 if block else os.WNOHANG)
    if not pid:
        return False
    proc.returncode = os.waitstatus_to_exitcode(status)
    peak = usage.ru_maxrss / (1 << 20 if sys.platform == "darwin" else 1 << 10)  # bytes on macOS, KiB on Linux
    attempt.peak_rss_mb = max(attempt.peak_rss_mb, round(peak, 1))
    return True


def _kill_group(pgid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # the group already ended
        os.killpg(pgid, signal.SIGKILL)


def _group_rss_mb(pgid: int) -> float:
    """Resident memory of every process in the worker's group: /proc on Linux (slim images have no ps), ps elsewhere."""
    if sys.platform.startswith("linux"):
        total, page = 0, os.sysconf("SC_PAGE_SIZE")
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                fields = stat.read_text().rsplit(")", 1)[1].split()  # after "(comm)": state ppid pgrp ... rss = [21]
            except (OSError, IndexError):
                continue
            if int(fields[2]) == pgid:
                total += int(fields[21]) * page
        return total / (1 << 20)
    out = subprocess.run(["ps", "-o", "rss=", "-g", str(pgid)], capture_output=True, text=True, check=False).stdout
    return sum(int(x) for x in out.split()) / 1024


def _tail(stream: Any, limit: int = 2000) -> str:
    """The last ``limit`` bytes of the supervisor's own open log file (``pread`` on its descriptor: a link or another
    file the worker put at the log's path is never opened)."""
    try:
        fd = stream.fileno()
        size = os.fstat(fd).st_size
        return os.pread(fd, limit, max(0, size - limit)).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


__all__ = ["Attempt", "INTERRUPTS", "LOG_LIMIT_BYTES", "NO_RECORD_AGE_S", "OWNER_SCHEMA", "OWNER_SUFFIX", "POLL_S",
           "race", "run", "sweep_orphans"]
