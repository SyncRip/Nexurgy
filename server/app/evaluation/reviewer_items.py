"""The reviewer item set: packer and loader (scoring E5 step 9; the task's ``design.md`` §9.1).

The items are the team's (P1): ``validation/unified-cad/reviewer-part/<key>/`` (set version 1, step 8) and
``reviewer-part/v2/<key>/`` (set version 2, the default source), never a live request, packet or reply. Two commands,
run in the API image:

* **Pack** (``python -m app.evaluation.reviewer_items pack [--src <items>] --out <dir>``, :func:`pack`): every item
  folder's files are checked against the sha256 its ``fixture.json`` froze, then the class rules that need no CAD work
  (a ``geometry`` item's twin is a ``right`` item with the same ``request.txt``, ``requirements.json``, ``base.step``
  and check mode); then per item the design §4 packet of the committed STEP: the product check (``revisions.check_step``,
  ``create`` or ``modify`` against ``base.step``), the feature check (``spec.json`` built once: ``F`` needs the build),
  the render manifest's metrics and the two renders (``I1`` views, ``I2`` sections), a change's base metrics; then the
  class rules on what was measured (the product check ``passed`` for ``right`` / ``request`` / ``geometry`` /
  ``natural``, ``failed`` for ``check``; a ``geometry`` item's ``C`` within 0.01, ``F`` and ``B`` equal to its twin's
  and its bounding box within 0.01 mm). Any miss refuses the pack (exit 2) and nothing is written. Then the set's
  floor of errors only the images show: fewer than :data:`MIN_IMAGE_ONLY` ``geometry`` items whose text packet
  measures as their twin's (:func:`image_only`; a declaration in ``fixture.json`` is not read) refuse the pack
  (``too_few_image_only``; set version 1 holds two and is no longer packed). The oracle verdicts
  are not run again: the STEPs are the frozen bytes whose verdicts ``selftest.py`` checks (decision B21). Output
  ``<out>/<family>/<version>/``: ``items/<key>/packet.json`` (the packet as sent in mode ``image``), ``views.png`` (I1),
  ``sections.png`` (I2), ``truth/<key>.json`` (class, expected verdict, what is wrong, for a ``geometry`` item whether
  it measured image-only; never sent) and, written last,
  ``manifest.json`` (format, family, version, kind, the prompt version, the class counts, every file's sha256; no class
  per key). Two packs of the same sources in the same image are byte-equal.
* **Load** (``python -m app.evaluation.reviewer_items load <set dir>``, :func:`load`): every file of the set must be
  listed in its manifest with that sha256 and nothing else may be there (``tampered``); the truth files must give the
  manifest's counts; fewer than :data:`MIN_WRONG` counted wrong items (``request`` + ``geometry`` + ``natural``) are
  refused (``too_few_wrong``); another manifest under a loaded family and version is refused (``version_taken``). The
  files go under ``eval-cases/reviewer/<family>/<version>/`` with ``put`` (no ``blobs`` row, never replaced: a key that
  holds other bytes refuses the load), the manifest last, then one ``eval_reviewer_item_sets`` row. A second load of
  the same manifest adds nothing.

The reviewer-test executor reads an item's packet and images (:func:`read_item`) and the closer the truth
(:func:`read_truth`), each checked against the stored manifest, whose sha256 the set's row holds.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import re
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..storage import blob_store

#: The manifest's format.
FORMAT = "reviewer-item-set/1"
PREFIX = "eval-cases/reviewer/"
MANIFEST = "manifest.json"
#: The item files of a packed set (``I1``, ``I2`` are ``views.png``, ``sections.png``).
PACKET_FILE, IMAGE_FILES = "packet.json", ("views.png", "sections.png")
#: The pass rule needs at least this many counted wrong items (``review_rules.MIN_WRONG``).
MIN_WRONG = 20
#: Product check status each class must have (design §9.1; "passes" is status ``passed``, decision B19).
CLASS_CHECK = {"right": "passed", "check": "failed", "request": "passed", "geometry": "passed", "natural": "passed"}
#: A geometry item's ``C`` against its twin's, and its bounding box (mm).
CHECK_TOLERANCE = BBOX_MM = 0.01
#: The pack refuses a set with fewer ``geometry`` items whose error only the images show (prd Q6, design §9.1; Gate G2
#: finding 1), and the volume share (of the twin's) such an item's ``M`` may differ by.
MIN_IMAGE_ONLY, IMAGE_ONLY_VOLUME_PERCENT = 4, 0.5
FEATURE_POLICY = "standard"
METRIC_KEYS = ("solids", "valid", "faces", "edges", "volume_mm3", "bbox")
#: What a geometry item shares with its twin, file by file (README.md's rule).
TWIN_FILES = ("request.txt", "requirements.json", "base.step")
#: ``case_id`` of an item's jobs: ``uuid5`` of ``<family>/<version>/<key>`` in this namespace.
ITEM_NAMESPACE = uuid.UUID("6f1e9a52-5c1d-4b8e-9d0a-3e2f7c41b5a8")
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class Refused(Exception):
    """A pack or load that is refused: ``code`` and, per item or file, what missed (``detail``)."""

    def __init__(self, code: str, detail: Mapping[str, Any] | Sequence[str] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail if detail is not None else {}


class Unavailable(Exception):
    """A loaded set's file is gone or differs from the manifest (``code``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Item:
    """One packed item: the packet as sent in mode ``image``, its two images (I1, I2) and its truth."""

    key: str
    packet: dict[str, Any]
    images: tuple[bytes, bytes]
    truth: dict[str, Any]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _packet_bytes(packet: Mapping[str, Any]) -> bytes:
    """The packet's compact JSON in its own key order (the order the reviewer reads)."""
    return json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def item_uuid(family: str, version: str, key: str) -> uuid.UUID:
    """The ``case_id`` of an item's reviewer-test jobs."""
    return uuid.uuid5(ITEM_NAMESPACE, f"{family}/{version}/{key}")


def prefix_of(family: str, version: str) -> str:
    return f"{PREFIX}{family}/{version}/"


def counts_of(classes: Iterable[str]) -> dict[str, Any]:
    """``{right, wrong, by_class}``: ``wrong`` is the counted wrong items (the pass rule's ``n``); ``check`` items are
    in ``by_class`` only."""
    from .review_rules import COUNTED_CLASSES

    by_class: dict[str, int] = {}
    for klass in classes:
        by_class[klass] = by_class.get(klass, 0) + 1
    return {"right": by_class.get("right", 0), "wrong": sum(by_class.get(k, 0) for k in COUNTED_CLASSES),
            "by_class": dict(sorted(by_class.items()))}


def _files(key: str) -> tuple[str, ...]:
    return (f"items/{key}/{PACKET_FILE}", *(f"items/{key}/{name}" for name in IMAGE_FILES), f"truth/{key}.json")


# --- sources (the item folders) ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Source:
    key: str
    folder: Path
    fixture: dict[str, Any]

    def read(self, name: str) -> bytes:
        return (self.folder / name).read_bytes()


def read_sources(src: Path) -> dict[str, Source]:
    """The item folders under ``src`` by key, every file checked against its frozen sha256 (``tampered``), one family,
    version and kind (``mixed_set``)."""
    sources: dict[str, Source] = {}
    tampered: dict[str, list[str]] = {}
    for path in sorted(Path(src).glob("*/fixture.json")):
        folder = path.parent
        fixture = json.loads(path.read_text(encoding="utf-8"))
        key = folder.name
        frozen = fixture.get("sha256") if isinstance(fixture.get("sha256"), dict) else {}
        files = {p.name for p in folder.iterdir() if p.is_file()} - {"fixture.json"}
        miss = [] if fixture.get("key") == key and _KEY.match(key) else ["the key differs from the folder"]
        if files != set(frozen):
            miss.append("the files differ from the frozen list")
        miss += [f"{name} differs from its frozen sha256" for name, sha in sorted(frozen.items())
                 if name in files and _sha((folder / name).read_bytes()) != sha]
        if miss:
            tampered[key] = miss
        sources[key] = Source(key=key, folder=folder, fixture=fixture)
    if not sources:
        raise Refused("no_items")
    if tampered:
        raise Refused("tampered", tampered)
    if len({(s.fixture.get("family"), s.fixture.get("set_version"), s.fixture.get("kind"))
            for s in sources.values()}) != 1:
        raise Refused("mixed_set")
    return sources


def static_misses(sources: Mapping[str, Source]) -> dict[str, list[str]]:
    """The class rules that need no CAD work: a known class; a ``geometry`` item's twin is a ``right`` item of the set
    with the same request, requirement list, base and check mode."""
    out: dict[str, list[str]] = {}
    for key, s in sources.items():
        fx, miss = s.fixture, []
        if fx.get("class") not in CLASS_CHECK:
            miss.append(f"unknown class {fx.get('class')!r}")
        elif fx["class"] == "geometry":
            twin = sources.get(str(fx.get("twin")))
            if twin is None:
                miss.append("no twin in the set")
            else:
                if twin.fixture.get("class") != "right":
                    miss.append("the twin is not a right item")
                miss += [f"{name} differs from the twin's" for name in TWIN_FILES
                         if fx["sha256"].get(name) != twin.fixture["sha256"].get(name)]
                if fx.get("check_mode") != twin.fixture.get("check_mode"):
                    miss.append("the check mode differs from the twin's")
        if miss:
            out[key] = miss
    return out


# --- packing ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Measured:
    """What the image measured of one item: its packet (mode ``image``), the images, the check and the metrics."""

    packet: dict[str, Any]
    images: tuple[bytes, bytes]
    check_status: str | None
    metrics: dict[str, Any]


def _evidence(step: bytes) -> Any:
    from ..cad.candidate_evidence import make_candidate_evidence
    from ..services import revisions as rev_svc

    with rev_svc.KERNEL_LOCK:
        return make_candidate_evidence(step)


@functools.lru_cache(maxsize=8)
def _base_metrics(base: bytes) -> dict[str, Any]:
    """A change's base metrics (``B``); cached: a geometry item and its twin share their base."""
    from .review_packet import BASE_METRIC_KEYS

    metrics = _evidence(base).manifest.get("metrics") or {}
    return {k: metrics[k] for k in BASE_METRIC_KEYS if metrics.get(k) is not None}


def measure(s: Source) -> Measured:
    """The design §4 packet of one item from its committed files (raises on a build or render failure)."""
    from ..cad.ops import ModelSpec
    from ..cad.requirements import parse_requirements
    from ..services import revisions as rev_svc
    from . import review_packet

    fx = s.fixture
    step = s.read("item.step")
    base = s.read("base.step") if fx.get("base") else None
    requirements = json.loads(s.read("requirements.json"))
    spec = ModelSpec.model_validate(json.loads(s.read("spec.json")))
    built = rev_svc.build(spec, base if spec.base is not None else None)  # a change of an imported STEP needs its bytes
    if not built.ok or built.artifacts is None or not built.artifacts.step:
        raise RuntimeError(f"{s.key}: spec.json did not build")
    feats = rev_svc.feature_check(spec, built, execution_policy=FEATURE_POLICY)
    report = rev_svc.check_step(step, parse_requirements(requirements), mode=str(fx.get("check_mode") or "create"),
                                prior=base)
    evidence = _evidence(step)
    metrics = evidence.manifest.get("metrics") or {}
    base_metrics = _base_metrics(base) if base is not None else None
    text = s.read("request.txt").decode("utf-8")
    text = text[:-1] if text.endswith("\n") else text
    item_id = item_uuid(str(fx.get("family")), str(fx.get("set_version")), s.key)
    material = review_packet.Material(
        subject_id=item_id, result_id=item_id, text=text, context=None,
        requirements=tuple(r for r in requirements if isinstance(r, dict)), report=report,
        features=(feats or {}).get("status") if feats else "none", base_metrics=base_metrics, step_key="",
        step_sha256=_sha(step))
    packet, _cut = review_packet.part_packet(material, metrics, mode="image")
    images = tuple(evidence.images)
    if len(images) != 2:
        raise RuntimeError(f"{s.key}: the render gave {len(images)} images")
    return Measured(packet=packet, images=(images[0], images[1]), check_status=packet["C"].get("status"),
                    metrics={k: metrics.get(k) for k in METRIC_KEYS if metrics.get(k) is not None})


def _close(a: Any, b: Any, tol: float) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return abs(float(a) - float(b)) <= tol
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k], tol) for k in a)
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        return len(a) == len(b) and all(_close(x, y, tol) for x, y in zip(a, b, strict=True))
    return a == b


def _flat(value: Any) -> list[float]:
    if isinstance(value, dict):
        return [x for k in sorted(value) for x in _flat(value[k])]
    if isinstance(value, list | tuple):
        return [x for v in value for x in _flat(v)]
    return [float(value)] if isinstance(value, int | float) and not isinstance(value, bool) else []


def measured_misses(sources: Mapping[str, Source], measured: Mapping[str, Measured]) -> dict[str, list[str]]:
    """The class rules on what was measured: the product check status of the class; a ``geometry`` item's ``C`` (within
    :data:`CHECK_TOLERANCE`), ``F`` and ``B`` equal to its twin's and its bounding box within :data:`BBOX_MM`."""
    out: dict[str, list[str]] = {}
    for key, s in sources.items():
        klass, m, miss = s.fixture["class"], measured[key], []
        if m.check_status != CLASS_CHECK[klass]:
            miss.append(f"product check {m.check_status}, want {CLASS_CHECK[klass]}")
        if klass == "geometry":
            t = measured[str(s.fixture["twin"])]
            if not _close(m.packet["C"], t.packet["C"], CHECK_TOLERANCE):
                miss.append("the check items differ from the twin's")
            for block in ("F", "B"):
                if m.packet.get(block) != t.packet.get(block):
                    miss.append(f"{block} differs from the twin's")
            a, b = _flat(m.metrics.get("bbox")), _flat(t.metrics.get("bbox"))
            if not a or len(a) != len(b) or max(abs(x - y) for x, y in zip(a, b, strict=True)) > BBOX_MM:
                miss.append("the bounding box differs from the twin's")
        if miss:
            out[key] = miss
    return out


def _within(a: Any, b: Any, tol: float) -> bool:
    fa, fb = _flat(a), _flat(b)
    return bool(fa) and len(fa) == len(fb) and max(abs(x - y) for x, y in zip(fa, fb, strict=True)) <= tol


def image_only(m: Measured, t: Measured) -> bool:
    """Whether a ``geometry`` item's error shows only in the images: its packet as sent in mode ``text`` equals its
    twin's in every block (``Q``, ``X``, ``R``, ``F``, ``B``; ``M``'s solids, validity, faces and edges) except
    ``M``'s volume (within :data:`IMAGE_ONLY_VOLUME_PERCENT` % of the twin's) and bounding box (within :data:`BBOX_MM`)
    and ``C`` (within :data:`CHECK_TOLERANCE`)."""
    from .review_packet import in_mode

    a, b = in_mode(m.packet, "text"), in_mode(t.packet, "text")
    if a.keys() != b.keys():
        return False
    for block, value in a.items():
        if block == "C":
            same = _close(value, b[block], CHECK_TOLERANCE)
        elif block == "M":
            mine, theirs = dict(value), dict(b[block])
            v, tv = mine.pop("volume_mm3", None), theirs.pop("volume_mm3", None)
            box, their_box = mine.pop("bbox", None), theirs.pop("bbox", None)
            same = (mine == theirs and _within(box, their_box, BBOX_MM) and isinstance(v, int | float)
                    and isinstance(tv, int | float) and tv > 0
                    and abs(v - tv) <= IMAGE_ONLY_VOLUME_PERCENT / 100.0 * tv)
        else:
            same = value == b[block]
        if not same:
            return False
    return True


def image_only_keys(sources: Mapping[str, Source], measured: Mapping[str, Measured]) -> list[str]:
    """The ``geometry`` items that measure image-only against their twin (:func:`image_only`), sorted."""
    return sorted(key for key, s in sources.items() if s.fixture["class"] == "geometry"
                  and image_only(measured[key], measured[str(s.fixture["twin"])]))


def truth_of(s: Source, image_only_: bool | None = None) -> dict[str, Any]:
    fx = s.fixture
    truth = {"key": s.key, "class": fx["class"], "expected": "pass" if fx["class"] == "right" else "fail",
             "twin": fx.get("twin"), "what": fx.get("what"), "source_id": fx.get("source_id")}
    return {**truth, "image_only": bool(image_only_)} if fx["class"] == "geometry" else truth


def default_sources() -> Path:
    """The current set version's item folders (version 2; version 1's stay at ``reviewer-part/<key>/``)."""
    from ..config import SERVER_DIR

    return SERVER_DIR.parent / "validation" / "unified-cad" / "reviewer-part" / "v2"


def pack(src: Path, out: Path) -> tuple[Path, str]:
    """Pack the items under ``src`` into ``<out>/<family>/<version>/``; the set's folder and its manifest's sha256.
    :class:`Refused` (nothing written) on a tampered source or a class miss."""
    sources = read_sources(src)
    first = next(iter(sources.values())).fixture
    family, version = str(first["family"]), str(first["set_version"])
    folder = Path(out) / family / version
    if folder.exists() and any(folder.iterdir()):
        raise Refused("out_not_empty", [str(folder)])
    misses = static_misses(sources)
    if misses:
        raise Refused("class_miss", misses)
    measured = {key: measure(s) for key, s in sources.items()}
    misses = measured_misses(sources, measured)
    if misses:
        raise Refused("class_miss", misses)
    only = image_only_keys(sources, measured)
    if len(only) < MIN_IMAGE_ONLY:
        raise Refused("too_few_image_only", {"image_only": only, "minimum": MIN_IMAGE_ONLY})
    items = [Item(key=key, packet=m.packet, images=m.images, truth=truth_of(sources[key], key in only))
             for key, m in measured.items()]
    return write_set(out, family=family, version=version, kind=str(first["kind"]), items=items)


def write_set(out: Path, *, family: str, version: str, kind: str, items: Sequence[Item],
              prompt_version: str | None = None) -> tuple[Path, str]:
    """Write a packed set (the item files, the truth, the manifest last) into ``<out>/<family>/<version>/``, which must
    be empty or absent; the folder and the manifest's sha256."""
    from ..ai.peer_review import PROMPT_VERSION
    from .review_packet import PACKET_VERSION

    if not _NAME.match(family) or not _NAME.match(version):
        raise Refused("format", ["family and version are 1-40 of a-z 0-9 . _ -"])
    folder = Path(out) / family / version
    if folder.exists() and any(folder.iterdir()):
        raise Refused("out_not_empty", [str(folder)])
    files: dict[str, bytes] = {}
    for it in sorted(items, key=lambda i: i.key):
        if not _KEY.match(it.key):
            raise Refused("format", [f"item key {it.key!r}"])
        packet_file, views, sections, truth_file = _files(it.key)
        files[packet_file] = _packet_bytes(it.packet)
        files[views], files[sections] = it.images
        files[truth_file] = _json(it.truth)
    manifest = {"format": FORMAT, "family": family, "version": version, "kind": kind,
                "prompt_version": prompt_version or PROMPT_VERSION, "packet_version": PACKET_VERSION,
                "counts": counts_of(it.truth["class"] for it in items), "items": sorted(it.key for it in items),
                "files": {path: _sha(data) for path, data in sorted(files.items())}}
    for path, data in sorted(files.items()):
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    data = _json(manifest)
    (folder / MANIFEST).write_bytes(data)
    return folder, _sha(data)


# --- loading ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PackedSet:
    manifest: dict[str, Any]
    manifest_bytes: bytes
    files: dict[str, bytes]
    truth: dict[str, dict[str, Any]]

    @property
    def sha256(self) -> str:
        return _sha(self.manifest_bytes)


def _classes_ok(truth: Mapping[str, Any]) -> bool:
    klass = truth.get("class")
    return klass in CLASS_CHECK and truth.get("expected") == ("pass" if klass == "right" else "fail")


def read_set(folder: Path) -> PackedSet:
    """A packed set read and checked (see the module doc); :class:`Refused` otherwise."""
    from ..models import EVAL_KINDS

    folder = Path(folder)
    try:
        manifest_bytes = (folder / MANIFEST).read_bytes()
        manifest = json.loads(manifest_bytes)
    except (OSError, ValueError):
        raise Refused("no_manifest") from None
    listed = manifest.get("files") if isinstance(manifest, dict) else None
    if (not isinstance(listed, dict) or manifest.get("format") != FORMAT or manifest.get("kind") not in EVAL_KINDS
            or not _NAME.match(str(manifest.get("family"))) or not _NAME.match(str(manifest.get("version")))
            or not isinstance(manifest.get("items"), list) or not isinstance(manifest.get("prompt_version"), str)):
        raise Refused("format")
    present = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()} - {MANIFEST}
    files: dict[str, bytes] = {}
    bad = sorted(present.symmetric_difference(listed))
    for path in sorted(present & set(listed)):
        files[path] = (folder / path).read_bytes()
        if _sha(files[path]) != listed[path]:
            bad.append(path)
    if bad:
        raise Refused("tampered", sorted(bad))
    keys = [str(k) for k in manifest["items"]]
    if len(set(keys)) != len(keys) or set(listed) != {p for k in keys for p in _files(k)}:
        raise Refused("format", ["the files are not the items' files"])
    truth: dict[str, dict[str, Any]] = {}
    for key in keys:
        try:
            truth[key] = json.loads(files[f"truth/{key}.json"])
        except ValueError:
            raise Refused("format", [f"truth/{key}.json"]) from None
        if not isinstance(truth[key], dict) or not _classes_ok(truth[key]):
            raise Refused("format", [f"truth/{key}.json"])
    counts = counts_of(t["class"] for t in truth.values())
    if counts != manifest.get("counts"):
        raise Refused("counts_mismatch", {"manifest": manifest.get("counts"), "truth": counts})
    if counts["wrong"] < MIN_WRONG:
        raise Refused("too_few_wrong", {"wrong": counts["wrong"], "minimum": MIN_WRONG})
    return PackedSet(manifest=manifest, manifest_bytes=manifest_bytes, files=files, truth=truth)


def _content_type(path: str) -> str:
    return "image/png" if path.endswith(".png") else "application/json"


def load(db: Any, folder: Path, *, actor: Any = None) -> dict[str, Any]:
    """Load a packed set (module doc) in the caller's transaction: its files under ``eval-cases/reviewer/`` and one
    ``eval_reviewer_item_sets`` row; ``{loaded, id, family, version, kind, items, counts, manifest_sha256}``
    (``loaded`` false: the same manifest was loaded before). :class:`Refused` otherwise."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from ..models import EvalReviewerItemSet

    packed = read_set(folder)
    m = packed.manifest
    family, version = str(m["family"]), str(m["version"])

    def outcome(row_id: Any, loaded: bool) -> dict[str, Any]:
        return {"loaded": loaded, "id": str(row_id), "family": family, "version": version, "kind": m["kind"],
                "items": len(m["items"]), "counts": m["counts"], "manifest_sha256": packed.sha256}

    def existing() -> Any:
        return db.execute(select(EvalReviewerItemSet.id, EvalReviewerItemSet.manifest_sha256).where(
            EvalReviewerItemSet.family == family, EvalReviewerItemSet.version == version)).first()

    found = existing()
    if found is not None:
        if found.manifest_sha256 != packed.sha256:
            raise Refused("version_taken", {"family": family, "version": version})
        return outcome(found.id, False)
    prefix = prefix_of(family, version)
    store = blob_store()
    for path, data in [*sorted(packed.files.items()), (MANIFEST, packed.manifest_bytes)]:
        store.put(prefix + path, data, _content_type(path))
        if _sha(store.get(prefix + path)) != _sha(data):
            raise Refused("stored_differs", [path])
    loader = {"loader_kind": "human", "loader_user_id": actor.id} if actor is not None else {}
    new = db.execute(pg_insert(EvalReviewerItemSet).values(
        id=uuid.uuid4(), kind=m["kind"], family=family, version=version, manifest_sha256=packed.sha256,
        prompt_version=m["prompt_version"], counts=m["counts"], blob_prefix=prefix, **loader)
        .on_conflict_do_nothing(constraint="uq_eval_reviewer_item_sets_family_version")
        .returning(EvalReviewerItemSet.id)).scalar_one_or_none()
    if new is not None:
        return outcome(new, True)
    found = existing()  # another loader inserted it meanwhile
    if found is None or found.manifest_sha256 != packed.sha256:
        raise Refused("version_taken", {"family": family, "version": version})
    return outcome(found.id, False)


def current_set(db: Any, kind: str) -> Any:
    """The current item set of ``kind``: the newest unarchived one; None when there is none."""
    from sqlalchemy import select

    from ..models import EvalReviewerItemSet

    s = EvalReviewerItemSet
    return db.scalar(select(s).where(s.kind == kind, s.archived_at.is_(None))
                     .order_by(s.loaded_at.desc(), s.id.desc()).limit(1))


# --- reading a loaded set (the reviewer test) -------------------------------------------------------------------------

def read_manifest(prefix: str, manifest_sha256: str) -> dict[str, Any]:
    """The stored manifest of a loaded set, checked against the row's sha256; :class:`Unavailable` otherwise."""
    try:
        data = blob_store().get(prefix + MANIFEST)
    except FileNotFoundError:
        raise Unavailable("item_set_gone") from None
    if _sha(data) != manifest_sha256:
        raise Unavailable("item_set_mismatch")
    return json.loads(data)


def _stored(prefix: str, manifest: Mapping[str, Any], path: str) -> bytes:
    want = (manifest.get("files") or {}).get(path)
    if want is None:
        raise Unavailable("item_unknown")
    try:
        data = blob_store().get(prefix + path)
    except FileNotFoundError:
        raise Unavailable("item_gone") from None
    if _sha(data) != want:
        raise Unavailable("item_mismatch")
    return data


def read_item(prefix: str, manifest: Mapping[str, Any], key: str) -> tuple[dict[str, Any], tuple[bytes, bytes]]:
    """One item's packet (mode ``image``) and images, each checked against ``manifest``. Never its truth."""
    packet_file, views, sections, _truth = _files(key)
    packet = json.loads(_stored(prefix, manifest, packet_file))
    return packet, (_stored(prefix, manifest, views), _stored(prefix, manifest, sections))


def read_truth(prefix: str, manifest: Mapping[str, Any], keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The truth of ``keys`` (the closer's read, after every item was judged)."""
    return {key: json.loads(_stored(prefix, manifest, f"truth/{key}.json")) for key in keys}


# --- the command ------------------------------------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    """``pack [--src DIR] --out DIR`` / ``load DIR``: one JSON line; exit 0, or 2 when refused
    (``{refused, detail}``)."""
    parser = argparse.ArgumentParser(prog="python -m app.evaluation.reviewer_items")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pack", help="pack the reviewer items into a set folder")
    p.add_argument("--src", type=Path, default=None, help="the item folders (default: the checkout's reviewer-part/v2)")
    p.add_argument("--out", type=Path, required=True)
    q = sub.add_parser("load", help="load a packed set into the blob store and eval_reviewer_item_sets")
    q.add_argument("dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            folder, sha = pack(args.src or default_sources(), args.out)
            manifest = json.loads((folder / MANIFEST).read_bytes())
            out: dict[str, Any] = {"set": str(folder), "manifest_sha256": sha, "counts": manifest["counts"],
                                   "items": len(manifest["items"])}
        else:
            from ..db import session_scope

            with session_scope() as db:
                out = load(db, args.dir)
    except Refused as exc:
        print(json.dumps({"refused": exc.code, "detail": exc.detail}, ensure_ascii=False, sort_keys=True))
        return 2
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - the command
    sys.exit(main())
