"""Scope contract of a drawing reconstruction (task 11-11 WP06, AC20/AC21; design "Scope and Evidence Contract").

One versioned structure says, item by item, what the source drawing states and what a model of it must keep, may
estimate or may omit, and who authorized that. Every stage that judges a model reads it: the generation prompt and the
source review (``ai/prompts.scope_contract_block``, ``ai/modeling_agent``), the measurement of the saved STEP and the
save (``services/ai_modeling.save``), so they cannot disagree about what is authorized. Pure: no database.

**Evidence rows (AC20).** An item keeps the literal source text (``raw_text``: the evidence index value, with its page /
view / paper region) apart from its interpretation (``interpretation``: quantity, value, unit, physical axis and the
evidence of that axis mapping). The tolerance semantics are never the interpretation's: they are read from the raw
text by the manufacturing annotation grammar (:func:`semantics`; ``framed`` = a boxed basic dimension). So ``8.0 ±0.5``
keeps its symmetric tolerance and no Ø, ``(83.0)`` is a reference and ``13.45`` in a frame is basic — neither takes the
general tolerance (:func:`applicable_tolerance`) — and a profile zone of 0.2 stays a geometric zone, never ±0.1.
:func:`item_problems` names every interpretation the raw text does not support (a tolerance it does not state, a
diameter without Ø and without cross-view basis, a physical axis without a view mapping, a through / derived claim
without basis, an undimensioned value claimed as source). Material and treatment rows are requirements only: their
compliance is never evaluated here (:func:`evaluate` reports ``not_verified``).

**Authorization (AC21).** Each item carries a requested ``disposition`` (keep / estimate / omit / non_negotiable). An
estimate or omit takes effect only through a user authorization event that names the item (:func:`effective`); a
contract ``label`` such as "concept only", a vague "relax as appropriate" and a model's suggestion authorize nothing,
so an explicit feature (R1 / R9) or an unknown radius stays ``keep``. A contract is sealed with a SHA-256 over its
canonical JSON (:func:`seal`); every change — an item, an authorization, a revocation — is a new version whose
``parent_sha256`` is the one it replaced (:func:`authorize`). Checks bound to another hash are stale.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = "scope_contract/1"
GRADE_SCHEMA = "delivery_grade/1"

Disposition = Literal["keep", "estimate", "omit", "non_negotiable"]
Status = Literal["source_text", "derived", "visual_unverified", "assumed", "unknown"]
Quantity = Literal["length", "diameter", "radius", "angle", "through", "profile", "material", "treatment", "note", "other"]
#: Quantities that are requirements on paper but no geometry: never measured, never passed here.
NON_GEOMETRIC = ("material", "treatment", "note")
WAIVABLE = ("estimate", "omit")

_M = ConfigDict(extra="forbid")


class Location(BaseModel):
    """Where the raw text stands: page (1-based), view label and paper region [x0, y0, x1, y1] (mm on paper)."""

    model_config = _M
    page: int | None = Field(default=None, ge=1)
    view: str | None = Field(default=None, max_length=120)
    region: list[float] | None = Field(default=None, min_length=4, max_length=4)


class Interpretation(BaseModel):
    """What a reader made of the raw text. ``tolerance``: a tolerance the reading claims (checked against the text)."""

    model_config = _M
    quantity: Quantity
    value: float | None = None
    unit: str | None = "mm"
    axis: Literal["x", "y", "z", "radial", "angular", "unresolved"] = "unresolved"
    axis_basis: list[str] = Field(default_factory=list, max_length=32)
    tolerance: dict[str, Any] | None = None


class Item(BaseModel):
    """One row of the requirement table: a source annotation or feature and what the model owes it."""

    model_config = _M
    item_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
    label: str = Field(min_length=1, max_length=300)
    evidence_ids: list[str] = Field(default_factory=list, max_length=32)
    raw_text: str | None = Field(default=None, max_length=300)
    framed: bool = False
    location: Location | None = None
    interpretation: Interpretation
    status: Status
    derivation: str | None = Field(default=None, max_length=1000)
    basis: list[str] = Field(default_factory=list, max_length=32)
    assumptions: list[str] = Field(default_factory=list, max_length=16)
    disposition: Disposition = "keep"
    bounds_mm: float | None = Field(default=None, gt=0)


class Actor(BaseModel):
    """Who authorized: always a person (``kind`` user) identified by their user id; a model never authorizes."""

    model_config = _M
    kind: Literal["user"]
    id: str = Field(min_length=1, max_length=64)


class Authorization(BaseModel):
    """One authorization event: ``grant`` makes the named items' estimate / omit effective, ``revoke`` returns them to
    keep. Item-level only: an event names its items."""

    model_config = _M
    event_id: str = Field(min_length=1, max_length=64)
    action: Literal["grant", "revoke"] = "grant"
    actor: Actor
    at: str = Field(min_length=1, max_length=40)
    item_ids: list[str] = Field(min_length=1, max_length=128)
    statement: str = Field(min_length=1, max_length=1000)


class ScopeContract(BaseModel):
    model_config = _M
    schema_version: Literal["scope_contract/1"] = SCHEMA
    contract_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1)
    parent_sha256: str | None = None
    #: The drawing it was made from (identity, never authority): ``{"file_version_ids": [...]}`` in evidence order
    #: (``services/scope_contracts.source_of``); a run of another drawing does not use it.
    source: dict[str, Any] = Field(default_factory=dict)
    #: A description (e.g. "functional concept, model only"); never an authorization.
    label: str = Field(default="", max_length=300)
    #: The drawing's general tolerance by decimals written: {"0": "0.30", "1": "0.15", "2": "0.05"}.
    general_tolerance: dict[str, str] = Field(default_factory=dict)
    items: list[Item] = Field(default_factory=list, max_length=512)
    authorizations: list[Authorization] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def _ids(self) -> "ScopeContract":
        ids = [i.item_id for i in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("scope contract item ids must be unique")
        unknown = sorted({i for a in self.authorizations for i in a.item_ids} - set(ids))
        if unknown:
            raise ValueError(f"an authorization names items the contract does not have: {', '.join(unknown[:5])}")
        events = [a.event_id for a in self.authorizations]
        if len(set(events)) != len(events):
            raise ValueError("authorization event ids must be unique")
        return self


class ContractError(ValueError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


# --------------------------------------------------------------------------- #
# Identity
# --------------------------------------------------------------------------- #


def _canonical(contract: ScopeContract) -> str:
    return json.dumps(contract.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def seal(data: Mapping[str, Any]) -> dict[str, Any]:
    """The validated contract with its ``sha256`` (canonical JSON of everything else)."""
    body = {k: v for k, v in dict(data).items() if k != "sha256"}
    contract = ScopeContract.model_validate(body)
    return {**contract.model_dump(mode="json"), "sha256": hashlib.sha256(_canonical(contract).encode()).hexdigest()}


def verify(sealed: Mapping[str, Any]) -> dict[str, Any]:
    """``sealed`` when its hash is its content's; ContractError ``scope_contract_tampered`` otherwise."""
    again = seal(sealed)
    if again["sha256"] != sealed.get("sha256"):
        raise ContractError("scope_contract_tampered", "the scope contract does not match its hash")
    return again


def binding(sealed: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """What a stage records about the contract it used: id, version and hash (None: no contract)."""
    if not sealed:
        return None
    return {"contract_id": sealed["contract_id"], "version": sealed["version"], "sha256": sealed["sha256"]}


def new(*, items: Sequence[Mapping[str, Any]], source: Mapping[str, Any], label: str = "",
        general_tolerance: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Version 1 of a new contract (every item as requested; nothing authorized)."""
    return seal({"contract_id": uuid.uuid4().hex, "version": 1, "source": dict(source), "label": label,
                 "general_tolerance": dict(general_tolerance or {}), "items": [dict(i) for i in items]})


def _next(sealed: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    body = {k: copy.deepcopy(v) for k, v in sealed.items() if k != "sha256"}
    return seal({**body, **changes, "version": int(sealed["version"]) + 1, "parent_sha256": sealed["sha256"]})


def _locked(ids: Sequence[str]) -> None:
    if ids:
        raise ContractError("scope_item_non_negotiable", f"non-negotiable items cannot be changed: {', '.join(ids)}",
                            {"items": list(ids)})


def revise(sealed: Mapping[str, Any], *, items: Sequence[Mapping[str, Any]] | None = None, label: str | None = None,
           source: Mapping[str, Any] | None = None, general_tolerance: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The next version with other items / label / source / general tolerance (None: unchanged). An authorization
    covers only items that stay exactly as they were, of the same source: one changed or dropped, or any item once the
    contract names another drawing, is authorized anew. A non-negotiable item stays exactly as it is."""
    body = verify(sealed)
    new_items = [Item.model_validate(i).model_dump(mode="json") for i in items] if items is not None else body["items"]
    old, new = {i["item_id"]: i for i in body["items"]}, {i["item_id"]: i for i in new_items}
    _locked(sorted(k for k, i in old.items() if i["disposition"] == "non_negotiable" and new.get(k) != i))
    src = body["source"] if source is None else dict(source)
    ids = {k for k, i in new.items() if old.get(k) == i} if src == body["source"] else set()
    auths = [{**a, "item_ids": [i for i in a["item_ids"] if i in ids]} for a in body["authorizations"]]
    return _next(body, items=new_items, label=body["label"] if label is None else label, source=src,
                 general_tolerance=body["general_tolerance"] if general_tolerance is None else dict(general_tolerance),
                 authorizations=[a for a in auths if a["item_ids"]])


def authorize(sealed: Mapping[str, Any], *, actor_id: str, at: str, statement: str,
              dispositions: Mapping[str, Disposition], event_id: str | None = None) -> dict[str, Any]:
    """The next version: each named item gets its disposition, granted by the person ``actor_id`` (one event naming
    exactly these items). A non-negotiable item stays non-negotiable, so it is never waived; an empty request
    authorizes nothing (ContractError ``scope_authorization_not_item_level``)."""
    body = verify(sealed)
    if not dispositions:
        raise ContractError("scope_authorization_not_item_level", "an authorization must name the items it allows")
    items = {i["item_id"]: i for i in body["items"]}
    missing = sorted(set(dispositions) - set(items))
    if missing:
        raise ContractError("scope_item_unknown", f"the contract has no item {', '.join(missing[:5])}", {"items": missing})
    _locked(sorted(i for i, d in dispositions.items()
                   if items[i]["disposition"] == "non_negotiable" and d != "non_negotiable"))
    new_items = [{**i, "disposition": dispositions.get(i["item_id"], i["disposition"])} for i in body["items"]]
    event = {"event_id": event_id or uuid.uuid4().hex, "action": "grant", "actor": {"kind": "user", "id": actor_id},
             "at": at, "item_ids": sorted(dispositions), "statement": statement}
    return _next(body, items=new_items, authorizations=[*body["authorizations"], event])


def revoke(sealed: Mapping[str, Any], *, actor_id: str, at: str, statement: str, item_ids: Iterable[str],
           event_id: str | None = None) -> dict[str, Any]:
    """The next version in which the named items' waivers are revoked (they are ``keep`` again until re-granted)."""
    body = verify(sealed)
    ids = sorted(set(item_ids))
    if not ids:
        raise ContractError("scope_authorization_not_item_level", "a revocation must name the items it revokes")
    event = {"event_id": event_id or uuid.uuid4().hex, "action": "revoke", "actor": {"kind": "user", "id": actor_id},
             "at": at, "item_ids": ids, "statement": statement}
    return _next(body, authorizations=[*body["authorizations"], event])


def effective(sealed: Mapping[str, Any] | None) -> dict[str, str]:
    """Each item's disposition in effect: its requested estimate / omit only while the latest user event naming it
    grants it; keep otherwise (a label, a request's wording or a proposal authorizes nothing)."""
    if not sealed:
        return {}
    last: dict[str, str] = {}
    for a in sealed.get("authorizations") or []:
        if (a.get("actor") or {}).get("kind") == "user":
            for i in a.get("item_ids") or []:
                last[i] = a.get("action") or "grant"
    out = {}
    for i in sealed.get("items") or []:
        d = i["disposition"]
        out[i["item_id"]] = d if d not in WAIVABLE or last.get(i["item_id"]) == "grant" else "keep"
    return out


def waivers(sealed: Mapping[str, Any] | None) -> list[str]:
    """The items whose estimate / omit is in effect: a contract with any is a simplification contract."""
    return sorted(i for i, d in effective(sealed).items() if d in WAIVABLE)


# --------------------------------------------------------------------------- #
# Evidence semantics (AC20)
# --------------------------------------------------------------------------- #


def semantics(item: Item | Mapping[str, Any]) -> dict[str, Any] | None:
    """The annotation grammar's reading of the item's raw text (``framed``: boxed basic dimension; a profile row is a
    feature control frame, cells separated by ``|``): ``{kind, fields, residue, errors}``; None without raw text."""
    from .annotation_grammar import GrammarContext, parse_annotation

    item = item if isinstance(item, Item) else Item.model_validate(item)
    if not (item.raw_text or "").strip():
        return None
    fcf = item.interpretation.quantity == "profile"
    p = parse_annotation(item.raw_text, context=GrammarContext(role="fcf" if fcf else "free", boxed=item.framed))
    return {"kind": p.kind, "fields": p.fields, "residue": p.residue, "errors": p.errors}


def _decimals(nominal: str) -> int:
    return len(nominal.split(".", 1)[1]) if "." in nominal else 0


def applicable_tolerance(item: Item | Mapping[str, Any], general: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The tolerance that applies to the item, from its raw text only: the stated one; none for a basic (framed) or
    reference (parenthesised) dimension; the geometric zone of a feature control frame (never a ± split); the general
    tolerance by decimals written only for a plain dimension; ``undefined`` for anything else (a ±DFT qualifier, a
    note, no raw text) — never a guess."""
    sem = semantics(item)
    if sem is None:
        return {"kind": "undefined", "reason": "no_raw_text"}
    f = sem["fields"]
    if sem["kind"] == "fcf":
        return {"kind": "geometric", "characteristic": f.get("symbol"), "zone": f.get("value")}
    if sem["kind"] != "dimension":
        return {"kind": "undefined", "reason": f"{sem['kind']}_text"}
    if f.get("basic") or f.get("reference"):
        return {"kind": "none", "reason": "basic" if f.get("basic") else "reference"}
    if f.get("tolerance"):
        tol = {k: v for k, v in f["tolerance"].items() if v is not None}
        return {**tol, "kind": "stated", "form": tol.get("kind")}
    value = (general or {}).get(str(_decimals(str(f.get("nominal") or ""))))
    return {"kind": "general", "upper": f"+{value}", "lower": f"-{value}"} if value else {"kind": "undefined",
                                                                                         "reason": "no_general_tolerance"}


def _through_word(raw: str) -> bool:
    from .requirements import THROUGH_WORDS, normalize_text

    text = normalize_text(raw)
    return any(w in text for w in THROUGH_WORDS)


def item_problems(item: Item | Mapping[str, Any]) -> list[dict[str, str]]:
    """Every interpretation of the item its raw text does not support (``{item_id, code, message}``)."""
    item = item if isinstance(item, Item) else Item.model_validate(item)
    it, sem = item.interpretation, semantics(item)
    out: list[dict[str, str]] = []

    def bad(code: str, message: str) -> None:
        out.append({"item_id": item.item_id, "code": code, "message": message})

    own = set(item.evidence_ids)
    if sem is None and item.status in ("source_text", "derived"):
        bad("undimensioned_claimed", "no source text states this value: it is assumed or unknown, never source")
    if it.tolerance is not None:
        stated = applicable_tolerance(item)
        if it.quantity == "profile" or stated["kind"] != "stated" or any(
                str(it.tolerance.get(k)) != str(stated.get(k)) for k in ("upper", "lower")):
            bad("tolerance_not_in_source", f"the raw text {item.raw_text!r} does not state the tolerance {it.tolerance}: "
                f"the applicable tolerance is {stated['kind']}")
    fields = (sem or {}).get("fields") or {}
    if it.quantity == "diameter" and sem is not None and fields.get("prefix") != "Ø":
        if item.status == "source_text":
            bad("diameter_not_in_source", f"{item.raw_text!r} has no diameter sign: a diameter reading is derived from "
                "another view and needs that basis")
        elif item.status == "derived" and not (set(item.basis) - own):
            bad("diameter_without_basis", "a derived diameter needs the cross-view evidence that makes it one")
    if it.quantity == "radius" and sem is not None and fields.get("prefix") != "R" and item.status == "source_text":
        bad("radius_not_in_source", f"{item.raw_text!r} has no radius sign")
    if it.axis in ("x", "y", "z") and not it.axis_basis:
        bad("axis_unconfirmed", f"the {it.axis} axis of {item.raw_text or item.label!r} has no view mapping basis: "
            "a section dimension is not the global axis by default")
    if it.quantity == "through":
        if item.status == "source_text" and not (item.raw_text and _through_word(item.raw_text)):
            bad("through_not_in_source", "the raw text does not say through")
        if item.status == "derived" and not ((item.derivation or "").strip() and set(item.basis) - own):
            bad("through_without_basis", "a derived through needs its span computation and the evidence it is computed from")
    if item.status == "derived" and not (item.derivation or "").strip():
        bad("derivation_missing", "a derived value needs its formula")
    return out


def problems(sealed: Mapping[str, Any]) -> list[dict[str, str]]:
    return [p for i in sealed.get("items") or [] for p in item_problems(i)]


# --------------------------------------------------------------------------- #
# The table of a run, from its drawing interpretation plan
# --------------------------------------------------------------------------- #

_DIAMETER = re.compile(r"diam|直径|ø|⌀|\bbore\b|孔径", re.I)
_RADIUS = re.compile(r"radius|半径|^r\b|\bfillet\b|圆角", re.I)
_STATUS = {"source_text": "source_text", "derived": "derived", "visual_unverified": "visual_unverified",
           "estimated": "assumed", "unknown": "unknown"}


def _quantity(axis: str, raw: str | None) -> str:
    """The reading the plan states in structure: a radial dimension is a radius when its text carries R, else a
    diameter; an angular one an angle; any other a length."""
    if axis != "radial":
        return "angle" if axis == "angular" else "length"
    from .annotation_grammar import GrammarContext, parse_annotation

    return "radius" if raw and parse_annotation(raw, context=GrammarContext(role="free")).fields.get("prefix") == "R" \
        else "diameter"


def _named(name: str) -> str | None:
    """The quantity a free-text field name suggests (diameter / radius words before through): advisory only."""
    return ("diameter" if _DIAMETER.search(name) else "radius" if _RADIUS.search(name)
            else "through" if _through_word(name) else None)


def table_from_plan(plan: Mapping[str, Any] | None, values: Mapping[str, str],
                    locations: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    """The requirement table of a run: one row per dimension of its drawing interpretation plan, the raw text read
    from the evidence index (``values``, never the plan), the location from ``locations`` (id → page /
    paper_bbox_mm), the reading from the plan's structure (:func:`_quantity`); with :func:`item_problems`. The
    evidence of a view of the feature that the dimension itself cites is its axis mapping (never its raw text); its
    other non-text evidence is its basis. A reading only the field name's words suggest (:func:`_named`) adds its
    problems marked ``advisory``: a word never refuses the table. None without a plan."""
    if not plan:
        return None
    views = {v["id"]: v for v in plan.get("views") or []}
    rows: list[dict[str, Any]] = []
    found: list[dict[str, Any]] = []
    for f in plan.get("features") or []:
        view_ev = {e for vid in f.get("view_ids") or [] for e in (views.get(vid) or {}).get("evidence_ids") or []}
        for j, d in enumerate(f.get("dimensions") or [], 1):
            ev = d.get("evidence_ids") or []
            texts = [e for e in ev if e in values and e not in view_ev]
            raw = " ".join(values[e] for e in texts)[:300] or None
            loc = (locations or {}).get(texts[0]) if texts else None
            axis = d.get("physical_axis") or "unresolved"
            row = {
                "item_id": "F" + re.sub(r"[^A-Za-z0-9._-]", "_", f"{f['id']}-{j}")[:59],
                "label": f"{f['id']} {d.get('field')}"[:300],
                "evidence_ids": texts[:32], "raw_text": raw,
                "location": {"page": loc.get("page"), "region": loc.get("paper_bbox_mm")} if loc else None,
                "interpretation": {"quantity": _quantity(axis, raw), "value": d.get("value"), "unit": d.get("unit"),
                                   "axis": axis, "axis_basis": [e for e in ev if e in view_ev][:32]
                                   if axis in ("x", "y", "z") else []},
                "status": _STATUS.get(d.get("status"), "unknown"),
                "derivation": d.get("basis") if d.get("status") == "derived" else None,
                "basis": [e for e in ev if e not in texts][:32],
            }
            rows.append(row)
            try:
                own = item_problems(row)
                named = _named(str(d.get("field") or ""))
                if named not in (None, row["interpretation"]["quantity"]):  # the words' reading: advisory only
                    as_named = {**row, "interpretation": {**row["interpretation"], "quantity": named}}
                    codes = {p["code"] for p in own}
                    own += [{**p, "advisory": True} for p in item_problems(as_named) if p["code"] not in codes]
            except ValueError as exc:  # a reading the table cannot hold is a problem of that row, never a stop
                own = [{"item_id": row["item_id"], "code": "row_invalid", "message": str(exc)[:300]}]
            found += own
    return {"schema": "requirement_table/1", "items": rows, "problems": found}


# --------------------------------------------------------------------------- #
# Evaluation and delivery grade
# --------------------------------------------------------------------------- #


def _requirement_items(sealed: Mapping[str, Any], requirements: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """item id → the requirement ids citing any of its evidence ids."""
    out: dict[str, list[str]] = {}
    for item in sealed.get("items") or []:
        ev = set(item.get("evidence_ids") or [])
        out[item["item_id"]] = [r["id"] for r in requirements
                                if ev and ev & {e.get("ref") for e in r.get("evidence") or [] if isinstance(e, dict)}]
    return out


def evaluate(sealed: Mapping[str, Any], *, requirements: Sequence[Mapping[str, Any]], report: Mapping[str, Any] | None,
             source_review: Mapping[str, Any] | None) -> dict[str, Any]:
    """The contract against a checked candidate: each item ``passed`` / ``failed`` / ``unknown`` (its requirements, by
    the evidence they cite, in the check ``report``), ``waived_by_contract`` (an authorized estimate / omit; an
    estimate's own requirements must still pass) or ``not_verified`` (material / treatment / notes: never geometry).
    ``satisfied`` only when every kept item passed and the source review (if any) passed — an open finding cannot be
    attributed to a waived item, so it blocks; unknown is never a pass."""
    eff = effective(sealed)
    by_req: dict[str, list[str]] = {}
    for row in (report or {}).get("items") or []:
        if isinstance(row, dict) and row.get("requirement_id"):
            by_req.setdefault(str(row["requirement_id"]), []).append(str(row.get("status")))
    mapped = _requirement_items(sealed, requirements)
    rows = []
    for item in sealed.get("items") or []:
        iid, disp = item["item_id"], eff[item["item_id"]]
        statuses = [s for r in mapped[iid] for s in by_req.get(r, ["not_evaluated"])]
        measured = ("failed" if "failed" in statuses else "passed" if statuses and all(s == "passed" for s in statuses)
                    else "unknown")
        if item["interpretation"]["quantity"] in NON_GEOMETRIC:
            status = "not_verified"
        elif disp == "omit" or (disp == "estimate" and measured != "failed"):
            status = "waived_by_contract"
        else:
            status = measured
        rows.append({"item_id": iid, "disposition": disp, "requirements": mapped[iid], "status": status})
    review = ("absent" if not source_review else "passed" if source_review.get("status") == "passed" else "open")
    kept_ok = all(r["status"] in ("passed", "waived_by_contract", "not_verified") for r in rows)
    return {"contract": binding(sealed), "status": "satisfied" if kept_ok and review != "open" else "unsatisfied",
            "source_review": review, "items": rows,
            "waived": [r["item_id"] for r in rows if r["status"] == "waived_by_contract"],
            "blocking": [r["item_id"] for r in rows if r["status"] in ("failed", "unknown")]}


def grade(*, contract: Mapping[str, Any] | None, evaluation: Mapping[str, Any] | None,
          open_findings: Sequence[str]) -> dict[str, Any]:
    """The delivery grade of a saved revision (``ModelRevision.checks["delivery"]``): ``formal`` — the full acceptance
    pipeline under strict scope (no waiver) with no open source finding; ``reference`` — the same under a satisfied
    simplification contract (its waivers listed); ``candidate`` — anything else that was saved (open findings, an
    unsatisfied contract). Engineering verification and manufacturing acceptance are other layers, never set here."""
    waived = list((evaluation or {}).get("waived") or [])
    if open_findings or (evaluation is not None and evaluation.get("status") != "satisfied"):
        g = "candidate"
    else:
        g = "reference" if waived else "formal"
    return {"schema": GRADE_SCHEMA, "grade": g, "scope_contract": binding(contract), "waived_items": waived,
            "open_source_findings": len(open_findings), "engineering": "not_verified", "manufacturing": "not_accepted"}


def grade_of(checks: Mapping[str, Any] | None) -> str:
    """The stored grade of a revision; ``unknown`` for one saved before grades (never upgraded by reading)."""
    d = (checks or {}).get("delivery") if isinstance(checks, Mapping) else None
    return str(d.get("grade")) if isinstance(d, Mapping) and d.get("schema") == GRADE_SCHEMA else "unknown"


# --------------------------------------------------------------------------- #
# What the model calls read
# --------------------------------------------------------------------------- #


def prompt_view(sealed: Mapping[str, Any] | None) -> dict[str, Any]:
    """The contract as the generation prompt and the source review read it: hash, and each item's raw text,
    evidence and disposition in effect. Without a contract: strict (every explicit drawing feature kept)."""
    if not sealed:
        return {"contract": None, "mode": "strict", "items": []}
    eff = effective(sealed)
    return {"contract": binding(sealed), "mode": "simplified" if waivers(sealed) else "strict",
            "items": [{"item_id": i["item_id"], "label": i["label"], "raw_text": i.get("raw_text"),
                       "evidence_ids": i.get("evidence_ids") or [], "disposition": eff[i["item_id"]],
                       **({"bounds_mm": i["bounds_mm"]} if i.get("bounds_mm") and eff[i["item_id"]] == "estimate" else {})}
                      for i in sealed.get("items") or []]}


__all__ = ["SCHEMA", "ContractError", "Item", "ScopeContract", "applicable_tolerance", "authorize", "binding",
           "effective", "evaluate", "grade", "grade_of", "item_problems", "new", "problems", "prompt_view", "revise",
           "revoke", "seal", "semantics", "table_from_plan", "verify", "waivers"]
