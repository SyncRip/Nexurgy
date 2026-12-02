"""The case-set bundle: manifest schema ``eval-case-set/1``, its value lists and the deterministic writer (E3 design §3.6,
§4.3). Standard library only.

A bundle is a tree ``<family>/<version>/`` with ``manifest.json``, ``cases/<key>/inputs/*`` (what the model is given),
``cases/<key>/truth/truth.json`` (the grader call, read by the grader only) and, for the kit, ``kit/``; it is written as a
directory and as a ``.tar.gz`` whose bytes depend on the sources only (sorted entries, zero times and owners).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "eval-case-set/1"
CASE_ENTRIES = ("part_create", "part_modify", "part_modify_chain", "recognition_page", "collab_review", "review_item",
                "whole_flow")
#: The entries ``design()`` runs (the benchmark command runs only these).
DESIGN_ENTRIES = ("part_create", "part_modify", "part_modify_chain")
CASE_CLASSES = ("ranked", "reviewer_right", "reviewer_wrong", "smoke", "imported")
PART_NAME_MAX = 120


class PackError(Exception):
    """A refusal of the packer: nothing is written (the command exits 2)."""


@dataclass
class Case:
    key: str
    entry: str
    klass: str
    steps: int
    grader: str  # grader id (a vendored oracle path under eval_graders, or kit16/<scorer>)
    grader_version: str | None
    scope: dict[str, Any]
    inputs: dict[str, bytes]
    truth: dict[str, Any]
    part_name: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # family facts that are not truth (e.g. declared open items)


@dataclass
class CaseSet:
    family: str
    version: str
    kind: str
    execution_policy: str | None
    sources: dict[str, str]  # source path (repository-relative) -> sha256, every source read
    graders: list[dict[str, Any]]  # [{id, version, sha256}]
    cases: list[Case]
    kit: dict[str, bytes] | None = None  # path under kit/ -> bytes (kit16 only)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: Any) -> bytes:
    """The JSON bytes every hash of this package is taken over: sorted keys, no spaces, UTF-8."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def check_case(case: Case) -> None:
    if case.entry not in CASE_ENTRIES:
        raise PackError(f"{case.key}: unknown entry {case.entry!r}")
    if case.klass not in CASE_CLASSES:
        raise PackError(f"{case.key}: unknown class {case.klass!r}")
    if not (case.scope or {}).get("judged"):
        raise PackError(f"{case.key}: a case without scope.judged")
    if case.part_name is not None and not 0 < len(case.part_name) <= PART_NAME_MAX:
        raise PackError(f"{case.key}: part_name must be 1-{PART_NAME_MAX} characters")
    if case.entry == "part_modify_chain" and case.steps < 2:
        raise PackError(f"{case.key}: a chain has at least two steps")


def tree(case_set: CaseSet, created_by: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, Any]]:
    """``{path under <family>/<version>/: bytes}`` of the bundle and its manifest."""
    files: dict[str, bytes] = {}
    entries = []
    keys = [c.key for c in case_set.cases]
    if len(set(keys)) != len(keys):
        raise PackError("duplicate case keys")
    for case in sorted(case_set.cases, key=lambda c: c.key):
        check_case(case)
        base = f"cases/{case.key}"
        inputs = {}
        for name, data in sorted(case.inputs.items()):
            files[f"{base}/inputs/{name}"] = data
            inputs[name] = sha256(data)
        truth_bytes = canonical(case.truth)
        files[f"{base}/truth/truth.json"] = truth_bytes
        entry = {"key": case.key, "entry": case.entry, "class": case.klass, "steps": case.steps, "grader": case.grader,
                 "grader_version": case.grader_version, "scope": case.scope, "inputs": inputs,
                 "truth": {"truth.json": sha256(truth_bytes)}}
        if case.part_name is not None:
            entry["part_name"] = case.part_name
        if case.extra:
            entry["extra"] = case.extra
        entries.append(entry)
    for path, data in sorted((case_set.kit or {}).items()):
        files[f"kit/{path}"] = data
    manifest = {"schema": SCHEMA, "family": case_set.family, "version": case_set.version, "kind": case_set.kind,
                "execution_policy": case_set.execution_policy, "created_by": created_by,
                "sources": dict(sorted(case_set.sources.items())),
                "graders": sorted(case_set.graders, key=lambda g: g["id"]),
                "kit": ({p: sha256(b) for p, b in sorted(case_set.kit.items())} if case_set.kit else None),
                "cases": entries}
    files["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=1, ensure_ascii=False).encode("utf-8") + b"\n"
    return files, manifest


def write(files: dict[str, bytes], family: str, version: str, out: Path) -> tuple[Path, Path, str]:
    """Write the tree under ``out/<family>/<version>/`` and ``out/<family>-<version>.tar.gz``; (tree, archive, archive
    sha256). Refuses an existing tree or archive."""
    root = out / family / version
    archive = out / f"{family}-{version}.tar.gz"
    if root.exists() or archive.exists():
        raise PackError(f"{root} or {archive} already exists; use a new directory")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        dirs = sorted({str(Path(p).parent) for p in files} - {"."})
        names = sorted({f"{family}", f"{family}/{version}"} | {f"{family}/{version}/{d}" for d in _all_parents(dirs)})
        for name in names:
            info = tarfile.TarInfo(name)
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(info)
        for path in sorted(files):
            info = tarfile.TarInfo(f"{family}/{version}/{path}")
            info.size, info.mode = len(files[path]), 0o644
            tar.addfile(info, io.BytesIO(files[path]))
    data = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=data, mtime=0) as gz:
        gz.write(raw.getvalue())
    out.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    archive.write_bytes(data.getvalue())
    return root, archive, sha256(data.getvalue())


def _all_parents(dirs: list[str]) -> set[str]:
    out: set[str] = set()
    for d in dirs:
        parts = Path(d).parts
        out |= {"/".join(parts[: i + 1]) for i in range(len(parts))}
    return out


def read_manifest(root: Path) -> dict[str, Any]:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema") != SCHEMA:
        raise PackError(f"unknown manifest schema {manifest.get('schema')!r}")
    return manifest


def verify_tree(root: Path) -> dict[str, Any]:
    """The manifest of an unpacked bundle after every listed file's sha256 is checked (``bundle_mismatch`` otherwise)."""
    manifest = read_manifest(root)
    for case in manifest["cases"]:
        for part in ("inputs", "truth"):
            for name, digest in case[part].items():
                path = root / "cases" / case["key"] / part / name
                if not path.is_file() or sha256(path.read_bytes()) != digest:
                    raise PackError(f"bundle_mismatch: {case['key']}/{part}/{name}")
    for name, digest in (manifest.get("kit") or {}).items():
        path = root / "kit" / name
        if not path.is_file() or sha256(path.read_bytes()) != digest:
            raise PackError(f"bundle_mismatch: kit/{name}")
    return manifest
