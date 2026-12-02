"""Run one test tier with the project's conventions. Standard library only.

    python scripts/run_tests.py <unit|fast|cad|full> [--workers N] [--sessions N] [--out DIR] [--readonly]
                                [--strict-tiers] [--record | --no-record] [-- <extra pytest args>]

Runs ``<this python> -m pytest --tier <tier> --junitxml <out>/junit.xml --record-tiers <out>/record.json --durations=25
[-n N --dist loadfile] <extra>`` from ``server/``, prints the results folder and exits with pytest's status (128 + n
when pytest is killed by signal n). ``--out``
defaults to ``server/var/test-results/<UTC yyyymmddTHHMMSSZ>-<tier>/``. Workers: ``--workers`` or
min(cores, MemAvailable / 1.5 GB, 4), at least 1; without pytest-xdist the run is serial. ``--readonly`` (read-only
checkout mounts) disables pytest's cache and bytecode writing and refuses to run when ``app`` is not imported from this checkout. Plain ``pytest`` keeps working; this only fixes the
conventions (.trellis/spec/backend/testing.md). An interrupt sent to this process alone (a container's PID 1:
``docker kill -s INT``, ``docker compose run`` without a tty) is passed on to pytest, which stops with its summary, at
most once per ``INTERRUPT_REPEAT_S``; a Ctrl-C from the terminal reaches pytest itself and is not sent twice.

``--sessions N`` (N > 1; for machines where one pytest process cannot hold the whole tier) collects once, splits the
collected files into N contiguous groups of about equal item counts (a file is never split), runs the groups one after
another as separate pytest processes (``junit-<i>.xml``, ``record-<i>.json``), starts no further group after one that
did not end 0 / 1, and merges the parts into ``junit.xml`` and ``record.json`` (``tests/_infra/record.py`` ``merge``).
Exit status: the first part status that is not 0 / 1, else 1 when a part failed, else 0. ``--junitxml`` /
``--record-tiers`` after ``--`` are refused there (every part would write the same file).

    python scripts/run_tests.py affected [--base REF | --changed PATH ... | --changed-from FILE] [--depth 1|2]
                                         [--tier full|fast] [--list] [--explain] [--workers N] [--out DIR] [--readonly]
                                         [-- <extra pytest args>]

runs only the test files a change affects (``tests/_infra/impact.py``; the import graph needs grimp, from the dev
group). The changed paths are ``--changed`` (repository-relative, or relative to the current folder when they exist
there), ``--changed-from`` (a file, one repository-relative path per line: a list too long for a command line) or,
from git, the working tree and the index against ``--base`` (default ``HEAD``) plus untracked files. The
selected files run in one session with ``--tier full`` (their ``cad`` and ``slow`` tests included; ``--tier fast`` drops
them, and when that leaves no test the run ends 0 with a message instead of pytest's 5); a global or unknown input adds
the whole fast tier (``tests/_infra/affected_plugin.py``). ``--list`` prints the selection and runs nothing,
``--explain`` says why each file is in it. Nothing selected: exit 0, nothing run.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))

from tests._infra import record as record_mod  # noqa: E402  (standard library module)

TIERS = ("unit", "fast", "cad", "full")
#: The targeted run (``affected``): a selection of test files, not a tier of markers.
AFFECTED = "affected"
#: ``affected --tier``: the selected files with all their tests, or without their ``cad`` / ``slow`` ones.
AFFECTED_TIERS = ("full", "fast")
AFFECTED_PLUGIN = "tests._infra.affected_plugin"
REPO = SERVER.parent
WORKER_MEMORY_BYTES = 1.5 * 1024**3
MAX_DEFAULT_WORKERS = 4
# Seconds after passing an interrupt on during which another one is not passed on: `docker compose run` without a tty
# proxies the Ctrl-C it gets (Linux, macOS) and test-docker.sh's `docker kill --signal INT` sends one more.
INTERRUPT_REPEAT_S = 5.0
#: pytest options whose value is the next argument: that value is never read as a file or node selection. All value
#: options of pytest 9.1 and pytest-xdist (pytest parses without abbreviations), including the optional-value ones
#: (``--debug``, ``--cache-show``), which pytest also gives the next argument to when it is not an option.
VALUE_OPTIONS = frozenset({
    "-k", "-m", "-p", "-o", "--override-ini", "-c", "--config-file", "-W", "--pythonwarnings", "-r", "--report-chars",
    "--tb", "--maxfail", "--max-warnings", "--durations", "--durations-min", "--verbosity", "--tier", "--record-tiers",
    "--junitxml", "--junit-xml", "--junitprefix", "--junit-prefix", "--ignore", "--ignore-glob", "--deselect",
    "--rootdir", "--confcutdir", "--basetemp", "--import-mode", "--capture", "--show-capture", "--color",
    "--code-highlight", "--assert", "--lfnf", "--last-failed-no-failures", "--cache-show", "--debug", "--pdbcls",
    "--pastebin", "--doctest-glob", "--doctest-report", "--runpytest",
    "--log-level", "--log-format", "--log-date-format", "--log-cli-level", "--log-cli-format", "--log-cli-date-format",
    "--log-file", "--log-file-mode", "--log-file-level", "--log-file-format", "--log-file-date-format",
    "--log-auto-indent", "--log-disable",
    "-n", "--numprocesses", "--maxprocesses", "--max-worker-restart", "--dist", "--tx", "--rsyncdir", "--rsyncignore",
    "--testrunuid", "--maxschedchunk",
})
#: pytest options naming the output files that ``--sessions`` sets per part: given after ``--`` every part would write
#: the same file and the merge would find none of its own.
PART_OUTPUT_OPTIONS = ("--junitxml", "--junit-xml", "--record-tiers")


def mem_available() -> int | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        return None
    return None


def default_workers(cores: int | None, available: int | None) -> int:
    n = min(cores or 1, MAX_DEFAULT_WORKERS)
    if available is not None:
        n = min(n, int(available // WORKER_MEMORY_BYTES))
    return max(n, 1)


def check_app_location(python: str, env: dict[str, str]) -> str | None:
    """Under --readonly (the Docker runner) `app` must be the mounted checkout, not a copy baked into the image."""
    proc = subprocess.run([python, "-c", "import app; print(app.__file__)"], cwd=SERVER, env=env,
                          capture_output=True, text=True)
    where = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    try:
        inside = bool(where) and Path(where).resolve().is_relative_to(SERVER)
    except OSError:
        inside = False
    if proc.returncode != 0 or not inside:
        return f"refused: app resolves to {where or proc.stderr.strip()[-200:]!r}, not under {SERVER}"
    print(f"app: {where}", flush=True)
    return None


def exit_status(returncode: int) -> int:
    """pytest's status as this script's: a child killed by signal n (Popen gives -n) is 128 + n, as a shell reports it."""
    return 128 - returncode if returncode < 0 else returncode


def interrupt_reached_child(fd: int | None = None) -> bool:
    """True when a Ctrl-C came from the terminal: this process is in the foreground process group of its controlling
    terminal (``/dev/tty``, or ``fd``), so pytest (same group) got the same signal, also when stdin is redirected. False
    without a controlling terminal (a container's PID 1 that alone gets a forwarded signal) or in a background group."""
    own = None
    try:
        if fd is None:
            fd = own = os.open("/dev/tty", os.O_RDONLY)
        return os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp()
    except (AttributeError, OSError, ValueError):
        return False
    finally:
        if own is not None:
            os.close(own)


def pytest_command(tier: str, out: Path, *, workers: int, xdist: bool, record: bool, readonly: bool,
                   strict_tiers: bool, extra: list[str], python: str = sys.executable,
                   part: int | None = None) -> list[str]:
    """The pytest command of a tier; ``part`` i (``--sessions``) writes ``junit-<i>.xml`` / ``record-<i>.json``."""
    suffix = "" if part is None else f"-{part}"
    cmd = [python, "-m", "pytest", "--tier", tier, "--junitxml", str(out / f"junit{suffix}.xml"), "--durations=25"]
    if record:
        cmd += ["--record-tiers", str(out / f"record{suffix}.json")]
    if readonly:
        cmd += ["-p", "no:cacheprovider"]
    if strict_tiers:
        cmd.append("--strict-tiers")
    if xdist and workers > 1:
        cmd += ["-n", str(workers), "--dist", "loadfile"]
    return cmd + extra


def run_pytest(cmd: list[str], env: dict[str, str]) -> int:
    """Run pytest from ``server/`` and return Popen's code (-n when killed by signal n), passing on an interrupt that
    pytest did not get itself."""
    proc = subprocess.Popen(cmd, cwd=SERVER, env=env)
    passed_on: float | None = None
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            # From the terminal pytest got the same Ctrl-C: let it finish its summary and record. Sent to this process
            # alone (Docker forwards a signal to PID 1 only), pass it on, as a terminal would have; a repeat within
            # INTERRUPT_REPEAT_S is the same Ctrl-C delivered twice, and a second SIGINT would cut pytest's summary.
            if os.name == "posix" and proc.poll() is None and not interrupt_reached_child():
                now = time.monotonic()
                if passed_on is None or now - passed_on >= INTERRUPT_REPEAT_S:
                    proc.send_signal(signal.SIGINT)
                    passed_on = now
            continue


def _killed_message(code: int) -> str:
    return f"pytest was killed by signal {-code}{' (out of memory?)' if -code == 9 else ''}: no junit or record"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- sessions (--sessions N) ------------------------------------------------------------------------------------------


def collect_command(tier: str, *, readonly: bool, extra: list[str], python: str = sys.executable) -> list[str]:
    # The project's addopts already holds -q, so -q here makes -qq, which prints per-file counts sorted by name; the
    # test-case verbosity -1 prints one node id per line in collection order, whatever -q / -v the arguments add.
    cmd = [python, "-m", "pytest", "--collect-only", "-q", "-o", "verbosity_test_cases=-1", "--tier", tier]
    if readonly:
        cmd += ["-p", "no:cacheprovider"]
    return cmd + extra


def collected_ids(stdout: str) -> list[str]:
    """The node ids ``pytest --collect-only`` printed at test-case verbosity -1: one per line, not indented, with
    ``::``. Lines before the first id are skipped (the session header when the arguments add ``-vv``); the first other
    line after the ids (the blank line before the summary: errors, warnings) ends the list."""
    ids: list[str] = []
    for line in stdout.splitlines():
        if "::" in line and not line[:1].isspace() and not line.startswith(("=", "!", "-", "_")):
            ids.append(line)
        elif ids:
            break
    return ids


def part_output_options(extra: Sequence[str]) -> list[str]:
    """The arguments in ``extra`` that set an output file ``--sessions`` sets per part (``PART_OUTPUT_OPTIONS``)."""
    return [token for token in extra if token.split("=", 1)[0] in PART_OUTPUT_OPTIONS]


def part_files(out: Path, part: int) -> list[Path]:
    """The files part ``part`` writes into ``out``: junit, record and the record's item stream."""
    return [out / f"junit-{part}.xml", out / f"record-{part}.json", out / f"record-{part}.json.items.jsonl"]


def files_of(ids: Iterable[str]) -> list[tuple[str, int]]:
    """``(file, item count)`` in first-seen order; a node id's file is its part before the first ``::``."""
    counts: dict[str, int] = {}
    for nodeid in ids:
        name = nodeid.split("::", 1)[0]
        counts[name] = counts.get(name, 0) + 1
    return list(counts.items())


def split_files(files: Sequence[tuple[str, int]], n: int) -> list[list[tuple[str, int]]]:
    """``n`` contiguous groups of whole files with about equal item counts (one file per group when there are fewer
    files than ``n``). Each group takes files while that brings it closer to an equal share of what is left."""
    if not files:
        return []
    n = max(1, min(n, len(files)))
    total = sum(count for _, count in files)
    groups: list[list[tuple[str, int]]] = []
    start = done = 0
    for k in range(n - 1):
        left = n - k  # groups still to fill, this one included
        target = (total - done) / left
        last = len(files) - (left - 1)  # leave at least one file for each later group
        end, size = start + 1, files[start][1]
        while end < last and abs(size + files[end][1] - target) < abs(size - target):
            size += files[end][1]
            end += 1
        groups.append(list(files[start:end]))
        done += size
        start = end
    groups.append(list(files[start:]))
    return groups


def selection_args(extra: Sequence[str], is_path: Callable[[str], bool]) -> list[int]:
    """Indexes of the file, directory and node-id arguments in ``extra``: tokens that do not start with ``-``, are not
    the value of an option in ``VALUE_OPTIONS``, and whose path part (before ``::``) names an existing path."""
    picked = []
    for i, token in enumerate(extra):
        if not token or token.startswith("-") or (i and extra[i - 1] in VALUE_OPTIONS):
            continue
        if is_path(token.split("::", 1)[0]):
            picked.append(i)
    return picked


def normalised(token: str, root: Path = SERVER) -> str:
    """A selection argument as node ids spell it: its path relative to ``root`` with ``/``, ``::...`` kept."""
    path, sep, rest = token.partition("::")
    try:
        rel = os.path.relpath(os.path.abspath(os.path.join(root, path)), root)
    except ValueError:  # another drive (Windows)
        return token
    return rel.replace(os.sep, "/") + sep + rest


def part_selection(files: Sequence[str], selection: Sequence[str]) -> list[str]:
    """Arguments that select one session's ``files`` and nothing else. Without user selections: the files. With them
    (normalised): a file selected whole (the file itself, or a directory above it) is passed as the file; a file
    selected by node ids only is passed as those node ids. Every part therefore runs only its share."""
    if not selection:
        return list(files)
    out: list[str] = []
    for name in files:
        whole = any("::" not in s and (s == "." or name == s or name.startswith(s.rstrip("/") + "/"))
                    for s in selection)
        nodes = list(dict.fromkeys(s for s in selection if "::" in s and s.split("::", 1)[0] == name))
        out.extend([name] if whole or not nodes else nodes)
    return out


def merge_junit(paths: Sequence[Path], out: Path) -> tuple[int, list[Path]]:
    """Write ``out`` as one ``<testsuites>`` holding every ``<testsuite>`` of the part files; returns the number of
    suites and the part files that were missing or unreadable (a part killed while writing). The parts stay."""
    root = ET.Element("testsuites")
    skipped = []
    for path in paths:
        try:
            part = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            skipped.append(path)
            continue
        if part.tag == "testsuite":
            root.append(part)
            continue
        for key, value in part.attrib.items():
            root.attrib.setdefault(key, value)
        root.extend(part.findall("testsuite"))
    tmp = out.with_name(out.name + ".tmp")
    ET.ElementTree(root).write(tmp, encoding="utf-8", xml_declaration=True)
    os.replace(tmp, out)
    return len(root.findall("testsuite")), skipped


def _tail(text: str, lines: int = 40) -> str:
    kept = text.splitlines()[-lines:]
    return "\n".join(kept) + "\n" if kept else ""


def run_sessions(tier: str, sessions: int, out: Path, env: dict[str, str], *, workers: int, xdist: bool,
                 record: bool, readonly: bool, strict_tiers: bool, extra: list[str], argv: list[str]) -> int:
    print(f"results: {out}", flush=True)
    collect = collect_command(tier, readonly=readonly, extra=extra)
    print("$ " + " ".join(collect), flush=True)
    try:
        proc = subprocess.run(collect, cwd=SERVER, env={**env, "PYTHONIOENCODING": "utf-8"}, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except KeyboardInterrupt:
        print("interrupted during collection: nothing run", flush=True)
        return 2
    if proc.returncode != 0:
        sys.stdout.write(_tail(proc.stdout))
        sys.stderr.write(_tail(proc.stderr))
        code = exit_status(proc.returncode)
        print(f"collection failed (exit {code}): nothing run", flush=True)
        return code
    ids = collected_ids(proc.stdout)
    if not ids:
        sys.stdout.write(_tail(proc.stdout))
        print("collection listed no node ids: nothing run", file=sys.stderr, flush=True)
        return 3
    files = files_of(ids)
    groups = split_files(files, sessions)
    print(f"collected {len(ids)} items in {len(files)} files: {len(groups)} sessions", flush=True)
    picked = frozenset(selection_args(extra, lambda p: (SERVER / p).exists()))
    selection = [normalised(extra[i]) for i in sorted(picked)]
    options = [arg for i, arg in enumerate(extra) if i not in picked]

    parts: list[dict] = []
    interrupted = False
    try:
        for i, group in enumerate(groups, 1):
            names = [name for name, _ in group]
            count = sum(c for _, c in group)
            cmd = pytest_command(tier, out, workers=workers, xdist=xdist, record=record, readonly=readonly,
                                 strict_tiers=strict_tiers, extra=options + part_selection(names, selection), part=i)
            for stale in part_files(out, i):  # of an earlier run into the same --out: never merged as this part's
                stale.unlink(missing_ok=True)
            print(f"session {i}/{len(groups)}: {len(names)} files, {count} items ({names[0]} .. {names[-1]})",
                  flush=True)
            print("$ " + " ".join(cmd), flush=True)
            started_at, t0 = _utc_now(), time.monotonic()
            code = run_pytest(cmd, env)
            status = exit_status(code)
            parts.append({"files": len(names), "items": count, "exitstatus": status, "started_at": started_at,
                          "finished_at": _utc_now()})
            if status not in (0, 1):
                print(flush=True)  # a process that died mid-test leaves pytest's progress line open
            if code < 0:
                print(_killed_message(code), flush=True)
            print(f"session {i}/{len(groups)}: exit {status} in {time.monotonic() - t0:.0f} s", flush=True)
            if status not in (0, 1):
                if i < len(groups):
                    print(f"session {i} did not end 0 / 1: sessions {i + 1}-{len(groups)} not started", flush=True)
                break
    except KeyboardInterrupt:
        interrupted = True
        print("interrupted between sessions: no further session started", flush=True)

    # The merge takes seconds: a repeat of the interrupt that stopped the run (Docker can deliver one Ctrl-C twice)
    # must not cut it short and lose the merged junit and record.
    try:
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # not the main thread
        previous = None
    try:
        suites, unread = merge_junit([out / f"junit-{i}.xml" for i in range(1, len(parts) + 1)], out / "junit.xml")
        print(f"junit: {out / 'junit.xml'} ({suites} suites"
              + (f"; missing or unreadable: {', '.join(p.name for p in unread)}" if unread else "") + ")", flush=True)
        if record:
            for i, part in enumerate(parts, 1):
                try:
                    part["record"] = record_mod.read(out / f"record-{i}.json")
                except (OSError, ValueError):
                    part["record"] = None
            merged = record_mod.merge(parts, collected=ids, extra_args=extra, tier=tier,
                                      args=["scripts/run_tests.py", *argv])
            record_mod.write(out / "record.json", merged)
            reasons = merged["incomplete_reasons"]
            print(f"record: {out / 'record.json'} (complete: {str(merged['complete']).lower()}"
                  + (f"; {'; '.join(reasons)}" if reasons else "") + ")", flush=True)
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
    code = record_mod.combined_status(part["exitstatus"] for part in parts)
    if interrupted and code in (0, 1):
        code = 2  # pytest's "interrupted"
    print(f"results: {out} (exit {code})", flush=True)
    return code


# --- affected: the test files a change affects -----------------------------------------------------------------------

#: ``tests/_infra/affected_plugin.py`` ENV and EXPRESSION (not imported here: the plugin imports pytest).
AFFECTED_ENV = "PARTROUTE_TEST_AFFECTED"
AFFECTED_EXPRESSION = "(not cad and not slow) or affected"


class ChangedError(RuntimeError):
    pass


def split_z(data: bytes) -> list[str]:
    """Paths of a ``git ... -z`` listing (NUL-separated; names are not quoted)."""
    return [p for p in data.decode("utf-8", "surrogateescape").split("\0") if p]


def git_changed(repo: Path = REPO, base: str = "HEAD", *, run: Callable = subprocess.run) -> list[str]:
    """Repository-relative paths that differ in the working tree or the index from ``base``, plus untracked files,
    sorted and unique. ``--no-renames``: a renamed file is its old path (deleted) and its new one. Raises
    :class:`ChangedError` without git or for a ``base`` that names no commit."""

    def git(*args: str) -> subprocess.CompletedProcess:
        try:
            return run(["git", "-C", str(repo), *args], capture_output=True)
        except FileNotFoundError as e:
            raise ChangedError("git not found: pass the changed paths with --changed") from e

    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        raise ChangedError(f"--base {base!r} names no commit in {repo}")
    paths: set[str] = set()
    for args in (("diff", "--name-only", "--no-renames", "-z", base, "--"),
                 ("diff", "--cached", "--name-only", "--no-renames", "-z", base, "--"),
                 ("ls-files", "--others", "--exclude-standard", "-z")):
        proc = git(*args)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise ChangedError(f"git {' '.join(args)}: {err or f'exit {proc.returncode}'}")
        paths.update(split_z(proc.stdout))
    return sorted(paths)


def resolve_changed(paths: Iterable[str], *, cwd: Path, repo: Path = REPO) -> list[str]:
    """``--changed`` paths as repository-relative ones: an absolute path inside the repository and a relative path that
    exists under ``cwd`` (``app/x.py`` typed in ``server/``) are made relative to it; any other relative path is taken
    as repository-relative (``server/app/x.py``, a deleted file). Raises :class:`ChangedError` for an absolute path
    outside the repository (also a drive path ``C:/...`` seen from Linux, a host path given to the container): it would
    select nothing without a word."""
    root = repo.resolve()
    out = []
    for raw in paths:
        p = raw.replace("\\", "/")
        cand = Path(p) if Path(p).is_absolute() else cwd / p
        if Path(p).is_absolute() or cand.exists():
            try:
                p = cand.resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                pass
        if p.startswith("/") or (len(p) > 2 and p[0].isalpha() and p[1:3] == ":/"):
            raise ChangedError(f"--changed {raw}: not inside the repository {root} (give it repository-relative)")
        out.append(p)
    return list(dict.fromkeys(out))


def read_changed(path: str | Path, *, repo: Path = REPO) -> list[str]:
    """``--changed-from``: the paths of a file, one repository-relative path per line (LF or CRLF, a UTF-8 BOM
    allowed); blank lines are skipped, a repeated path counts once, an absolute path is taken as by ``--changed``.
    Raises :class:`ChangedError` for a file it cannot read."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig", errors="surrogateescape")
    except OSError as e:
        raise ChangedError(f"--changed-from {path}: {e.strerror or e}") from e
    lines = [line.strip() for line in text.split("\n")]
    return resolve_changed([line for line in lines if line], cwd=repo, repo=repo)


def selected_tests(listing: Path, *, readonly: bool, extra: list[str], env: dict[str, str]) -> int:
    """How many tests the files in ``listing`` hold with tier ``full`` and the arguments ``extra`` (a collection; 0
    when it fails or is interrupted). After an ``affected --tier fast`` run that ran no test (pytest's 5), a positive
    count means that every selected test is ``cad`` / ``slow``."""
    cmd = collect_command("full", readonly=readonly, extra=[*extra, f"@{listing}"])
    print("$ " + " ".join(cmd), flush=True)
    try:
        proc = subprocess.run(cmd, cwd=SERVER, env={**env, "PYTHONIOENCODING": "utf-8"}, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except KeyboardInterrupt:
        return 0
    return len(collected_ids(proc.stdout)) if proc.returncode == 0 else 0


def split_markexpr(extra: Sequence[str]) -> tuple[str | None, list[str]]:
    """The ``-m`` expression among pytest arguments (the last one, as pytest takes it) and the other arguments."""
    expr, rest, i = None, [], 0
    while i < len(extra):
        token = extra[i]
        if token == "-m" and i + 1 < len(extra):
            expr, i = extra[i + 1], i + 2
            continue
        if token.startswith("-m") and not token.startswith("--") and len(token) > 2:
            expr = token[2:].removeprefix("=")
        else:
            rest.append(token)
        i += 1
    return expr, rest


def affected_command(out: Path, *, files: Sequence[str], fallback: bool, tier: str, workers: int, xdist: bool,
                     record: bool, readonly: bool, strict_tiers: bool, extra: list[str],
                     python: str = sys.executable) -> tuple[list[str], dict[str, str]]:
    """The pytest command of an affected run and the environment it adds. The selected files are listed in
    ``<out>/affected.txt`` and passed as ``@<out>/affected.txt`` (pytest reads one argument per line). With a fallback:
    the fast tier, plus (tier ``full``) the selected files' other tests through the plugin's ``affected`` marker."""
    listing = out / "affected.txt"
    common = dict(workers=workers, xdist=xdist, record=record, readonly=readonly, strict_tiers=strict_tiers,
                  python=python)
    if fallback and (tier == "fast" or not files):
        return pytest_command("fast", out, extra=list(extra), **common), {}
    if fallback:
        user, rest = split_markexpr(extra)
        expr = f"({user}) and ({AFFECTED_EXPRESSION})" if user else AFFECTED_EXPRESSION
        return (pytest_command("full", out, extra=["-p", AFFECTED_PLUGIN, "-m", expr, *rest], **common),
                {AFFECTED_ENV: str(listing)})
    return pytest_command(tier, out, extra=[*extra, f"@{listing}"], **common), {}


def run_affected(args: argparse.Namespace, extra: list[str], ap: argparse.ArgumentParser) -> int:
    from tests._infra import impact, impact_graph  # standard library only; grimp is imported by build()

    if args.sessions != 1:
        ap.error("affected runs one session: --sessions is for whole tiers")
    try:
        if args.changed_from is not None:
            changed, source = read_changed(args.changed_from), f"in {args.changed_from}"
        elif args.changed is not None:
            changed, source = resolve_changed(args.changed, cwd=Path.cwd()), "given"
        else:
            changed, source = git_changed(REPO, args.base or "HEAD"), f"against {args.base or 'HEAD'}"
    except ChangedError as e:
        print(f"refused: {e}", file=sys.stderr, flush=True)
        return 2
    if not changed:
        print(f"affected: no changed paths ({source}): nothing to run", flush=True)
        return 0
    try:
        graph = impact_graph.build(SERVER)
    except impact_graph.GraphUnavailable as e:
        print(f"refused: {e}", file=sys.stderr, flush=True)
        return 2
    selection = impact.select(changed, graph, sources=impact_graph.read_sources(SERVER), depth=args.depth)
    if args.list or args.explain:
        for line in impact.listing(selection, explain=args.explain):
            print(line)
    print(impact.summary(selection, changed=len(changed), depth=args.depth), flush=True)
    if args.list:
        return 0
    if not selection.files and not selection.fallback:
        print("affected: no test selected: nothing run", flush=True)
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = (Path(args.out) if args.out else SERVER / "var" / "test-results" / f"{stamp}-{AFFECTED}").resolve()
    out.mkdir(parents=True, exist_ok=True)
    workers = args.workers if args.workers is not None else default_workers(os.cpu_count(), mem_available())
    if workers < 1:
        ap.error("--workers must be at least 1")
    xdist = importlib.util.find_spec("xdist") is not None
    if workers > 1 and not xdist:
        print("xdist not installed: serial", flush=True)
    env = dict(os.environ)
    if args.readonly:
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        refuse = check_app_location(sys.executable, env)
        if refuse:
            print(refuse, file=sys.stderr, flush=True)
            return 4
    (out / "affected.txt").write_text("".join(f"{f}\n" for f in selection.files), encoding="utf-8")
    tier = args.run_tier or "full"
    cmd, added = affected_command(out, files=list(selection.files), fallback=bool(selection.fallback),
                                  tier=tier, workers=workers, xdist=xdist, record=args.record,
                                  readonly=args.readonly, strict_tiers=args.strict_tiers, extra=extra)
    env.update(added)
    print(f"results: {out}", flush=True)
    print("$ " + " ".join(cmd), flush=True)
    code = run_pytest(cmd, env)
    if code < 0:
        print(_killed_message(code), flush=True)
        code = exit_status(code)
    if code == 5 and tier == "fast" and not selection.fallback:
        # pytest ran no test: --tier fast deselected every one of the selected files' tests (or the files hold none
        # with these arguments: then 5 stays)
        count = selected_tests(out / "affected.txt", readonly=args.readonly, extra=extra, env=env)
        if count:
            print(f"affected: all {count} selected tests are cad / slow: nothing in the fast tier; run without "
                  "--tier fast", flush=True)
            code = 0
    print(f"results: {out} (exit {code})", flush=True)
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    invocation = list(argv)
    extra: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog="run_tests.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("tier", choices=(*TIERS, AFFECTED))
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--sessions", type=int, default=1,
                    help="split the run into N pytest processes over whole files, one after another (default 1)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--readonly", action="store_true")
    ap.add_argument("--strict-tiers", action="store_true")
    rec = ap.add_mutually_exclusive_group()
    rec.add_argument("--record", dest="record", action="store_true", default=True)
    rec.add_argument("--no-record", dest="record", action="store_false")
    sel = ap.add_argument_group("affected (the test files a change affects)")
    changes = sel.add_mutually_exclusive_group()
    changes.add_argument("--base", default=None, help="git: changed against REF (default HEAD), plus untracked files")
    changes.add_argument("--changed", nargs="+", metavar="PATH", default=None,
                         help="the changed paths (repository-relative); git is not asked")
    changes.add_argument("--changed-from", metavar="FILE", default=None,
                         help="a file of changed paths, one repository-relative path per line; git is not asked")
    sel.add_argument("--depth", type=int, choices=(1, 2), default=1,
                     help="product-module hops between a changed module and a test (default 1)")
    sel.add_argument("--tier", dest="run_tier", choices=AFFECTED_TIERS, default=None,
                     help="full: every test of the selected files (default); fast: without their cad / slow tests")
    sel.add_argument("--list", action="store_true", help="print the selection, run nothing")
    sel.add_argument("--explain", action="store_true", help="say why each file is selected")
    args = ap.parse_args(argv)

    if args.tier == AFFECTED:
        return run_affected(args, extra, ap)
    used = [flag for flag, value in (("--base", args.base), ("--changed", args.changed),
                                     ("--changed-from", args.changed_from), ("--tier", args.run_tier),
                                     ("--list", args.list), ("--explain", args.explain),
                                     ("--depth", args.depth != 1 or None)) if value]
    if used:
        ap.error(f"{' '.join(used)}: only with affected")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else SERVER / "var" / "test-results" / f"{stamp}-{args.tier}"
    out = out.resolve()
    if args.sessions < 1:
        ap.error("--sessions must be at least 1")
    if args.sessions > 1 and part_output_options(extra):
        ap.error(f"--sessions writes junit-<i>.xml and record-<i>.json per session: drop "
                 f"{' '.join(part_output_options(extra))} after --")
    out.mkdir(parents=True, exist_ok=True)
    workers = args.workers if args.workers is not None else default_workers(os.cpu_count(), mem_available())
    if workers < 1:
        ap.error("--workers must be at least 1")
    xdist = importlib.util.find_spec("xdist") is not None
    if workers > 1 and not xdist:
        print("xdist not installed: serial", flush=True)
    env = dict(os.environ)
    if args.readonly:
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        refuse = check_app_location(sys.executable, env)
        if refuse:
            print(refuse, file=sys.stderr, flush=True)
            return 4
    if args.sessions > 1:
        return run_sessions(args.tier, args.sessions, out, env, workers=workers, xdist=xdist, record=args.record,
                            readonly=args.readonly, strict_tiers=args.strict_tiers, extra=extra, argv=invocation)
    cmd = pytest_command(args.tier, out, workers=workers, xdist=xdist, record=args.record, readonly=args.readonly,
                         strict_tiers=args.strict_tiers, extra=extra)
    print(f"results: {out}", flush=True)
    print("$ " + " ".join(cmd), flush=True)
    code = run_pytest(cmd, env)
    if code < 0:  # killed by a signal: shell convention 128 + n (sys.exit(-9) would show as 247)
        print(_killed_message(code), flush=True)
        code = exit_status(code)
    print(f"results: {out} (exit {code})", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
