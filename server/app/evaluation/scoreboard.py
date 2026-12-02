"""The administrator's scoreboard (scoring E4 step 10; the task's design §8, §10): the Fixed and Live rankings of one kind
and policy side by side, never merged; per-model live figures; the period, the reset epoch and the history by epoch; the
pairs behind the live ranking; a reset of one kind and an overall reassessment.

* **Two rankings, never merged** (AC28): ``fixed`` and ``live`` are separate objects and no field combines them. ``fixed``
  says ``not_ranked`` for a kind and policy with no benchmark case family (``eval_cases.families``; only ``part_model`` /
  ``turbo`` has one) and no loaded run, ``not_run`` until a loaded run ranks, else the ranking of the loaded benchmark
  runs (``benchmark_index.fixed_object``: per case family and over every family; variants and other arms apart).
  ``live`` is :func:`live_scores.rank_live` over the period; a kind that is never ranked from live work
  (:data:`LIVE_KINDS`: the main agent never is, S14) says ``not_ranked``, its figures still shown. :func:`rankings`
  returns both for routing R4's hourly check and approval (with a given ``now`` and an ``after`` cut); the board takes
  its ``fixed`` / ``live`` from the same function, so a proposal says what the board says.
* **Period** (AC30): live figures and the live ranking count results produced at or after ``max(now - window, the kind's
  newest reset)`` (:func:`live_scores.window_start`); the board states the period and the count. A reset applies to the
  kind under both policies; earlier results stay visible in ``epochs`` (counts per model identity and epoch, AC31).
* **One policy** (AC36): every read is filtered on the requested policy and every figure and ranking carries it.
* **Unknown is never 0** (AC37): tokens and cost come from ``live_figures`` (unknown count or price -> ``unknown``).
* **Times**: a served result is timed over its whole operation, an evaluation (redo) result over its ``design()`` from
  claim; ``live_figures`` keeps them apart and each figure's time says its basis (:data:`TIME_BASIS`).
* **Reviews** (E5, design §8, §14.4): every review event is flagged ``counted`` by ``reviewers.annotate`` before
  ``live_figures`` / ``rank_live`` read it (a qualified reviewer of another model). Each model row holds ``reviews``
  (received, counted, by verdict) and ``reviewing`` (written, counted, the reviewer's tokens and cost for this kind).
  Availability reads ``redo`` jobs only: a review job's ``not_run`` is its reviewer's, never the reviewed model's.
* **Routing line** (routing R4, the task ``11-18-routing-proposals``, ``design.md`` §9, prd Q14): while the flag ``routing``
  is on, ``routing`` holds the kind's open proposal (id, type, policy, source, the proposed model's label frozen with it)
  and the newest hourly check's codes for the kind (``change``, ``return``, when it started), one read; null with the flag
  off and for a kind that is never routed. It is read, never written.
* **Resets are events** (``score_events`` is append-only): a reset writes one ``reset`` event with its reason (1-500
  characters) and author, never deletes or changes an event. A reassessment writes one reset per kind under one
  ``reassessment_id`` and returns the benchmark commands to run for every model taking part in each kind and policy with
  cases; it queues nothing (no fixed-case executor exists; prd Q3).

Replies hold ids, numbers, codes, configuration labels and model ids (administrators may see them) and a reset's reason;
never request or reply text, review texts, mark comments, copied inputs, user or project names or conversation ids of live
work (AC38): nothing here reads ``eval_details``, ``eval_subjects``, operations or conversations. Writes never commit.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..errors import AppError, not_found
from ..models import ROUTING_KINDS, EvalKind, EvalKindModel, ModelConfigRow, ScoreEvent, User
from ..services import feature_flags
from ..services.audit import audit
from . import kinds as kind_table
from . import live_scores, reviewers
from . import settings as eval_settings
from .benchmark_metrics import cost_of
from .locks import ROUTING_LOCK

#: Kinds ranked from live work. The main agent never is (S14); drawing and assembly kinds come with L1 / L2.
LIVE_KINDS = ("part_model",)
#: The basis of each figure's time: a served result over its whole operation (from node start), an evaluation result over
#: its ``design()`` (from claim). The two are never pooled.
TIME_BASIS = {"served": "operation", "evaluation": "redo_design"}
#: What the board says beside the live figures (the web shows a sentence per code): served and evaluation results are made
#: under unequal conditions (the served one passed the save gate and could be answered), and a live check failure is
#: judged against requirements the producing model wrote.
NOTES = ("served_and_evaluation_unequal", "live_checks_own_requirements")
NOT_RUN = "not_run"
#: Epochs shown in the history (newest first).
EPOCHS_SHOWN = 20
PAIRS_PAGE, PAIRS_PAGE_MAX = 200, 500
#: A reassessment's benchmark runs (parent design §10.4: k = 3).
REASSESS_K = 3

_EVENT_COLUMNS = (ScoreEvent.id, ScoreEvent.event_type, ScoreEvent.idempotency_key, ScoreEvent.occurred_at,
                  ScoreEvent.result_key, ScoreEvent.subject_key, ScoreEvent.origin, ScoreEvent.kind,
                  ScoreEvent.execution_policy, ScoreEvent.result_produced_at, ScoreEvent.model_config_id,
                  ScoreEvent.config_version, ScoreEvent.provider, ScoreEvent.model_id_reported, ScoreEvent.status,
                  ScoreEvent.outcome_class, ScoreEvent.tokens_in, ScoreEvent.tokens_out, ScoreEvent.wall_ms,
                  ScoreEvent.check_status, ScoreEvent.mark_value, ScoreEvent.supersedes_id, ScoreEvent.verdict,
                  ScoreEvent.model_id, ScoreEvent.model_ids_reported, ScoreEvent.reviewer_config_id,
                  ScoreEvent.reviewer_config_version, ScoreEvent.reviewer_prompt_version, ScoreEvent.reviewer_provider,
                  ScoreEvent.reviewer_model_id, ScoreEvent.reviewer_model_id_reported, ScoreEvent.packet_mode)

_JOBS = text(
    "SELECT j.task_kind, j.params->>'execution_policy' AS execution_policy, j.model_config_id,"
    " COALESCE(CAST(j.model_snapshot->>'config_version' AS integer), c.config_version) AS config_version,"
    " j.not_run_reason, j.finished_at"
    " FROM eval_jobs j LEFT JOIN model_configs c ON c.id = j.model_config_id"
    " WHERE j.kind = 'redo' AND j.status = 'not_run' AND j.task_kind = :kind"
    " AND j.params->>'execution_policy' = :policy"
    " AND j.not_run_reason IN :reasons AND j.finished_at >= :since"
).bindparams(bindparam("reasons", expanding=True))


#: The routing line's one read: the kind's open proposal (at most one: ``uq_routing_proposals_open``) and the newest check.
_ROUTING_LINE = text(
    "SELECT p.id, p.type, p.policy, p.source, p.proposed_model->>'label' AS label, c.started_at,"
    " c.outcomes->:kind AS outcome"
    " FROM (SELECT 1) AS one"
    " LEFT JOIN routing_proposals p ON p.kind = :kind AND p.status = 'open'"
    " LEFT JOIN LATERAL (SELECT started_at, outcomes FROM routing_proposal_checks"
    " ORDER BY started_at DESC, id DESC LIMIT 1) c ON true")


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _check_kind(kind: str) -> None:
    if kind not in kind_table.KINDS:
        raise not_found("evaluation kind")


def _routing_lock(db: Session) -> None:
    """The lock every evaluation settings writer takes first (then ``lock_kind``), so kind rows lock in one order."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": ROUTING_LOCK})


# --- reads ---------------------------------------------------------------------------------------------------------------

def _kind_settings(db: Session, kind: str) -> tuple[int, int, int]:
    """``(window_s, min_results, version)`` of the kind; the defaults when its row is missing (a GET never writes)."""
    row = db.get(EvalKind, kind)
    if row is None:
        return live_scores.WINDOW_MAX_S, live_scores.MIN_RESULTS, 1
    return int(row.window_s), int(row.min_results), int(row.version)


def _resets(db: Session, kind: str) -> list[dict[str, Any]]:
    """The kind's ``reset`` events, oldest first (the order ``live_scores`` calls newest last)."""
    rows = db.execute(select(
        ScoreEvent.id, ScoreEvent.event_type, ScoreEvent.idempotency_key, ScoreEvent.occurred_at, ScoreEvent.kind,
        ScoreEvent.reason, ScoreEvent.reassessment_id, ScoreEvent.author_kind, ScoreEvent.author_user_id,
        ScoreEvent.author_agent_id,
    ).where(ScoreEvent.event_type == "reset", ScoreEvent.kind == kind)
        .order_by(ScoreEvent.occurred_at, ScoreEvent.idempotency_key, ScoreEvent.id))
    return [dict(r._mapping) for r in rows]


def _reset_out(db: Session, reset: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if reset is None:
        return None
    return {"id": str(reset["id"]), "occurred_at": _iso(reset["occurred_at"]), "reason": reset["reason"],
            "reassessment_id": _str(reset["reassessment_id"]),
            "author": eval_settings.author_out(db, reset["author_kind"], reset["author_user_id"], reset["author_agent_id"])}


def _events(db: Session, kind: str, policy: str, since: datetime) -> list[dict[str, Any]]:
    """Every event of a result of ``kind`` under ``policy`` produced at or after ``since`` (a mark or review of an earlier
    result carries that result's production time, so it stays out with it), each review flagged ``counted``
    (``reviewers.annotate``, E5) before any verdict is read."""
    rows = db.execute(select(*_EVENT_COLUMNS).where(
        ScoreEvent.kind == kind, ScoreEvent.execution_policy == policy, ScoreEvent.event_type != "reset",
        ScoreEvent.result_produced_at >= since))
    return reviewers.annotate(db, [dict(r._mapping) for r in rows])


def _jobs(db: Session, kind: str, policy: str, since: datetime) -> list[dict[str, Any]]:
    """Ended ``not_run`` redo jobs whose reason counts as the named model's availability (a review job's ``not_run``
    is its reviewer's, never the reviewed model's: design §14.4)."""
    rows = db.execute(_JOBS, {"kind": kind, "policy": policy, "since": since,
                              "reasons": list(live_scores.NOT_RUN_AVAILABILITY)})
    return [dict(r._mapping) for r in rows]


def _configs(db: Session) -> dict[str, ModelConfigRow]:
    return {str(c.id): c for c in db.scalars(select(ModelConfigRow))}


def _taking_part(db: Session, kind: str) -> set[str]:
    return {str(c) for c in db.scalars(select(EvalKindModel.model_config_id).where(
        EvalKindModel.kind == kind, EvalKindModel.takes_part.is_(True)))}


def _prices(db: Session) -> dict[str, dict[str, Any]]:
    return {str(cid): {"in_fen_per_mtok": p.in_fen_per_mtok, "out_fen_per_mtok": p.out_fen_per_mtok}
            for cid, p in eval_settings._newest_prices(db).items()}


def _model(config: ModelConfigRow | None) -> dict[str, Any]:
    """The configuration's label, provider and model id (null for a removed configuration)."""
    if config is None:
        return {"label": None, "provider": None, "model_id": None}
    return {"label": config.label, "provider": config.provider, "model_id": config.model_id}


class _Period:
    """The kind's window, minimum, version, resets and the period live figures count (AC30). ``now`` defaults to the
    transaction's ``now()``; ``after`` (routing R4's return, design §6.3) moves the start to it when it is later, and
    fixed runs count from ``fixed_from`` = the later of the newest reset and ``after``."""

    def __init__(self, db: Session, kind: str, *, now: datetime | None = None, after: datetime | None = None) -> None:
        _check_kind(kind)
        self.now: datetime = now if now is not None else db.scalar(select(func.now()))
        self.window_s, self.min_results, self.version = _kind_settings(db, kind)
        self.resets = _resets(db, kind)
        self.since, self.reset = live_scores.window_start(self.now, self.window_s, self.resets, kind=kind)
        self.after = after if after is not None and after > self.since else None
        if self.after is not None:
            self.since = self.after
        reset_at = self.reset["occurred_at"] if self.reset else None
        self.fixed_from = after if after is not None and (reset_at is None or after > reset_at) else reset_at

    def out(self, results: int | None = None) -> dict[str, Any]:
        by_reset = self.reset is not None and self.since == self.reset["occurred_at"]
        starts = "after" if self.after is not None else "reset" if by_reset else "window"
        out = {"from": _iso(self.since), "to": _iso(self.now), "window_s": self.window_s, "starts_at": starts}
        return out if results is None else {**out, "results": results}


# --- the Fixed object (Part C, step 12) ----------------------------------------------------------------------------------

def fixed_families(kind: str, policy: str) -> list[tuple[str, str]]:
    """``[(family, version)]`` of the benchmark case families of ``kind`` under ``policy`` (``eval_cases.families``)."""
    from ..eval_cases.families import FAMILIES

    return [(name, fam["version"]) for name, fam in FAMILIES.items()
            if fam.get("kind") == kind and fam.get("policy") == policy]


def fixed_object(db: Session, kind: str, policy: str, *, reset_at: datetime | None,
                 taking: set[str] | None = None) -> dict[str, Any]:
    """The Fixed cases ranking from the loaded benchmark runs (``eval_runs``, Part C): ``not_ranked`` without a case
    family for the kind and policy and without a loaded run, ``not_run`` until a run ranks. Runs finished before the
    kind's newest reset (``reset_at``) stay apart; the window never applies (parent design §10.4)."""
    from . import benchmark_index

    return benchmark_index.fixed_object(db, kind, policy, reset_at=reset_at, source=bool(fixed_families(kind, policy)),
                                        taking_part=taking or ())


# --- the board -----------------------------------------------------------------------------------------------------------

def _live_object(ranking: Mapping[str, Any], kind: str, configs: Mapping[str, ModelConfigRow]) -> dict[str, Any]:
    identities = [{**i, **_model(configs.get(str(i["config_id"])))} for i in ranking["identities"]]
    basis = {"judged": sum(i["verdicts"]["mark"] + i["verdicts"]["review"] for i in identities),
             "check": sum(i["verdicts"]["check"] for i in identities)}
    out = {"source": kind in LIVE_KINDS, "state": ranking["state"], "candidate": ranking["candidate"],
           "leader": ranking["leader"], "single_model": ranking["single_model"], "min_results": ranking["min_results"],
           "seed": ranking["seed"], "resamples": ranking["resamples"], "identities": identities,
           "pairs": ranking["pairs"], "basis": basis}
    if kind not in LIVE_KINDS:  # never ranked from live work; the counts stay
        out.update(state=live_scores.NOT_RANKED, candidate=None, leader=None, pairs=[])
    return out


def _review_figures(events: list[dict[str, Any]], prices: Mapping[str, Mapping[str, Any]], *,
                    empty: tuple | None = None) -> dict[tuple, dict[str, Any]]:
    """Per model identity ``(config id, version)``: ``reviews`` - the reviews its results received in the period, how many
    count and by verdict - and ``reviewing`` - the reviews it wrote of this kind, how many count, and their tokens and
    cost (the reviewer's tokens attributed to the reviewed kind; an unknown count or price is unknown, never 0; none
    written is 0 tokens). ``empty``: an identity listed with nothing."""
    out: dict[tuple, dict[str, Any]] = {}

    def entry(config_id: Any, version: Any) -> dict[str, Any]:
        key = (_str(config_id), None if version is None else int(version))
        if key not in out:
            verdicts = dict.fromkeys(live_scores.REVIEW_VERDICTS, 0)
            out[key] = {"reviews": {"received": 0, "counted": 0, "by_verdict": verdicts},
                        "reviewing": {"written": 0, "counted": 0, "tokens": [], "price": prices.get(str(config_id))}}
        return out[key]

    if empty is not None:
        entry(*empty)
    for e in events:
        if e.get("event_type") != "review":
            continue
        got = entry(e.get("model_config_id"), e.get("config_version"))["reviews"]
        got["received"] += 1
        got["counted"] += e.get("counted") is True
        if e.get("verdict") in got["by_verdict"]:
            got["by_verdict"][e["verdict"]] += 1
        wrote = entry(e.get("reviewer_config_id"), e.get("reviewer_config_version"))["reviewing"]
        wrote["written"] += 1
        wrote["counted"] += e.get("counted") is True
        wrote["tokens"].append((e.get("tokens_in"), e.get("tokens_out")))
    for figures in out.values():
        wrote = figures["reviewing"]
        pairs, price = wrote.pop("tokens"), wrote.pop("price")
        tin = None if any(t is None for t, _ in pairs) else sum(int(t) for t, _ in pairs)
        tout = None if any(t is None for _, t in pairs) else sum(int(t) for _, t in pairs)
        fen, status = cost_of(tin, tout, price)
        known = tin is not None and tout is not None
        wrote["tokens"] = {"in": tin, "out": tout, "status": "known" if known else "unknown"}
        wrote["cost"] = {"fen": fen, "status": status}
    return out


def _models(figures: list[dict[str, Any]], configs: Mapping[str, ModelConfigRow], taking: set[str],
            reviews: Mapping[tuple, dict[str, Any]] | None = None,
            prices: Mapping[str, Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """One row per model identity with live figures or reviews in the period, then every configuration taking part
    without any. Each row holds its review counts (``reviews``, ``reviewing``; E5)."""
    reviews = reviews or {}

    def row(cid: str | None, version: int | None, *, takes_part: bool, earlier: bool | None,
            f: dict[str, Any] | None) -> dict[str, Any]:
        config = configs.get(cid) if cid is not None else None
        got = reviews.get((cid, version)) or _review_figures([], prices or {}, empty=(cid, version))[(cid, version)]
        return {"config_id": cid, "config_version": version, **_model(config), "takes_part": takes_part,
                "earlier_version": earlier, "figures": f, "reviews": got["reviews"], "reviewing": got["reviewing"]}

    out, seen, seen_ids = [], set(), set()
    for f in figures:
        cid = f["config_id"]
        config = configs.get(cid) if cid is not None else None
        for name, basis in TIME_BASIS.items():
            f["time"][name]["basis"] = basis
        out.append(row(cid, f["config_version"], takes_part=cid in taking,
                       earlier=None if config is None or f["config_version"] is None
                       else f["config_version"] != config.config_version, f=f))
        seen.add((cid, f["config_version"]))
        seen_ids.add(cid)
    for cid, version in sorted(set(reviews) - seen, key=lambda k: (str(k[0]), k[1] or 0)):
        config = configs.get(cid) if cid is not None else None
        out.append(row(cid, version, takes_part=cid in taking,
                       earlier=None if config is None or version is None else version != config.config_version, f=None))
        seen_ids.add(cid)
    for cid in sorted(taking - seen_ids):
        config = configs.get(cid)
        out.append(row(cid, config.config_version if config else None, takes_part=True, earlier=False, f=None))
    return sorted(out, key=lambda m: (m["label"] or "", str(m["config_id"]), m["config_version"] or 0))


def _epochs(db: Session, kind: str, policy: str, resets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Results per model identity and reset epoch, newest epoch first (AC31: earlier results stay visible by epoch).
    Epoch ``i`` holds results produced at or after the ``i``-th reset and before the next one; one grouped read."""
    bounds = [r["occurred_at"] for r in resets]
    epoch = "width_bucket(result_produced_at, CAST(:bounds AS timestamptz[]))" if bounds else "0"
    rows = db.execute(text(
        f"SELECT {epoch} AS epoch, model_config_id, config_version, count(*) AS results,"
        " count(*) FILTER (WHERE outcome_class IN :availability) AS availability"
        " FROM score_events WHERE event_type = 'outcome' AND kind = :kind AND execution_policy = :policy"
        " GROUP BY 1, 2, 3").bindparams(bindparam("availability", expanding=True)),
        {"kind": kind, "policy": policy, "availability": list(live_scores.AVAILABILITY),
         **({"bounds": bounds} if bounds else {})})
    by_epoch: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_epoch[int(r.epoch)].append({"config_id": _str(r.model_config_id), "config_version": r.config_version,
                                       "results": int(r.results), "availability": int(r.availability)})
    n = len(resets)
    out = []
    for i in range(n, max(-1, n - EPOCHS_SHOWN), -1):
        start, end = (resets[i - 1] if i > 0 else None), (resets[i] if i < n else None)
        models = sorted(by_epoch.get(i, []), key=lambda m: (str(m["config_id"]), m["config_version"] or 0))
        out.append({"epoch": i, "reset_id": _str(start["id"]) if start else None,
                    "from": _iso(start["occurred_at"]) if start else None,
                    "to": _iso(end["occurred_at"]) if end else None, "current": i == n,
                    "results": sum(m["results"] for m in models), "models": models})
    return out


class _Rankings:
    """One read of a kind and policy and its two rankings (:func:`rankings`). :func:`board` takes its ``reset``,
    ``fixed`` and ``live`` from here and its figures from the same events, so it reads and annotates them once."""

    def __init__(self, db: Session, kind: str, policy: str, *, now: datetime | None = None,
                 after: datetime | None = None) -> None:
        self.period = period = _Period(db, kind, now=now, after=after)
        self.events = _events(db, kind, policy, period.since)
        self.configs = _configs(db)
        self.taking = _taking_part(db, kind)
        current = {cid: c.config_version for cid, c in self.configs.items()}
        ranking = live_scores.rank_live(self.events, kind=kind, policy=policy, since=period.since,
                                        min_results=period.min_results, current_versions=current)
        self.reset = _reset_out(db, period.reset)
        self.fixed = fixed_object(db, kind, policy, reset_at=period.fixed_from, taking=self.taking)
        self.live = _live_object(ranking, kind, self.configs)


def rankings(db: Session, kind: str, policy: str, *, now: datetime | None = None,
             after: datetime | None = None) -> dict[str, Any]:
    """The board's two rankings of one kind under one policy, ``{period, reset, fixed, live}`` (routing R4, design §4):
    ``fixed`` and ``live`` are the board's objects for the same reads, so a proposal says what the board says (parent
    design §7.1). ``now`` (default: the transaction's ``now()``) fixes the window's end. ``after`` cuts both rankings:
    live results produced before it and fixed runs finished before it are left out (those runs show in ``apart`` as
    ``before_reset``); ``period.starts_at`` says ``after`` when it moved the start. Reads only; 404 for an unknown kind."""
    ranked = _Rankings(db, kind, policy, now=now, after=after)
    return {"period": ranked.period.out(), "reset": ranked.reset, "fixed": ranked.fixed, "live": ranked.live}


def fixed_rankings(db: Session, kind: str, policy: str, *, now: datetime | None = None,
                   after: datetime | None = None) -> dict[str, Any]:
    """:func:`rankings` without its live half, ``{period, reset, fixed}``: the same objects for the same reads, and no
    score event read and no bootstrap (routing R4's check for a kind outside :data:`LIVE_KINDS`, which never ranks from
    live work: plan review S10). Reads only; 404 for an unknown kind."""
    period = _Period(db, kind, now=now, after=after)
    return {"period": period.out(), "reset": _reset_out(db, period.reset),
            "fixed": fixed_object(db, kind, policy, reset_at=period.fixed_from, taking=_taking_part(db, kind))}


def window_s(db: Session, kind: str) -> int:
    """The kind's window in seconds (``eval_kinds.window_s``; the default without a row): routing R4's quiet period when
    the routing settings set none."""
    return _kind_settings(db, kind)[0]


def routing_line(db: Session, kind: str) -> dict[str, Any] | None:
    """The board's routing line (module docstring): ``{proposal, check}``, ``proposal`` the kind's open proposal
    ``{id, type, policy, source, label}`` or null, ``check`` the newest check ``{at, change, return}`` (the codes it
    recorded for the kind; null without a check row). None with the flag ``routing`` off or a kind outside
    ``ROUTING_KINDS`` (no statement). One read."""
    if not feature_flags.enabled("routing") or kind not in ROUTING_KINDS:
        return None
    row = db.execute(_ROUTING_LINE, {"kind": kind}).one()
    outcome = row.outcome if isinstance(row.outcome, dict) else {}
    return {
        "proposal": {"id": str(row.id), "type": row.type, "policy": row.policy, "source": row.source,
                     "label": row.label} if row.id is not None else None,
        "check": {"at": _iso(row.started_at), "change": outcome.get("change"), "return": outcome.get("return")}
        if row.started_at is not None else None,
    }


def board(db: Session, kind: str, policy: str) -> dict[str, Any]:
    """``GET /admin/evaluation/scoreboard``: the board of one kind under one policy; its ``reset``, ``fixed`` and
    ``live`` are :func:`rankings`'s; ``routing`` is :func:`routing_line`. 404 for an unknown kind."""
    ranked = _Rankings(db, kind, policy)
    period, events, configs, taking = ranked.period, ranked.events, ranked.configs, ranked.taking
    prices = _prices(db)
    figures = [f for f in live_scores.live_figures(events, jobs=_jobs(db, kind, policy, period.since), since=period.since,
                                                   prices=prices, min_results=period.min_results)
               if f["kind"] == kind and f["policy"] == policy]
    reviews = _review_figures(events, prices)
    return {
        "kind": kind, "policy": policy, "window_s": period.window_s, "min_results": period.min_results,
        "version": period.version, "period": period.out(sum(f["results"] for f in figures)),
        "reset": ranked.reset,
        "fixed": ranked.fixed,
        "live": ranked.live,
        "models": _models(figures, configs, taking, reviews, prices),
        "epochs": _epochs(db, kind, policy, period.resets),
        "time_basis": dict(TIME_BASIS), "notes": list(NOTES),
        "routing": routing_line(db, kind),
    }


def pairs(db: Session, kind: str, policy: str, a: str, b: str, *, limit: int = PAIRS_PAGE) -> dict[str, Any]:
    """``GET /admin/evaluation/scoreboard/{kind}/pairs``: the subjects of the period where identities ``a`` and ``b``
    (``<config id>@<config version>``, the live ranking's keys) both have a result: the opaque subject id, each verdict
    and its basis, and d (+1 / -1 / 0; null when either has no verdict). Ordered by subject id; ``total`` counts all."""
    period = _Period(db, kind)
    by_subject: dict[str, dict[str, live_scores.LiveResult]] = defaultdict(dict)
    for r in live_scores.live_results(_events(db, kind, policy, period.since)):
        if r.kind == kind and r.policy == policy and r.subject_key is not None:
            by_subject[r.subject_key].setdefault(f"{r.config_id}@{r.config_version}", r)
    rows = []
    for subject in sorted(by_subject):
        got = by_subject[subject]
        if a == b or a not in got or b not in got:
            continue
        va, vb = got[a].verdict, got[b].verdict
        d = (None if va.verdict is None or vb.verdict is None
             else 1 if (va.verdict, vb.verdict) == (live_scores.PASSED, live_scores.FAILED)
             else -1 if (va.verdict, vb.verdict) == (live_scores.FAILED, live_scores.PASSED) else 0)
        rows.append({"subject_id": subject, "a": {"verdict": va.verdict, "basis": va.basis},
                     "b": {"verdict": vb.verdict, "basis": vb.basis}, "d": d})
    return {"kind": kind, "policy": policy, "a": a, "b": b, "period": period.out(len(rows)), "total": len(rows),
            "pairs": rows[:limit]}


# --- reset and reassessment (AC31) ---------------------------------------------------------------------------------------

def _insert_reset(db: Session, actor: User, kind: str, *, reason: str, key: str,
                  reassessment_id: uuid.UUID | None) -> uuid.UUID | None:
    """One ``reset`` event (no result, both policies, the reason and the person); None when the key exists."""
    return db.execute(pg_insert(ScoreEvent).values(
        id=uuid.uuid4(), event_type="reset", idempotency_key=key, kind=kind, reason=reason,
        reassessment_id=reassessment_id, author_kind="human", author_user_id=actor.id,
    ).on_conflict_do_nothing(index_elements=[ScoreEvent.idempotency_key]).returning(ScoreEvent.id)).scalar_one_or_none()


def _reset_row(db: Session, reset_id: uuid.UUID) -> dict[str, Any]:
    return next(r for r in _resets_by(db, ScoreEvent.id == reset_id))


def _resets_by(db: Session, *where: Any) -> list[dict[str, Any]]:
    rows = db.execute(select(
        ScoreEvent.id, ScoreEvent.kind, ScoreEvent.occurred_at, ScoreEvent.reason, ScoreEvent.reassessment_id,
        ScoreEvent.author_kind, ScoreEvent.author_user_id, ScoreEvent.author_agent_id,
    ).where(ScoreEvent.event_type == "reset", *where).order_by(ScoreEvent.occurred_at, ScoreEvent.id))
    return [dict(r._mapping) for r in rows]


def reset_kind(db: Session, actor: User, kind: str, *, reason: str, expected_reset_id: uuid.UUID | None) -> dict[str, Any]:
    """Reset one kind's scores: one ``reset`` event under the routing lock and ``lock_kind``. ``expected_reset_id`` is the
    newest reset the caller saw (None: none); another newest reset is 409 ``version_conflict`` and nothing is written (a
    second click or a colleague's reset). The kind's ``version`` is not bumped (it versions the list and the window).
    Earlier results stop counting and stay visible by epoch; other kinds are untouched."""
    _check_kind(kind)
    _routing_lock(db)
    eval_settings.lock_kind(db, kind)
    newest = _resets(db, kind)
    newest_id = newest[-1]["id"] if newest else None
    if newest_id != expected_reset_id:
        raise AppError(409, "version_conflict", "the scores of this kind were reset since you looked; reload them",
                       {"current_reset_id": _str(newest_id)})
    reset_id = _insert_reset(db, actor, kind, reason=reason, key=f"reset:{kind}:{uuid.uuid4()}", reassessment_id=None)
    assert reset_id is not None
    audit(db, action="evaluation.scores.reset", subject_type="eval_kind", subject_id=kind, user_id=actor.id,
          data={"kind": kind, "reset_id": str(reset_id)})
    db.flush()
    return {"kind": kind, "reset": _reset_out(db, _reset_row(db, reset_id))}


def commands(db: Session) -> list[dict[str, Any]]:
    """Per kind and policy with case families, in the order of ``kinds.KINDS``: the pack command of each family and the
    benchmark command (k = 3, plain arm, purpose ``baseline``) for every enabled configuration taking part in the kind,
    then the index load of the runs (step 12). Placeholders in angle brackets (``<bundles>``, ``<runs>``) are the
    operator's directories."""
    from ..eval_cases.families import FAMILIES

    groups: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for name, fam in FAMILIES.items():
        if fam.get("policy") is not None and fam.get("kind") in kind_table.KINDS:
            groups[(fam["kind"], fam["policy"])].append((name, fam["version"]))
    taking: dict[str, list[ModelConfigRow]] = defaultdict(list)
    for entry, config in db.execute(select(EvalKindModel, ModelConfigRow).join(
            ModelConfigRow, ModelConfigRow.id == EvalKindModel.model_config_id).where(
            EvalKindModel.takes_part.is_(True), ModelConfigRow.enabled.is_(True)).order_by(ModelConfigRow.label,
                                                                                           ModelConfigRow.id)):
        taking[entry.kind].append(config)
    out = []
    for kind, policy in sorted(groups, key=lambda g: (kind_table.KINDS.index(g[0]), g[1])):
        fams = groups[(kind, policy)]
        bundles = " ".join(f"--bundle <bundles>/{name}-{version}.tar.gz" for name, version in fams)
        out.append({
            "kind": kind, "policy": policy, "k": REASSESS_K,
            "families": [{"family": name, "version": version} for name, version in fams],
            "pack": [f"python -m app.eval_cases.pack --family {name} --out <bundles>" for name, _ in fams],
            "runs": [{"config_id": str(c.id), "label": c.label, "model_id": c.model_id,
                      "command": f"python -m app.evaluation.benchmark run {bundles} --config {c.id} --k {REASSESS_K}"
                                 f" --arm plain --purpose baseline --out <runs>/{kind}-{policy}-{str(c.id)[:8]}"}
                     for c in taking.get(kind, [])],
            "load": "python -m app.evaluation.benchmark_index load <runs>",  # the Fixed ranking reads loaded runs
        })
    return out


def reassess(db: Session, actor: User, *, reason: str, client_request_id: uuid.UUID) -> tuple[dict[str, Any], bool]:
    """An overall reassessment: one ``reset`` per kind (all ten) under one ``reassessment_id`` (= ``client_request_id``),
    one audit row, and the benchmark commands to run (:func:`commands`); **nothing is queued** (``queued`` 0). A repeat of
    the same ``client_request_id`` writes nothing and returns the stored resets: ``(view, created)``."""
    _routing_lock(db)
    existing = _resets_by(db, ScoreEvent.reassessment_id == client_request_id)
    created = not existing
    if created:
        for kind in kind_table.KINDS:  # one order, after the routing lock: no deadlock with a list or window write
            eval_settings.lock_kind(db, kind)
        for kind in kind_table.KINDS:
            _insert_reset(db, actor, kind, reason=reason, key=f"reset:{kind}:{client_request_id}",
                          reassessment_id=client_request_id)
        audit(db, action="evaluation.scores.reassess", subject_type="score_reassessment",
              subject_id=client_request_id, user_id=actor.id, data={"kinds": len(kind_table.KINDS)})
        db.flush()
        existing = _resets_by(db, ScoreEvent.reassessment_id == client_request_id)
    order = {k: i for i, k in enumerate(kind_table.KINDS)}
    resets = sorted(existing, key=lambda r: order.get(r["kind"], len(order)))
    return {"reassessment_id": str(client_request_id), "reason": resets[0]["reason"] if resets else reason,
            "resets": [{"kind": r["kind"], **(_reset_out(db, r) or {})} for r in resets],
            "queued": 0, "commands": commands(db)}, created
