"""Routing R4: the rule that makes a proposal, its evidence and the evidence hash (task ``11-18-routing-proposals``,
``design.md`` §5; parent design §7.2). Pure: standard library only, no model, no session, no clock.

* A :class:`Ranking` is one of the four rankings of a kind (fixed / live, Standard / Turbo) reduced to what the rule reads:
  its state, the leader's configuration id and whether the leader's evidence is at the configuration's current version,
  and per other configuration its currency and its count with the leader. :func:`normalize_fixed` and
  :func:`normalize_live` build it from the scoreboard's objects (``scoreboard.rankings``). Live identities are
  ``<config id>@<version>`` and current when the version is the configuration's current one; a live configuration with
  several identities keeps the one at its current version, else the one with most pairs. Fixed identities are the
  configuration id (``provider/model`` when mapped to none: never current) and current only when ``earlier_version`` is
  false **and** ``version_known`` is true (Q4).
* :func:`decide` applies the twelve outcomes of :data:`OUTCOMES` in their order to the :class:`Facts` of one kind. The
  deciding ranking is the first clear one, in :data:`ORDER`, in which the leader M is current and the first model F is
  compared at its current version with at least the minimum (:data:`MIN_CASES` cases, the kind's ``min_results`` pairs);
  outcomes 5 and 6 are judged per clear ranking, never across them (plan review S6). With a return context
  (:class:`Approval`, design §6.3) the rule first runs with the roles swapped over the rankings after the approval; a
  ``return`` is not held by the quiet period.
* :func:`rankings_part` is outcomes 2-6 alone (an open proposal's recheck, the approval's recheck). Given a ``target``
  (the model a proposal names), a clear leader other than it is ``no_clear``: no ranking says "clear" for the target
  (decision D11).
* :func:`evidence` freezes what a proposal rests on (rule :data:`RULE`); :func:`canonical` and :func:`evidence_hash` hash
  it so that a JSONB round trip re-hashes equal: keys sorted, times as ISO strings, floats rounded to 6 places with
  ``-0.0`` written ``0.0``, NaN and infinities refused (``allow_nan=False``). Evidence never holds a subject key, a result
  id, request or review text, a user or a project name.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

#: The rule version frozen in every evidence.
RULE = "r4/1"
FIXED, LIVE = "fixed", "live"
STANDARD, TURBO = "standard", "turbo"
#: The deciding order (Q3): fixed before live, Standard before Turbo.
ORDER = ((FIXED, STANDARD), (FIXED, TURBO), (LIVE, STANDARD), (LIVE, TURBO))
CLEAR = "clear"
NOT_RANKED = "not_ranked"
#: The fixed ranking's minimum of common cases (``benchmark_metrics.MIN_CASES``; the rule's test pins the equality).
MIN_CASES = 10
CHANGE, RETURN = "change", "return"
#: The outcomes in precedence order (design §5); each is recorded per kind on the check row.
OUTCOMES = ("no_list", "no_clear", "disagree", "leader_is_first", "earlier_version", "first_not_compared", "not_listed",
            "not_ready", "quiet", "open_exists", "declined_hold", "proposal")
#: Outcomes 2-6, "the rankings part".
RANKINGS_PART = OUTCOMES[1:6]
PROPOSAL = "proposal"


# --- the normalized ranking ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Compared:
    """A configuration compared with the leader: whether its evidence is at its current version, and its count with the
    leader (fixed: common cases; live: pairs)."""

    current: bool
    count: int


@dataclass(frozen=True)
class Ranking:
    """One ranking of a kind as the rule reads it. ``leader``: the leader's configuration id (None without a leader or for
    a fixed identity mapped to no configuration); ``leader_identity``: the leader as the board names it; ``compared``:
    configuration id -> :class:`Compared`; ``newest_run``: fixed only, the newest ``finished_at`` of a ranked run."""

    source: str
    policy: str
    state: str
    leader: str | None = None
    leader_identity: str | None = None
    leader_current: bool = False
    compared: Mapping[str, Compared] = field(default_factory=dict)
    newest_run: datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.source}/{self.policy}"

    @property
    def clear(self) -> bool:
        return self.state == CLEAR and self.leader_identity is not None


def _time(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def normalize_fixed(obj: Mapping[str, Any], policy: str) -> Ranking:
    """The scoreboard's Fixed object (``benchmark_index.fixed_object``) as a :class:`Ranking`."""
    state = str(obj.get("state"))
    leader = obj.get("leader") if state == CLEAR else None
    if leader is None:
        return Ranking(FIXED, policy, state)
    ids = {str(i["identity"]): i for i in obj.get("identities") or []}

    def current(identity: Mapping[str, Any] | None) -> bool:
        return (identity is not None and identity.get("config_id") is not None
                and identity.get("earlier_version") is False and identity.get("version_known") is True)

    compared: dict[str, Compared] = {}
    for pair in obj.get("pairs") or []:
        if pair.get("a") != leader:
            continue
        other = ids.get(str(pair.get("b")))
        if other is not None and other.get("config_id") is not None:
            compared[str(other["config_id"])] = Compared(current(other), int(pair.get("cases") or 0))
    finished = [t for t in (_time(r.get("finished_at")) for r in obj.get("runs") or []) if t is not None]
    head = ids.get(str(leader))
    return Ranking(FIXED, policy, state, leader=str(head["config_id"]) if head and head.get("config_id") else None,
                   leader_identity=str(leader), leader_current=current(head), compared=compared,
                   newest_run=max(finished) if finished else None)


def normalize_live(obj: Mapping[str, Any], policy: str, current_versions: Mapping[str, int]) -> Ranking:
    """The scoreboard's Live object (``live_scores.rank_live``) as a :class:`Ranking`; ``current_versions``: configuration
    id -> its current version (a configuration missing from it is gone: never current)."""
    state = str(obj.get("state"))
    leader = obj.get("leader") if state == CLEAR else None
    if leader is None:
        return Ranking(LIVE, policy, state)
    ids = {str(i["key"]): i for i in obj.get("identities") or []}

    def current(identity: Mapping[str, Any] | None) -> bool:
        if identity is None or identity.get("config_id") is None:
            return False
        now = current_versions.get(str(identity["config_id"]))
        return now is not None and identity.get("config_version") == now

    by_config: dict[str, list[tuple[bool, int, str]]] = {}
    for pair in obj.get("pairs") or []:
        if pair.get("a") != leader:
            continue
        other = ids.get(str(pair.get("b")))
        if other is not None and other.get("config_id") is not None:
            by_config.setdefault(str(other["config_id"]), []).append(
                (current(other), int(pair.get("pairs") or 0), str(pair.get("b"))))
    compared = {}
    for cid, options in by_config.items():  # the current-version identity, else the one with most pairs
        chosen = max(options, key=lambda o: (o[0], o[1], o[2]))
        compared[cid] = Compared(chosen[0], chosen[1])
    head = ids.get(str(leader))
    return Ranking(LIVE, policy, state, leader=str(head["config_id"]) if head and head.get("config_id") else None,
                   leader_identity=str(leader), leader_current=current(head), compared=compared)


def _ordered(rankings: Iterable[Ranking]) -> list[Ranking]:
    return sorted(rankings, key=lambda r: ORDER.index((r.source, r.policy)))


def _minimum(ranking: Ranking, min_live: int) -> int:
    return MIN_CASES if ranking.source == FIXED else min_live


def rankings_part(rankings: Iterable[Ranking], first: str, min_live: int, *,
                  target: str | None = None) -> tuple[str | None, Ranking | None]:
    """Outcomes 2-6 for the first model ``first``: ``(code, None)``, or ``(None, deciding ranking)`` when they pass (the
    proposed model is the deciding ranking's ``leader``). ``target``: the model a proposal names; a clear leader other
    than it is ``no_clear``."""
    clear = [r for r in _ordered(rankings) if r.clear]
    if not clear:
        return "no_clear", None
    names = {r.leader if r.leader is not None else f"unmapped:{r.leader_identity}" for r in clear}
    if len(names) > 1:  # rule 3; an unmapped fixed leader counts as one configuration
        return "disagree", None
    leader = clear[0].leader
    if leader is not None and leader == first:  # any version
        return "leader_is_first", None
    if target is not None and leader != target:
        return "no_clear", None
    for r in clear:
        f = r.compared.get(first)
        if r.leader_current and f is not None and f.current and f.count >= _minimum(r, min_live):
            return None, r
    if any(not r.leader_current or (first in r.compared and not r.compared[first].current) for r in clear):
        return "earlier_version", None
    return "first_not_compared", None


# --- the facts and the decision ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class OpenProposal:
    """The kind's open proposal, if any (rule 6)."""

    id: str
    type: str
    proposed: str


@dataclass(frozen=True)
class Declined:
    """The newest declined proposal of one proposed model (design §6.3): its answer time, ``quiet_until`` and the live
    (proposed, first) pair count its evidence froze, per policy."""

    answered_at: datetime
    quiet_until: datetime
    live_pairs: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Approval:
    """The return context (design §6.3, Q10 as amended by S11): the newest ``change`` approval of the kind, which made
    ``proposed`` first over ``first``; ``rankings`` count only results produced and runs finished after ``answered_at``."""

    proposal_id: str
    first: str
    proposed: str
    answered_at: datetime
    rankings: Sequence[Ranking] = ()


@dataclass(frozen=True)
class Facts:
    """What :func:`decide` reads for one kind. ``entries``: the list's configuration ids in order (F = the first);
    ``usable``: per listed id whether ``check_entry`` finds it usable for the kind; ``rankings``: the four rankings (any
    order; a missing one is not clear); ``quiet_until``: of the kind's newest answered approval; ``declined``: the newest
    decline per proposed id; ``min_live``: the kind's ``min_results``."""

    kind: str
    list_version: int
    entries: Sequence[str]
    current_versions: Mapping[str, int]
    usable: Mapping[str, bool]
    rankings: Sequence[Ranking]
    now: datetime
    min_live: int
    quiet_until: datetime | None = None
    open: OpenProposal | None = None
    declined: Mapping[str, Declined] = field(default_factory=dict)
    approval: Approval | None = None


@dataclass(frozen=True)
class Proposal:
    """What a recorded proposal names: its type, the deciding ranking, and the first and the proposed configuration with
    their current versions."""

    type: str
    source: str
    policy: str
    first: str
    first_version: int
    proposed: str
    proposed_version: int

    @property
    def decided_by(self) -> str:
        return f"{self.source}/{self.policy}"


@dataclass(frozen=True)
class Decision:
    """``outcome``: the ``change`` evaluation's code; ``return_outcome``: the return evaluation's (None without a return
    context); ``proposal``: the one to record (a ``return`` when the return evaluation says ``proposal``)."""

    outcome: str
    proposal: Proposal | None = None
    return_outcome: str | None = None


def _new_evidence(held: Declined, deciding: Ranking, first: str, min_live: int) -> bool:
    """Q11: a fixed run of the deciding ranking finished after the decline, or the live (proposed, first) pair count
    grown by at least the kind's minimum over the declined evidence's."""
    if deciding.source == FIXED:
        return deciding.newest_run is not None and deciding.newest_run > held.answered_at
    count = deciding.compared[first].count
    return count >= int(held.live_pairs.get(deciding.policy, 0)) + min_live


def _judge(facts: Facts, rankings: Sequence[Ranking], kind_of: str, *, target: str | None = None,
           open_: OpenProposal | None) -> tuple[str, Proposal | None]:
    if facts.list_version <= 0 or not facts.entries:
        return "no_list", None
    first = str(facts.entries[0])
    code, deciding = rankings_part(rankings, first, facts.min_live, target=target)
    if deciding is None:
        return str(code), None
    proposed = str(deciding.leader)
    versions = facts.current_versions.get(first), facts.current_versions.get(proposed)
    if None in versions:  # a configuration gone since the rankings were read: evidence missing
        return "earlier_version", None
    if proposed not in [str(e) for e in facts.entries]:
        return "not_listed", None
    if not facts.usable.get(proposed, False):
        return "not_ready", None
    if kind_of == CHANGE and facts.quiet_until is not None and facts.now < facts.quiet_until:
        return "quiet", None
    if open_ is not None:
        return "open_exists", None
    held = facts.declined.get(proposed)
    if held is not None and facts.now < held.quiet_until and not _new_evidence(held, deciding, first, facts.min_live):
        return "declined_hold", None
    return PROPOSAL, Proposal(type=kind_of, source=deciding.source, policy=deciding.policy, first=first,
                              first_version=int(versions[0]), proposed=proposed, proposed_version=int(versions[1]))


def return_context(facts: Facts) -> Approval | None:
    """The approval whose return is evaluated: while its model is still first and the model it moved down is still
    listed (an unrelated edit keeps it, S11)."""
    a = facts.approval
    entries = [str(e) for e in facts.entries]
    if a is None or not entries or entries[0] != str(a.proposed) or str(a.first) not in entries[1:]:
        return None
    return a


def decide(facts: Facts) -> Decision:
    """The rule for one kind (module docstring). The return evaluation runs first (roles swapped: leader the model the
    approval moved down, compared the model now first; rules 1-4 and 6, never the quiet period); the ``change``
    evaluation follows, seeing a return recorded here as open."""
    proposal: Proposal | None = None
    returned: str | None = None
    approval = return_context(facts)
    if approval is not None:
        returned, proposal = _judge(facts, approval.rankings, RETURN, target=str(approval.first), open_=facts.open)
    open_ = facts.open
    if proposal is not None:
        open_ = OpenProposal(id="", type=RETURN, proposed=proposal.proposed)
    outcome, change = _judge(facts, facts.rankings, CHANGE, open_=open_)
    return Decision(outcome=outcome, proposal=proposal or change, return_outcome=returned)


# --- evidence and its hash -----------------------------------------------------------------------------------------------

def _plain(value: Any) -> Any:
    """JSON values as JSONB gives them back: times as ISO strings, floats rounded to 6 places (``-0.0`` as ``0.0``:
    numerics have no negative zero), ids as strings, tuples as lists."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded  # NaN and infinities stay: canonical() refuses them
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    raise TypeError(f"evidence holds a {type(value).__name__}")


def canonical(value: Any) -> str:
    """The canonical JSON text of ``value`` (module docstring); ``ValueError`` for NaN or an infinity."""
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def evidence_hash(value: Any) -> str:
    """sha256 of :func:`canonical` (UTF-8), 64 hex characters."""
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def summary(source: str, obj: Mapping[str, Any], *, period: Mapping[str, Any] | None = None,
            reset: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """One ranking as evidence keeps it: state, leader, candidate, minimum, identities, pairs, the reset epoch; fixed adds
    its runs, live its period."""
    fixed = source == FIXED
    out: dict[str, Any] = {
        "state": obj.get("state"), "leader": obj.get("leader"), "candidate": obj.get("candidate"),
        "minimum": obj.get("min_cases" if fixed else "min_results"),
        "identities": [{"identity": i.get("identity" if fixed else "key"), "config_id": i.get("config_id"),
                        "config_version": i.get("config_version"), "earlier_version": i.get("earlier_version")}
                       for i in obj.get("identities") or []],
        "pairs": [{"a": p.get("a"), "b": p.get("b"), "count": p.get("cases" if fixed else "pairs"), "mean": p.get("mean"),
                   "interval": p.get("interval"), "state": p.get("state"), "leader": p.get("leader")}
                  for p in obj.get("pairs") or []],
        "reset_id": (reset or {}).get("id"),
    }
    if fixed:
        out["runs"] = [{"run_id": r.get("run_id"), "identity": r.get("identity"), "finished_at": r.get("finished_at")}
                       for r in obj.get("runs") or []]
    else:
        out["period"] = {"from": (period or {}).get("from"), "to": (period or {}).get("to")}
    return out


def _model(config_id: str, version: int, models: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    m = models.get(config_id) or {}
    return {"config_id": config_id, "config_version": version, "label": m.get("label"), "provider": m.get("provider"),
            "model_id": m.get("model_id")}


def evidence(kind: str, proposal: Proposal, list_version: int, rankings: Mapping[str, Mapping[str, Any]], *,
             models: Mapping[str, Mapping[str, Any]], computed_at: datetime | str,
             after: datetime | str | None = None) -> dict[str, Any]:
    """The evidence frozen with a proposal (design §5), already in :func:`canonical`'s form, so the stored row re-hashes
    equal. ``rankings``: per policy the ``scoreboard.rankings`` output the rule read (``{period, reset, fixed, live}``);
    ``models``: configuration id -> ``{label, provider, model_id}``; ``after``: the return's approval time."""
    summaries = {}
    for source, policy in ORDER:
        ranked = rankings.get(policy) or {}
        summaries[f"{source}/{policy}"] = summary(source, ranked.get(source) or {"state": NOT_RANKED},
                                                  period=ranked.get("period"), reset=ranked.get("reset"))
    out: dict[str, Any] = {
        "rule": RULE, "kind": kind, "type": proposal.type,
        "decided_by": {"source": proposal.source, "policy": proposal.policy},
        "first": _model(proposal.first, proposal.first_version, models),
        "proposed": _model(proposal.proposed, proposal.proposed_version, models),
        "list_version": list_version, "rankings": summaries, "computed_at": computed_at,
    }
    if proposal.type == RETURN:
        out["after"] = after
    return _plain(out)
