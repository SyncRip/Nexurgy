"""The case families of the benchmark and how each is read from its sources (E3 design §4.1, §4.2). Standard library only.

Every source file read is checked against its frozen hash before anything is written: the AI families' ``fixture.json``
(``frozen_files`` / ``sha256``), the parameter family's ``cases.json`` against the hash its results record after the
amendments made before any run (``params/results.json`` ``cases_sha256_now``), and the kit against its manifest. A
case's inputs are what the model is given; its truth is the grader call (``truth.json``), never a built shape.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .bundle import Case, CaseSet, PackError, sha256
from .kit import CONTEXT_HEADER, KIT_ZIP, SCORERS, Kit, KitError, scorer_of

UC = "validation/unified-cad"
TURBO = "turbo"
#: The judged scope of the unified-cad families: the oracles' analytic truth (geometry only).
UC_SCOPE = {"judged": ["geometry: every item of the case oracle's analytic truth (one valid solid, its dimensions, "
                       "features and volume)"],
            "not_judged": ["the product's own requirement check and labels (reported apart)", "drawings, colours, "
                           "assemblies"]}
KIT_SCOPE = {"judged": ["geometry: the kit scorer's automatic checks"],
             "not_judged": ["the kit scorer's manual items (named per grade)", "how the geometry was built"]}

#: family -> its set version, the cases E3 takes (design §4.1) and the reader. ``earlier`` keeps the case lists of the
#: family's earlier set versions, which still pack (their cases' sources never change; a later version only adds cases).
FAMILIES: dict[str, dict[str, Any]] = {
    "kit16": {"version": "0.3.1-turbo", "kind": "part_model", "policy": TURBO,
              "cases": ("B01", "B02", "R03", "R04", "S05", "S06", "C07", "C08", "F09", "F10", "M11", "M12", "X13", "X14",
                        "X15", "X16")},
    "real-ai": {"version": "2026-11-03-turbo", "kind": "part_model", "policy": TURBO,
                "cases": ("AI01", "AI02", "AI03", "AI04", "AI05", "AI06", "AI07", "AI11")},
    "uc-params": {"version": "2026-11-03-turbo", "kind": "part_model", "policy": TURBO,
                  "cases": tuple(f"UC-P{n:02d}" for n in (*range(1, 12), 21, 22, 23))},
    "imported-edits": {"version": "2-turbo", "kind": "part_model", "policy": TURBO,
                       "cases": tuple(f"IE{n:02d}" for n in range(1, 11)),
                       "earlier": {"1-turbo": ("IE01", "IE02", "IE03", "IE04", "IE05")}},
    "seeded-wrong": {"version": "1", "kind": "collab_review", "policy": None, "cases": ("SW01", "SW02", "SW03", "SW04")},
    "smoke": {"version": "1-turbo", "kind": "part_model", "policy": TURBO, "cases": ("SM01",)},
    # P1 slice F: requests that name directions but no axis (option ``orientation``, P1 design §9, §10.3)
    "orientation": {"version": "1-turbo", "kind": "part_model", "policy": TURBO, "cases": ("OR01", "OR02", "OR03", "OR04")},
    # P1 slice H2: multi-feature creates whose first build plausibly fails its own check (P1 design §10.3, prd D12)
    "repair-inducing": {"version": "1-turbo", "kind": "part_model", "policy": TURBO,
                        "cases": tuple(f"RI{n:02d}" for n in range(1, 11))},
}


class Sources:
    """Reads repository files, recording each file's sha256 (the manifest's ``sources``)."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.read_files: dict[str, str] = {}
        graders = repo / "server/eval_graders/SOURCES.json"
        self.vendored = json.loads(graders.read_text(encoding="utf-8"))["files"] if graders.is_file() else {}

    def read(self, rel: str) -> bytes:
        path = self.repo / rel
        if not path.is_file():
            raise PackError(f"missing source {rel}")
        data = path.read_bytes()
        self.read_files[rel] = sha256(data)
        return data

    def frozen(self, rel: str, expected: str | None) -> bytes:
        data = self.read(rel)
        if expected is not None and sha256(data) != expected:
            raise PackError(f"{rel}: sha256 differs from its frozen fixture hash")
        return data

    def grader(self, oracle: str) -> dict[str, Any]:
        """``{id, version, sha256}`` of a vendored oracle (``unified-cad/<path>``), checked against its source."""
        entry = self.vendored.get(oracle)
        if entry is None:
            raise PackError(f"grader {oracle} is not vendored under server/eval_graders")
        data = self.read(entry["source"])
        if sha256(data) != entry["sha256"] or sha256(self.read(f"server/eval_graders/{oracle}")) != entry["sha256"]:
            raise PackError(f"grader {oracle}: the vendored copy differs from its source")
        m = re.search(r'^VERSION\s*=\s*"([^"]+)"', data.decode("utf-8"), re.M)
        return {"id": oracle, "version": m.group(1) if m else None, "sha256": entry["sha256"]}


def _frozen_hashes(fixture: dict[str, Any]) -> dict[str, str]:
    raw = fixture.get("frozen_files") or fixture.get("sha256") or {}
    return {k: (v["sha256"] if isinstance(v, dict) else v) for k, v in raw.items()}


def _request(src: Sources, folder: str, fixture: dict[str, Any], frozen: dict[str, str]) -> bytes:
    """The request text sent: the request file's bytes without the final newline (the families' rule), and, where the
    fixture repeats the text, equal to it."""
    name = fixture.get("request_file") or "request.txt"
    text = src.frozen(f"{folder}/{name}", frozen.get(name)).decode("utf-8")
    sent = text[:-1] if text.endswith("\n") else text
    if isinstance(fixture.get("request_text"), str) and fixture["request_text"].rstrip("\n") != sent:
        raise PackError(f"{folder}: request.txt and fixture.json request_text differ")
    return sent.encode("utf-8")


def _real_ai(src: Sources, keys: tuple[str, ...]) -> tuple[list[Case], list[dict[str, Any]]]:
    cases, graders = [], []
    for key in keys:
        folder = f"{UC}/real-ai/{key}"
        fixture = json.loads(src.read(f"{folder}/fixture.json"))
        frozen = _frozen_hashes(fixture)
        inputs = {"request.txt": _request(src, folder, fixture, frozen)}
        entry, args = "part_create", ["$STEP"]
        if key == "AI11":
            inputs["base.step"] = src.frozen(f"{folder}/base.step", frozen.get("base.step"))
            entry, args = "part_modify", ["$STEP", "out"]
        oracle = f"unified-cad/real-ai/{key}/oracle.py"
        grader = src.grader(oracle)
        graders.append(grader)
        cases.append(Case(key, entry, "ranked", 1, oracle, grader["version"], UC_SCOPE, inputs,
                          {"grader": "unified-cad", "oracle": oracle, "func": "check", "steps": [{"args": args}]}))
    return cases, graders


def _uc_params(src: Sources, keys: tuple[str, ...]) -> tuple[list[Case], list[dict[str, Any]]]:
    results = json.loads(src.read(f"{UC}/params/results.json"))
    data = json.loads(src.frozen(f"{UC}/params/cases.json", results["cases_sha256_now"]))
    by_id = {c["id"]: c for c in data["cases"]}
    oracle = "unified-cad/params/oracle_params.py"
    grader = src.grader(oracle)
    cases = []
    for key in keys:
        c = by_id[key]
        if c.get("follow_up"):
            inputs = {"step1.txt": c["request"].encode("utf-8"), "step2.txt": c["follow_up"].encode("utf-8")}
            steps = [{"args": [key, "s1", "$STEP"]}, {"args": [key, "s2", "$STEP"]}]
            cases.append(Case(key, "part_modify_chain", "ranked", 2, oracle, grader["version"], UC_SCOPE, inputs,
                              {"grader": "unified-cad", "oracle": oracle, "func": "check", "steps": steps}))
        else:
            cases.append(Case(key, "part_create", "ranked", 1, oracle, grader["version"], UC_SCOPE,
                              {"request.txt": c["request"].encode("utf-8")},
                              {"grader": "unified-cad", "oracle": oracle, "func": "check",
                               "steps": [{"args": [key, "s1", "$STEP"]}]}))
    return cases, [grader]


def _kit16(src: Sources, keys: tuple[str, ...]) -> tuple[list[Case], list[dict[str, Any]], dict[str, bytes]]:
    try:
        kit = Kit(src.repo / KIT_ZIP)
        src.read(KIT_ZIP)
        cases = []
        for kid in keys:
            meta = kit.case(kid)
            inputs = {"request.txt": kit.read(f"agent-inputs/{kid}/input.zh.txt")}
            entry = "part_create" if meta["task"] == "create" else "part_modify"
            if entry == "part_modify":
                inputs["base.step"] = kit.read(f"agent-inputs/{kid}/input.step")
                inputs["context.txt"] = CONTEXT_HEADER.encode("utf-8") + kit.read(f"agent-inputs/{kid}/input-parameters.json")
            scorer = scorer_of(kid)
            name = meta.get("name") if isinstance(meta.get("name"), str) and 0 < len(meta["name"]) <= 120 else None
            cases.append(Case(kid, entry, "ranked", 1, f"kit16/{scorer}", meta.get("schema"), KIT_SCOPE, inputs,
                              {"grader": "kit16", "scorer": scorer, "case": kid}, part_name=name))
        files = kit.grading_files()
    except KitError as exc:
        raise PackError(str(exc)) from None
    graders = [{"id": f"kit16/{s}", "version": None, "sha256": sha256(files[script])}
               for s, (script, _, _) in sorted(SCORERS.items())]
    return cases, graders, files


def _new_family(src: Sources, family: str, keys: tuple[str, ...]) -> tuple[list[Case], list[dict[str, Any]]]:
    """The families written for E3 (``imported-edits``, ``seeded-wrong``, ``smoke``) and later (``orientation``,
    ``repair-inducing``): each case folder holds a ``fixture.json`` with its frozen hashes, entry, class, scope and
    oracle call."""
    cases, graders = [], []
    for key in keys:
        folder = f"{UC}/{family}/{key}"
        fixture = json.loads(src.read(f"{folder}/fixture.json"))
        frozen = _frozen_hashes(fixture)
        entry = fixture.get("entry") or fixture.get("operation")
        inputs = {}
        if entry != "review_item":
            inputs["request.txt"] = _request(src, folder, fixture, frozen)
        for name in fixture.get("input_files") or (["base.step"] if entry == "part_modify" else []):
            inputs[name] = src.frozen(f"{folder}/{name}", frozen.get(name))
        oracle = f"unified-cad/{family}/{key}/oracle.py"
        grader = src.grader(oracle)
        graders.append(grader)
        call = fixture.get("oracle_call") or {}
        truth = {"grader": "unified-cad", "oracle": oracle, "func": call.get("func", "check"),
                 "steps": [{"args": call.get("args") or ["$STEP"], "kwargs": call.get("kwargs") or {}}]}
        if "seeded_defect" in fixture:  # the answer a reviewer under test must find: truth, read by the grader only
            truth["seeded_defect"] = fixture["seeded_defect"]
        extra = {k: fixture[k] for k in ("open_items", "boxes") if k in fixture}  # what the reviewer is shown
        cases.append(Case(key, entry, fixture.get("class") or ("reviewer_wrong" if entry == "review_item" else
                                                               "smoke" if family == "smoke" else "ranked"),
                          1, oracle, grader["version"], fixture.get("scope") or {}, inputs, truth,
                          part_name=fixture.get("part_name"), extra=extra))
    return cases, graders


READERS: dict[str, Callable[..., Any]] = {"real-ai": _real_ai, "uc-params": _uc_params}


def versions(family: str) -> tuple[str, ...]:
    """The set versions ``family`` can pack: the current one first, then the earlier ones."""
    spec = FAMILIES[family]
    return (spec["version"], *spec.get("earlier", {}))


def case_set(repo: Path, family: str, *, only: tuple[str, ...] | None = None, version: str | None = None) -> CaseSet:
    """The case set of ``family`` (its current set version, or the earlier ``version``) read from the checkout at
    ``repo`` (every source checked)."""
    if family not in FAMILIES:
        raise PackError(f"unknown family {family!r}")
    spec = FAMILIES[family]
    version = version or spec["version"]
    if version not in versions(family):
        raise PackError(f"unknown version {version!r} of family {family!r}")
    listed = spec["cases"] if version == spec["version"] else spec["earlier"][version]
    keys = tuple(only) if only else listed
    if outside := [k for k in keys if k not in listed]:
        raise PackError(f"cases outside the family's list: {', '.join(outside)}")
    src = Sources(repo)
    kit = None
    if family == "kit16":
        cases, graders, kit = _kit16(src, keys)
    elif family in READERS:
        cases, graders = READERS[family](src, keys)
    else:
        cases, graders = _new_family(src, family, keys)
    uniq = {g["id"]: g for g in graders}
    return CaseSet(family, version, spec["kind"], spec["policy"], src.read_files, list(uniq.values()), cases, kit)
