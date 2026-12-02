"""The index of benchmark runs (scoring E4 step 12, Part C; the task's design §3, §8, §9): ``eval_runs`` rows loaded from
``benchmark-run/1`` directories, the administrator's list and remove, and the Fixed cases ranking of the scoreboard.

* **Load** (``python -m app.evaluation.benchmark_index load <dir> [<dir> ...]``, :func:`load`): every run directory under
  the paths (a run directory holds ``run.json``; a batch directory ``batch.json`` and its runs; any other directory is
  searched :data:`SEARCH_DEPTH` levels down, never inside a run) is read with :func:`benchmark_files.read_run` (unknown
  format and ``totals_mismatch`` refused, as the report refuses them) and inserted ``ON CONFLICT (id) DO NOTHING`` under
  its run id: a second load, or a load of a removed run, adds and changes nothing. Only final runs load (``completed``,
  ``stopped_cap``; else ``run_not_final``). Stored: the run's identity fields, its case sets with the case keys it ran,
  and per result key the newest attempt's numbers and codes (:data:`RESULT_KEYS`; no artifact path, no step detail).
  Every file of the run (and its batch) is scanned first: a URL, a host / key / credential field or a key-like string
  refuses the run (``forbidden_value``, the field's path only); run files hold none (E3 design §3). ``model_config_id``
  is the recorded configuration when that row exists with the same provider and model id, else the only configuration
  with them, else null (parent design §11.3); the key empties when the row is deleted. After a database reset the runs
  come back by loading their directories again; a removed run comes back removed (below). The command writes no loader
  (null); it does not read the ``evaluation`` flag (it changes no request's path).
* **Remove** (:func:`remove`, scoring E6, its design §10): besides ``removed_at``, a marker
  ``eval-scores/run-removals/<run id>.json`` (``run-removal/1``: the run id and ``removed_at``) is written before the
  commit (``put`` never replaces; a storage error fails the remove, 503 ``storage_unavailable``, and nothing is written).
  :func:`load` lists the markers once and inserts a run a marker names with its ``removed_at``: a removal survives a
  database reset. ``.json``: the score reload reads ``.jsonl`` only. A commit that fails after the marker leaves a marker
  for a run still listed (it loads removed after a reset; rare, development only).
* **Fixed ranking** (:func:`fixed_object`, parent design §10.3 (1)): per kind and policy, of the unremoved runs, a run
  ranks when it is not simulated, of purpose ``baseline`` / ``manual``, arm ``plain`` / ``A`` (the same product: the arm
  only admits variants), with an empty ``variant``, ``completed``, and finished at or after the kind's newest reset;
  every other run is listed ``apart`` with its reason (``simulated``, ``imported``, ``arm``, ``variant``, ``stopped_cap``,
  ``before_reset``): a variant run never ranks as plain. Per case family, each model identity's newest ranked run of
  that family gives its results of the family; ``benchmark_metrics.rank_runs`` (E3's verdict rule: the grader decides,
  ``fixed_verdict``; pairs only cases of equal inputs and truth; minimum 10 common cases; seed 0, 2,000 resamples) ranks
  the identities per family and over every family of the kind and policy (each identity's family results together; a
  single run of a batch is therefore ranked exactly as E3's report ranks it). The window never applies. A model identity
  is the configuration (mapped at load, or now the only one with the run's provider and model id), else the recorded
  provider and model id. An identity's ``earlier_version`` is true when one of its ranked runs recorded an earlier
  version of its configuration; ``version_known`` (routing R4, Q4) is true only when every one of them recorded this
  configuration and a version (a run mapped by provider and model id only is never known to be current). Never pooled
  with live work: the board shows this object beside the Live one.

Replies hold ids, numbers, codes, configuration labels, provider names and model ids (administrators may see them);
never a path, a URL, request or reply text or a person's name beyond the loader's (a command loads with none).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session, defer

from ..errors import AppError, not_found
from ..models import (EVAL_KINDS, EVAL_RUN_ARMS, EVAL_RUN_PURPOSES, EVAL_RUN_STATUSES, EXECUTION_POLICIES, EvalRun,
                      ModelConfigRow, User)
from ..services.audit import audit
from ..storage import blob_store
from . import benchmark_files as bf
from . import benchmark_metrics as bm
from .live_scores import NOT_RANKED

#: How far below a given directory runs are searched for (a folder of batches of runs is two levels).
SEARCH_DEPTH = 3
#: Kept per result (the newest attempt of each result key): what ``rank_runs`` and ``run_figures`` read.
RESULT_KEYS = ("result_key", "case_key", "repeat", "attempt", "class", "entry", "status", "outcome_class", "error_code",
               "check_status", "inputs_sha256", "truth_sha256", "calls", "tokens_in", "tokens_out", "tokens_in_cached",
               "tokens_unknown", "wall_ms", "model_ms", "imported", "started_at", "finished_at")
GRADE_KEYS = ("verdict", "grader", "grader_version", "items_total", "items_failed")
CASE_SET_KEYS = ("family", "version", "manifest_sha256", "bundle_sha256")
MAX_TEXT = 200
RANKED_PURPOSES = ("baseline", "manual")
RANKED_ARMS = ("plain", "A")
APART_REASONS = ("simulated", "imported", "arm", "variant", "stopped_cap", "before_reset")
SEED, RESAMPLES = 0, 2000
RUNS_PAGE, RUNS_PAGE_MAX = 50, 200
APART_SHOWN = 50
#: Field names a run file never holds (E3 design §3: the model snapshot is stored without ``credential`` and ``base_url``).
FORBIDDEN_KEYS = frozenset({"base_url", "url", "host", "hostname", "endpoint", "credential", "credentials", "api_key",
                            "apikey", "secret", "secret_ref", "authorization", "password", "key_ref"})
_FORBIDDEN_TEXT = re.compile(r"[a-z][a-z0-9+.-]*://|\bsk-[A-Za-z0-9_-]{8,}|\bbearer\s+\S|^env:|PARTROUTE_AI_GATEWAY",
                             re.IGNORECASE)


class Refused(ValueError):
    """A run that is not loaded; ``code`` is ``unknown_format``, ``totals_mismatch``, ``run_not_final`` or
    ``forbidden_value``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


# --- reading -------------------------------------------------------------------------------------------------------------

def _is_run(path: Path) -> bool:
    return (path / "run.json").is_file()


def discover(path: Path, depth: int = SEARCH_DEPTH) -> list[Path]:
    """The run directories at or under ``path`` (never inside a run), sorted."""
    if _is_run(path):
        return [path]
    if depth <= 0 or not path.is_dir():
        return []
    out: list[Path] = []
    for child in sorted(p for p in path.iterdir() if p.is_dir()):
        out.extend(discover(child, depth - 1))
    return out


def scan(value: Any, where: str = "") -> str | None:
    """The path of the first forbidden field or value (:data:`FORBIDDEN_KEYS`, a URL, a key-like string), else None."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            here = f"{where}.{key}" if where else str(key)
            if str(key).lower() in FORBIDDEN_KEYS:
                return here
            found = scan(item, here)
            if found:
                return found
    elif isinstance(value, list):
        for i, item in enumerate(value):
            found = scan(item, f"{where}[{i}]")
            if found:
                return found
    elif isinstance(value, str) and _FORBIDDEN_TEXT.search(value):
        return where or "value"
    return None


def _scan_run(run: bf.Run) -> None:
    batch = run.path.parent / "batch.json"
    docs: list[tuple[str, Any]] = [("run.json", run.run)]
    if batch.is_file():
        docs.append(("batch.json", bf.read_json(batch, bf.BATCH_FORMAT)))
    docs += [(f"results.jsonl[{i}]", r) for i, r in enumerate(run.attempts)]
    docs += [(f"calls.jsonl[{i}]", c) for i, c in enumerate(run.calls)]
    for name, doc in docs:
        found = scan(doc)
        if found:
            raise Refused("forbidden_value", f"{name}: {found}")


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value is not None else None
    except ValueError:
        return None


def _time(value: Any, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        raise Refused("unknown_format", f"{field} is not a time") from None
    if when.tzinfo is None:
        raise Refused("unknown_format", f"{field} has no time zone")
    return when


def _text(value: Any, field: str, size: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > size:
        raise Refused("unknown_format", f"{field} is not a string of at most {size} characters")
    return value


def _scalar(value: Any, field: str) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str) and len(value) <= MAX_TEXT:
        return value
    raise Refused("unknown_format", f"{field} is not a number or a short code")


def _result(line: Mapping[str, Any], run_id: str) -> dict[str, Any]:
    if str(line.get("run_id", run_id)) != run_id:
        raise Refused("unknown_format", f"result {line.get('result_key')} names another run")
    out = {k: _scalar(line[k], k) for k in RESULT_KEYS if k in line}
    grade = line.get("grade")
    if isinstance(grade, Mapping):
        out["grade"] = {k: _scalar(grade[k], f"grade.{k}") for k in GRADE_KEYS if k in grade}
    elif grade is not None:
        raise Refused("unknown_format", "grade is not an object")
    return out


def _case_sets(run: Mapping[str, Any], case_keys: Iterable[str]) -> list[dict[str, Any]]:
    sets = run.get("case_sets")
    if not isinstance(sets, list) or not all(isinstance(s, Mapping) and isinstance(s.get("family"), str) for s in sets):
        raise Refused("unknown_format", "case_sets")
    keys = sorted(set(case_keys))
    return [{**{k: _scalar(s.get(k), f"case_sets.{k}") for k in CASE_SET_KEYS},
             "cases": [c for c in keys if c.startswith(f"{s['family']}/")]} for s in sets]


@dataclass
class Parsed:
    values: dict[str, Any]
    provider: str | None
    model_id: str | None
    recorded: uuid.UUID | None


def parse(run: bf.Run) -> Parsed:
    """The ``eval_runs`` values of a read run (without the configuration mapping and the loader); :class:`Refused`."""
    doc = run.run
    run_id = _uuid(doc.get("run_id"))
    if run_id is None:
        raise Refused("unknown_format", "run_id is not a uuid")
    if doc.get("status") not in EVAL_RUN_STATUSES:
        raise Refused("run_not_final", str(doc.get("status"))[:40])
    for field, allowed in (("kind", EVAL_KINDS), ("execution_policy", EXECUTION_POLICIES), ("arm", EVAL_RUN_ARMS),
                           ("purpose", EVAL_RUN_PURPOSES)):
        if doc.get(field) not in allowed:
            raise Refused("unknown_format", f"{field} {str(doc.get(field))[:40]!r}")
    k = doc.get("k")
    if not isinstance(k, int) or isinstance(k, bool) or k < 0:
        raise Refused("unknown_format", "k")
    variant = doc.get("variant") or {}
    if not isinstance(variant, Mapping) or not all(isinstance(v, (bool, int, float, str)) for v in variant.values()):
        raise Refused("unknown_format", "variant")
    model = doc.get("model") or {}
    versions = doc.get("versions") or {}
    if not isinstance(model, Mapping) or not isinstance(versions, Mapping):
        raise Refused("unknown_format", "model or versions")
    version = model.get("config_version")
    results = {str(r["result_key"]): _result(r, str(run_id)) for r in run.results if r.get("result_key")}
    case_keys = doc.get("case_keys") if isinstance(doc.get("case_keys"), list) else []
    provider = _text(model.get("provider"), "model.provider", 30)
    model_id = _text(model.get("model_id"), "model.model_id", 120)
    values = {
        "id": run_id, "batch_id": _uuid(doc.get("batch_id")), "kind": doc["kind"],
        "execution_policy": doc["execution_policy"], "arm": doc["arm"], "purpose": doc["purpose"],
        "variant": {str(k_): v for k_, v in variant.items()},
        "recorded_config_id": _uuid(model.get("config_id")),
        "config_version": version if isinstance(version, int) and not isinstance(version, bool) else None,
        "provider": provider, "model_id": model_id, "label": _text(model.get("label"), "model.label", 120),
        "k": k, "status": doc["status"], "simulated": bool(doc.get("simulated")),
        "code_version": _text(versions.get("code_version"), "versions.code_version", 80),
        "code_tree_sha256": _text(versions.get("code_tree_sha256"), "versions.code_tree_sha256", 64),
        "case_sets": _case_sets(doc, [str(c) for c in case_keys] + [str(r.get("case_key")) for r in results.values()]),
        "results": results,
        "started_at": _time(doc.get("started_at"), "started_at"),
        "finished_at": _time(doc.get("finished_at"), "finished_at"),
    }
    return Parsed(values, provider, model_id, values["recorded_config_id"])


def read(path: Path) -> Parsed:
    """Read and check one run directory: :class:`Refused` for anything that does not load."""
    try:
        run = bf.read_run(path)
        _scan_run(run)
        return parse(run)
    except bf.FilesError as exc:
        raise Refused(exc.code if exc.code == "totals_mismatch" else "unknown_format", path.name) from None
    except Refused:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise Refused("unknown_format", f"{path.name}: {type(exc).__name__}") from None


# --- removal markers -----------------------------------------------------------------------------------------------------

#: One key per removed run (E6): ``.json`` under ``eval-scores/`` (the score reload reads ``.jsonl`` only).
REMOVAL_PREFIX = "eval-scores/run-removals/"
REMOVAL_FORMAT = "run-removal/1"


def removal_key(run_id: uuid.UUID) -> str:
    return f"{REMOVAL_PREFIX}{run_id}.json"


def _removals() -> dict[uuid.UUID, datetime]:
    """``{run id: removed_at}`` of every readable marker (a key or file that is not one is skipped)."""
    store, out = blob_store(), {}
    for key, _ in store.listing(REMOVAL_PREFIX):
        if not key.endswith(".json"):
            continue
        try:
            doc = json.loads(store.get(key).decode("utf-8"))
            run_id, when = uuid.UUID(doc["run_id"]), datetime.fromisoformat(doc["removed_at"])
        except (OSError, UnicodeDecodeError, ValueError, TypeError, KeyError, AttributeError):
            continue
        if doc.get("format") == REMOVAL_FORMAT and key == removal_key(run_id) and when.tzinfo is not None:
            out[run_id] = when
    return out


# --- loading -------------------------------------------------------------------------------------------------------------

def _config_for(configs: Sequence[ModelConfigRow], parsed: Parsed) -> uuid.UUID | None:
    """The recorded configuration when it exists with the run's provider and model id, else the only one with them."""
    same = [c for c in configs if c.provider == parsed.provider and c.model_id == parsed.model_id]
    if parsed.recorded is not None and any(c.id == parsed.recorded for c in same):
        return parsed.recorded
    return same[0].id if len(same) == 1 else None


def load(db: Session, paths: Iterable[Path | str], *, actor: User | None = None) -> dict[str, Any]:
    """Index every run directory under ``paths``; never commits. ``{runs: [{run_id, dir, outcome, code}], inserted,
    present, refused}``: ``inserted`` new rows, ``present`` run ids the table already holds (removed ones included,
    nothing changed), ``refused`` runs that do not load (``code``)."""
    configs = list(db.scalars(select(ModelConfigRow)))
    loader = {"loader_kind": "human", "loader_user_id": actor.id} if actor is not None else {}
    removed = _removals()  # E6: a run removed before a database reset comes back removed
    out: list[dict[str, Any]] = []
    dirs = [d for p in paths for d in (discover(Path(p)) or [Path(p)])]
    for path in dirs:
        entry: dict[str, Any] = {"run_id": None, "dir": path.name}
        try:
            parsed = read(path)
            entry["run_id"] = str(parsed.values["id"])
            values = {**parsed.values, "model_config_id": _config_for(configs, parsed), **loader}
            if parsed.values["id"] in removed:
                values["removed_at"] = removed[parsed.values["id"]]
            with db.begin_nested():
                new = db.execute(pg_insert(EvalRun).values(**values).on_conflict_do_nothing(index_elements=["id"])
                                 .returning(EvalRun.id)).scalar_one_or_none()
            entry["outcome"] = "inserted" if new is not None else "present"
        except Refused as exc:
            entry.update(outcome="refused", code=exc.code)
        except (DataError, IntegrityError) as exc:  # a CHECK the parse let through: never half a run
            entry.update(outcome="refused", code=f"db_{type(exc.orig).__name__}"[:40] if exc.orig else "db_refused")
        out.append(entry)
    counts = {k: sum(1 for e in out if e["outcome"] == k) for k in ("inserted", "present", "refused")}
    return {"runs": out, **counts}


# --- identities and the ranking --------------------------------------------------------------------------------------

def apart_reason(row: EvalRun, reset_at: datetime | None) -> str | None:
    """Why the run does not rank (:data:`APART_REASONS`), or None."""
    if row.simulated:
        return "simulated"
    if row.purpose not in RANKED_PURPOSES:
        return "imported"
    if row.arm not in RANKED_ARMS:
        return "arm"
    if row.variant:
        return "variant"
    if row.status != "completed":
        return "stopped_cap"
    if row.finished_at is None or (reset_at is not None and row.finished_at < reset_at):
        return "before_reset"
    return None


class _Identities:
    """Model identity of a run: its configuration (mapped at load, or now the only one with the run's provider and model
    id), else the recorded provider and model id."""

    def __init__(self, db: Session) -> None:
        self.configs = {c.id: c for c in db.scalars(select(ModelConfigRow))}
        self.by_model: dict[tuple[str, str], list[ModelConfigRow]] = defaultdict(list)
        for c in self.configs.values():
            self.by_model[(c.provider, c.model_id)].append(c)

    def config(self, row: EvalRun) -> ModelConfigRow | None:
        config = self.configs.get(row.model_config_id) if row.model_config_id else None
        if config is None and row.provider and row.model_id:
            same = self.by_model.get((row.provider, row.model_id), [])
            config = same[0] if len(same) == 1 else None
        return config

    def key(self, row: EvalRun) -> str:
        config = self.config(row)
        if config is not None:
            return str(config.id)
        return f"{row.provider}/{row.model_id}" if row.provider or row.model_id else f"run:{row.id}"

    def out(self, row: EvalRun) -> dict[str, Any]:
        config = self.config(row)
        earlier = None
        if config is not None and row.recorded_config_id == config.id and row.config_version is not None:
            earlier = row.config_version < config.config_version
        return {"identity": self.key(row), "config_id": str(config.id) if config else None,
                "recorded_config_id": str(row.recorded_config_id) if row.recorded_config_id else None,
                "config_version": row.config_version, "label": config.label if config else row.label,
                "provider": row.provider, "model_id": row.model_id, "mapped": config is not None,
                "earlier_version": earlier}


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def _families(row: EvalRun) -> list[str]:
    return sorted({str(s.get("family")) for s in row.case_sets or [] if isinstance(s, Mapping) and s.get("family")})


def _of_family(row: EvalRun, family: str) -> list[dict[str, Any]]:
    return [r for r in (row.results or {}).values() if str(r.get("case_key", "")).startswith(f"{family}/")]


def _pairs(rank: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for other in sorted(rank["pairs"]):
        cmp = rank["pairs"][other]
        a, b = cmp["runs"]
        out.append({"a": a, "b": b, "cases": len(cmp["cases"]), "mean": cmp["mean"], "interval": cmp["interval"],
                    "state": cmp["state"], "leader": cmp["leader"], "inputs_differ": len(cmp["not_paired_inputs_differ"]),
                    "only_a": len(cmp["only_in_a"]), "only_b": len(cmp["only_in_b"])})
    return out


def _ranking(lists: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    rank = bm.rank_runs(lists, seed=SEED, resamples=RESAMPLES, min_cases=bm.MIN_CASES)
    single = len(lists) == 1
    candidate = rank["order"][0] if len(rank["order"]) >= 2 else None
    return {"state": rank["state"], "candidate": candidate, "leader": rank["leader"], "single_model": single,
            "means": {k: rank["means"][k] for k in sorted(rank["means"])}, "pairs": _pairs(rank)}


def _figures(results: list[dict[str, Any]]) -> dict[str, Any]:
    fig = bm.run_figures(results)
    ranked = fig.get("ranked") or {}
    return {"results": fig["results"], "passed": ranked.get("passed", 0), "judged": ranked.get("judged", 0),
            "rate": ranked.get("rate"), "wilson": ranked.get("wilson"), "asked": ranked.get("asked", 0),
            "availability": fig["availability"]}


def _apart_out(row: EvalRun, ids: _Identities, reason: str) -> dict[str, Any]:
    return {"run_id": str(row.id), "identity": ids.key(row), "label": ids.out(row)["label"], "arm": row.arm,
            "purpose": row.purpose, "variant": dict(row.variant or {}), "simulated": row.simulated, "status": row.status,
            "finished_at": _iso(row.finished_at), "reason": reason}


def fixed_object(db: Session, kind: str, policy: str, *, reset_at: datetime | None, source: bool,
                 taking_part: Iterable[str] = ()) -> dict[str, Any]:
    """The scoreboard's Fixed cases object of one kind and policy (module docstring). ``source``: the kind and policy
    have a case family; ``reset_at``: the kind's newest reset; ``taking_part``: configuration ids listed for the kind
    (one without a ranked run is listed in ``not_run``)."""
    rows = list(db.scalars(select(EvalRun).options(defer(EvalRun.results)).where(
        EvalRun.kind == kind, EvalRun.execution_policy == policy, EvalRun.removed_at.is_(None))
        .order_by(EvalRun.finished_at.desc().nulls_last(), EvalRun.id.desc())))
    ids = _Identities(db)
    ranked, apart = [], []
    for row in rows:
        reason = apart_reason(row, reset_at)
        (apart if reason else ranked).append((row, reason))
    out: dict[str, Any] = {"source": source or bool(rows), "state": "not_run" if source or rows else NOT_RANKED,
                           "candidate": None, "leader": None, "single_model": False,
                           "min_cases": bm.MIN_CASES, "seed": SEED, "resamples": RESAMPLES, "identities": [],
                           "means": {}, "runs": [], "pairs": [], "families": [],
                           "apart": [_apart_out(r, ids, why) for r, why in apart[:APART_SHOWN]],
                           "apart_total": len(apart), "not_run": []}
    chosen: dict[str, dict[str, EvalRun]] = {}
    for family in sorted({f for row, _ in ranked for f in _families(row)}):
        per: dict[str, EvalRun] = {}
        for row, _ in ranked:  # newest first
            if family in _families(row):
                per.setdefault(ids.key(row), row)
        chosen[family] = per
    if not chosen:
        out["not_run"] = sorted(taking_part)
        return out
    together: dict[str, list[dict[str, Any]]] = defaultdict(list)
    runs: dict[str, tuple[EvalRun, set[str]]] = {}
    for family, per in chosen.items():
        lists = {key: _of_family(row, family) for key, row in per.items()}
        for key, row in per.items():
            together[key].extend(lists[key])
            runs.setdefault(str(row.id), (row, set()))[1].add(family)
        out["families"].append({"family": family, "runs": {key: str(row.id) for key, row in sorted(per.items())},
                                **_ranking(lists)})
    overall = _ranking(together)
    out.update({k: overall[k] for k in ("state", "candidate", "leader", "single_model", "pairs")})
    out["means"] = overall["means"]
    first = {}
    for row, _ in ranked:
        first.setdefault(ids.key(row), row)
    out["identities"] = [{**ids.out(first[key]), "identity": key,
                          "runs": sorted(rid for rid, (row, _) in runs.items() if ids.key(row) == key),
                          "earlier_version": any(ids.out(row)["earlier_version"] for row, _ in runs.values()
                                                 if ids.key(row) == key),
                          "version_known": all(ids.out(row)["earlier_version"] is not None for row, _ in runs.values()
                                               if ids.key(row) == key),
                          "figures": _figures(together[key])} for key in sorted(together)]
    out["runs"] = [{"run_id": rid, "identity": ids.key(row), "families": sorted(fams), "batch_id":
                    str(row.batch_id) if row.batch_id else None, "arm": row.arm, "purpose": row.purpose, "k": row.k,
                    "finished_at": _iso(row.finished_at)} for rid, (row, fams) in sorted(runs.items())]
    mapped = {i["config_id"] for i in out["identities"] if i["config_id"]}
    out["not_run"] = sorted(set(taking_part) - mapped)
    return out


# --- the administrator's list and remove -----------------------------------------------------------------------------

def run_out(db: Session, row: EvalRun, ids: _Identities, *, reset_at: datetime | None,
            prices: Mapping[Any, Any]) -> dict[str, Any]:
    from .settings import author_out

    model = ids.out(row)
    config = ids.config(row)
    price = prices.get(config.id) if config is not None else None
    results = list((row.results or {}).values())
    cases = sorted({str(r.get("case_key")) for r in results})
    expected = sum(len(s.get("cases") or []) for s in row.case_sets or [] if isinstance(s, Mapping)) * row.k
    price_in = {"in_fen_per_mtok": price.in_fen_per_mtok, "out_fen_per_mtok": price.out_fen_per_mtok} if price else None
    fig = bm.run_figures(results, expected=expected or None, price=price_in)
    ranked = fig.get("ranked") or {}
    return {
        "id": str(row.id), "batch_id": str(row.batch_id) if row.batch_id else None, "kind": row.kind,
        "policy": row.execution_policy, "arm": row.arm, "purpose": row.purpose, "variant": dict(row.variant or {}),
        "simulated": row.simulated, "status": row.status, "k": row.k, "model": model,
        "code_version": row.code_version, "code_tree_sha256": row.code_tree_sha256,
        "case_sets": [{k: s.get(k) for k in ("family", "version", "manifest_sha256")} | {"cases": len(s.get("cases") or [])}
                      for s in row.case_sets or [] if isinstance(s, Mapping)],
        "cases": len(cases),
        "figures": {"results": fig["results"], "expected": fig["expected"], "passed": ranked.get("passed", 0),
                    "judged": ranked.get("judged", 0), "rate": ranked.get("rate"), "wilson": ranked.get("wilson"),
                    "asked": ranked.get("asked", 0), "availability": fig["availability"], "calls": fig["calls"]["total"],
                    "tokens": fig["tokens"], "cost": fig["cost"], "median_wall_ms": fig["time"]["median_wall_ms"]},
        "eligible": row.removed_at is None and apart_reason(row, reset_at) is None,
        "apart_reason": apart_reason(row, reset_at),
        "started_at": _iso(row.started_at), "finished_at": _iso(row.finished_at), "loaded_at": _iso(row.loaded_at),
        "loader": author_out(db, row.loader_kind, row.loader_user_id, row.loader_agent_id),
        "removed_at": _iso(row.removed_at),
    }


def _reset_at(db: Session, kind: str) -> datetime | None:
    from ..models import ScoreEvent

    return db.scalar(select(func.max(ScoreEvent.occurred_at)).where(ScoreEvent.event_type == "reset",
                                                                    ScoreEvent.kind == kind))


def runs_out(db: Session, *, kind: str | None = None, policy: str | None = None, removed: bool = False,
             limit: int = RUNS_PAGE, offset: int = 0) -> dict[str, Any]:
    """``GET /admin/evaluation/runs``: loaded runs, newest finished first; removed ones only with ``removed``."""
    from .settings import _newest_prices

    where = []
    if kind is not None:
        where.append(EvalRun.kind == kind)
    if policy is not None:
        where.append(EvalRun.execution_policy == policy)
    if not removed:
        where.append(EvalRun.removed_at.is_(None))
    total = db.scalar(select(func.count()).select_from(EvalRun).where(*where))
    rows = db.scalars(select(EvalRun).where(*where).order_by(EvalRun.finished_at.desc().nulls_last(), EvalRun.id.desc())
                      .limit(limit).offset(offset))
    ids, prices, resets = _Identities(db), _newest_prices(db), {}
    items = []
    for row in rows:
        if row.kind not in resets:
            resets[row.kind] = _reset_at(db, row.kind)
        items.append(run_out(db, row, ids, reset_at=resets[row.kind], prices=prices))
    return {"items": items, "total": int(total or 0)}


def remove(db: Session, actor: User, run_id: uuid.UUID) -> dict[str, Any]:
    """``POST /admin/evaluation/runs/{id}/remove``: sets ``removed_at`` (the run leaves the ranking; its files stay);
    404 for an unknown run, 409 ``run_removed`` for a removed one (nothing written). One audit row."""
    row = db.scalar(select(EvalRun).where(EvalRun.id == run_id).with_for_update())
    if row is None:
        raise not_found("benchmark run")
    if row.removed_at is not None:
        raise AppError(409, "run_removed", "the run was already removed", {"removed_at": _iso(row.removed_at)})
    row.removed_at = db.scalar(select(func.now()))
    db.flush()
    marker = {"format": REMOVAL_FORMAT, "run_id": str(row.id), "removed_at": row.removed_at.isoformat()}
    try:  # before the commit: a removal that is not recorded is not made
        blob_store().put(removal_key(row.id), json.dumps(marker, sort_keys=True).encode("utf-8"), "application/json")
    except Exception:  # noqa: BLE001 - the store's errors vary by backend; the reply names none of them
        raise AppError(503, "storage_unavailable", "the removal could not be recorded; nothing was changed") from None
    audit(db, action="evaluation.runs.remove", subject_type="eval_run", subject_id=row.id, user_id=actor.id,
          data={"kind": row.kind, "policy": row.execution_policy})
    from .settings import _newest_prices

    return run_out(db, row, _Identities(db), reset_at=_reset_at(db, row.kind), prices=_newest_prices(db))


# --- the command -----------------------------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    """``load <dir> [<dir> ...]``: one JSON line of counts and per-run outcomes; exit 0, or 2 when a run was refused (the
    others are still loaded)."""
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.benchmark_index")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("load", help="index benchmark run directories into eval_runs")
    p.add_argument("dirs", nargs="+", type=Path)
    args = parser.parse_args(argv)
    from ..db import session_scope

    with session_scope() as db:
        out = load(db, args.dirs)
    print(json.dumps(out, sort_keys=True))
    return 2 if out["refused"] else 0


if __name__ == "__main__":  # pragma: no cover - the command
    sys.exit(main())
