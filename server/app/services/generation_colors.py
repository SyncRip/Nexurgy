"""Automatic coloring of generated geometry (task 10-27-automatic-coloring design §6, brief §4–§5).

When an AI generation saves a part revision — a definition of an assembly build (modeled, compiled, from a template or
reused) or a single part's model / reconstruct node or agent tool, normal and Turbo alike — and the run's frozen
snapshot turns automatic coloring on, a revision that has no appearance yet gets its first one: the automatic layer
(:func:`appearance.auto_proposals`: the design definition's role, else the ``roles/2`` name rules over its name and
aliases, the product family read from the whole design; no role → neutral ``unknown_role``; and the zones of another
finish on its faces: the design's ``region_roles`` on the ops built for those requirements, else the structural rules
of a shell or cavity), plus the design's explicit color as a manual assignment when — and only when — its quote is the
person's own words; design zones such a body color covers show it and are noted (``design_zones_covered``). The roles a
build reports are those the stored appearance shows, never proposals. A
color whose quote is not in the request is dropped with a diagnostic: an AI cannot promote a guess to a manual color. A
color the design puts on an assembly definition goes to the built root assembly's own layer
(:meth:`Colorer.color_assembly`), the layer a view of the product resolves above its parts. A revision that already has an appearance (inherited, colored by an earlier build
or by a person) is left alone; a snapshot that is off or missing (legacy) writes nothing. Coloring never fails the
build: an error is logged and noted.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from ..appearance import contract as C
from ..appearance import resolve as R
from ..appearance import roles
from ..cad.req_compile import requirement_of
from ..errors import AppError
from ..models import AssemblyRevision, EngineeringSpecVersion, ModelRevision, Part, User
from . import appearance, auto_color

if TYPE_CHECKING:
    from .assistant_tool_inputs import ResolvedDesignPlan

log = logging.getLogger("partroute.appearance")

#: Roles a product of a family is expected to show (scene inventory SC01–SC03): those its design does not model are
#: reported missing, never painted onto another part.
FAMILY_ROLES: dict[str, tuple[str, ...]] = {
    "car": ("car_body", "tire", "rim", "glass", "lamp"),
    "bottle": ("bottle_body", "cap"),
    "shell": ("shell", "inner_wall", "cover"),
}
#: A role whose part also stands for these (a wheel modeled as one solid is its tire and its rim; a housing is the shell).
COVERS: dict[str, tuple[str, ...]] = {"wheel": ("tire", "rim"), "housing": ("shell",)}


@dataclass(frozen=True)
class Look:
    """What the design says about one definition's appearance."""

    names: tuple[str, ...]
    role: str | None = None
    color: dict[str, Any] | None = None
    kind: str = "part"
    #: Requirement id → role of the zone it makes on the part.
    region_roles: Mapping[str, str] = field(default_factory=dict)


@dataclass
class Colorer:
    """The automatic coloring of one generation: its frozen snapshot, the design's looks and the person's words."""

    snapshot: dict[str, Any]
    looks: dict[str, Look]
    #: Product words: the design title, its root and every definition name.
    product: tuple[str, ...]
    #: What the product itself is called (the design title and its root's name): its family says which roles it shows.
    called: tuple[str, ...] = ()
    #: The design's root definition key.
    root: str | None = None
    #: Every human text an explicit color may quote (the request, its constraints and replies, a revision's lineage).
    texts: tuple[str, ...] = ()
    provenance: dict[str, Any] = field(default_factory=dict)
    #: Definition key → its roles (its own, then those its zones show in the stored appearance), for every part revision
    #: seen (painted now or colored before; for :meth:`summary`).
    roles: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Definition key → roles painted in this generation.
    painted: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Revisions whose coloring failed (logged; the build went on).
    failed: list[str] = field(default_factory=list)

    def color(self, db: Session, rev: ModelRevision, key: str | None, user: User) -> list[str]:
        """The first appearance of one saved part revision; notes worth showing on its outcome (empty when none)."""
        try:
            with db.begin_nested():
                return self._color(db, rev, key, user)
        except AppError as exc:
            if exc.code == "appearance_conflict":  # colored meanwhile by someone else: left alone
                return []
            log.warning("automatic coloring of revision %s failed: %s", rev.id, exc.message)
            reason = exc.code
        except Exception as exc:  # noqa: BLE001 - coloring never fails the build
            log.exception("automatic coloring of revision %s failed", rev.id)
            reason = type(exc).__name__
        self.failed.append(str(rev.id))
        return [f"automatic coloring skipped: {reason}"]

    def _color(self, db: Session, rev: ModelRevision, key: str | None, user: User) -> list[str]:
        geom = appearance.part_geometry(db, rev)
        pid = rev.part_id
        look = self.looks.get(key or "") or Look(names=(geom.names[pid],))
        diagnostics: list[dict[str, Any]] = []
        role = _in_vocabulary(look.role)
        if look.role is not None and role is None:
            diagnostics.append({"code": "design_role_unknown", "role": look.role,
                                "detail": f"the design role {look.role!r} is not in {roles.RULE_VERSION}; the name rules decide"})
        proposals = appearance.auto_proposals(geom, names=look.names or (geom.names[pid],), role=role,
                                              region_roles=_design_regions(look, rev, geom, diagnostics), product=self.product)
        proposal = proposals[0]
        if (current := appearance.latest(db, appearance.PART, rev.id)) is not None:  # colored already: what it shows counts
            self.roles[key or str(pid)] = _shown_roles(proposal.role, appearance.items_of(current, geom), geom)
            return []
        manual = self._explicit(look, key, [C.Target(scope="definition-body", part_id=pid)], proposal.role, diagnostics)
        items = R.auto(manual, proposals, geom.index)
        if covered := [p for p in proposals if p.evidence == roles.DESIGN_REGION_ROLE
                       and R.colored_by_person(manual, p.target, geom.index)]:
            diagnostics.append(_covered(covered, manual[0].srgb, rev))
        notes = []
        if proposal.role == roles.UNKNOWN_ROLE and not manual:
            diagnostics.append({"code": "role_missing", "detail": "no role in the design or the name rules; neutral color"})
            notes.append(f"appearance: no role for {look.names[0] if look.names else pid!s}; kept the neutral color "
                         f"{C.NEUTRAL} ({roles.UNKNOWN_ROLE})")
        notes += [f"appearance: {d['detail']}" for d in diagnostics if d["code"] != "role_missing"]
        appearance.save(db, geom, items, expected_seq=0, user_id=user.id, settings_snapshot=self.snapshot,
                        intent={"op": "auto", "via": "generation", "rule_version": roles.RULE_VERSION},
                        provenance={**self.provenance, "definition_key": key, "role": proposal.role,
                                    "role_evidence": proposal.evidence, "diagnostics": diagnostics})
        self.roles[key or str(pid)] = self.painted[key or str(pid)] = _shown_roles(proposal.role, items, geom)
        return notes

    def _explicit(self, look: Look, key: str | None, targets: list[C.Target], role: str | None,
                  diagnostics: list[dict[str, Any]]) -> list[C.Assignment]:
        """The design's color for this definition as manual assignments of ``targets``, only when its quote is the
        person's words."""
        color = look.color
        if not color:
            return []
        quote = str(color.get("quote") or "").strip()
        if not quote or not any(quote in text for text in self.texts):
            diagnostics.append({"code": "design_color_unquoted", "srgb": color.get("srgb"), "quote": quote,
                                "detail": f"design color {color.get('srgb')} dropped: its quote is not the person's words"})
            return []
        srgb, stated = roles.stated_color(quote, str(color.get("srgb") or "") or None)
        if srgb is None:
            diagnostics.append({"code": "design_color_unstated", "srgb": color.get("srgb"), "quote": quote,
                                "detail": f"design color {color.get('srgb')} dropped: the quoted words state no color ({stated})"})
            return []
        return [C.Assignment(target=t, source="manual", srgb=srgb, role=role,
                             intent_id=f"design-color:{self.provenance.get('design_version_id', '')}:{key}",
                             evidence=f"{quote} [{stated}]") for t in targets]

    def color_assembly(self, db: Session, rev: AssemblyRevision, user: User) -> list[dict[str, Any]]:
        """The design's explicit colors on assembly definitions in the built root revision's own layer: the root's as
        its product-default, a sub-assembly's on every built instance of it (occurrence-body), each grounded like a
        part's. A revision that already has an appearance is left alone. Build notes of what was not applied."""
        colored = {k: look for k, look in self.looks.items() if look.kind == "assembly" and look.color}
        if not colored:
            return []
        try:
            with db.begin_nested():
                return self._color_assembly(db, rev, user, colored)
        except AppError as exc:
            if exc.code == "appearance_conflict":
                return []
            log.warning("design colors of assembly revision %s failed: %s", rev.id, exc.message)
            reason = exc.code
        except Exception as exc:  # noqa: BLE001 - coloring never fails the build
            log.exception("design colors of assembly revision %s failed", rev.id)
            reason = type(exc).__name__
        return [{"code": "appearance_skipped", "message": f"assembly design colors skipped: {reason}"}]

    def _color_assembly(self, db: Session, rev: AssemblyRevision, user: User, colored: dict[str, Look]) -> list[dict[str, Any]]:
        from .assemblies import Tree

        if appearance.latest(db, appearance.ASSEMBLY, rev.id) is not None:
            return []
        tree = Tree(db, rev.id)
        paths: dict[str, list[str]] = {}

        def walk(rid: str, prefix: str) -> None:
            for c in tree.children(rid):
                if c.kind == "assembly" and not c.suppressed:
                    paths.setdefault(str(c.meta.get("definition_spec_key")), []).append(prefix + c.instance_id)
                    walk(str(c.child_revision_id), f"{prefix}{c.instance_id}/")

        walk(str(rev.id), "")
        items: list[C.Assignment] = []
        notes: list[dict[str, Any]] = []
        for key, look in sorted(colored.items()):
            diagnostics: list[dict[str, Any]] = []
            targets = ([C.Target(scope="product-default")] if key == self.root
                       else [C.Target(scope="occurrence-body", path=p) for p in paths.get(key, [])])
            if targets:
                items += self._explicit(look, key, targets, None, diagnostics)
            else:
                diagnostics.append({"code": "design_color_unplaced", "srgb": (look.color or {}).get("srgb"),
                                    "detail": f"design color {(look.color or {}).get('srgb')} of {key} dropped: no instance "
                                              "of it is in the built assembly"})
            notes += [{"code": d["code"], "definition": key, "message": f"appearance: {d['detail']}"} for d in diagnostics]
        if items:
            appearance.save(db, appearance.assembly_geometry(db, rev), items, expected_seq=0, user_id=user.id,
                            settings_snapshot=self.snapshot, intent={"op": "assign", "via": "generation", "mode": "merge",
                                                                     "source": "manual"},
                            provenance={**self.provenance, "definition_keys": sorted(colored), "diagnostics": notes})
        return notes

    def summary(self) -> list[dict[str, Any]]:
        """Build notes of the whole product: roles the family it is called by shows that none of its definitions
        shows (never invented). Every definition counts with its own role and the zone roles its stored appearance
        shows (a shell part whose shell op made its inner walls has inner_wall; a zone a stated color covers has none),
        whether painted now or colored before."""
        expected = [r for family in sorted(roles.product_families(self.called)) for r in FAMILY_ROLES.get(family, ())]
        present = {c for rs in self.roles.values() for r in rs for c in (r, *COVERS.get(r, ()))}
        missing = [r for r in dict.fromkeys(expected) if r not in present]
        if not missing or not self.painted:
            return []
        return [{"code": "appearance_roles_missing", "roles": missing,
                 "message": f"no part or zone shows {', '.join(missing)}: those roles are not colored (nothing invented)"}]

    def part_step(self, db: Session, rev: ModelRevision, key: str | None, user: User) -> dict[str, Any] | None:
        """Color the one part a model or reconstruct node / agent tool made: the detail of its ``appearance`` step
        (``ok``, ``roles``, ``notes``), None when there is nothing to say (it already had its appearance)."""
        notes = self.color(db, rev, key, user) + [n["message"] for n in self.summary()]
        if not notes and not self.painted:
            return None
        return {"ok": not self.failed, "roles": sorted({r for rs in self.painted.values() for r in rs}), "notes": notes}


def _texts(names: Iterable[Any]) -> tuple[str, ...]:
    return tuple(str(n) for n in names if isinstance(n, str) and n.strip())


def _shown_roles(role: str | None, items: list[C.Assignment], geom: appearance.Geometry) -> tuple[str, ...]:
    """A part's own role and the roles its faces show under ``items`` (resolved, as a view draws them): a zone that a
    person's or a stated color covers shows that color, not its role."""
    shown = R.resolve_part([R.Layer("part", R.rebind(items, geom.index, geom.fingerprint))], geom.index.drawn[0])
    return tuple(dict.fromkeys(r for r in (role or roles.UNKNOWN_ROLE, *(f["color"]["role"] for f in shown["faces"])) if r))


def _covered(zones: list[C.Assignment], srgb: str, rev: ModelRevision) -> dict[str, Any]:
    """The note for design zones a stated body color covers: they show that color (a person's color comes first)."""
    requirement = {f"op:{op.get('id')}": requirement_of(op) for op in rev.ops or [] if isinstance(op, dict)}
    named = dict.fromkeys(f"{requirement.get(z.target.region) or z.target.region} ({z.role})" for z in zones)
    return {"code": "design_zones_covered", "srgb": srgb, "zones": [{"region": z.target.region, "role": z.role} for z in zones],
            "detail": f"the stated color {srgb} covers the design zones {', '.join(named)}: they show that color"}


def _in_vocabulary(given: str | None) -> str | None:
    role = (given or "").strip().lower()
    return role if role in roles.ROLES else None


def _design_regions(look: Look, rev: ModelRevision, geom: appearance.Geometry,
                    diagnostics: list[dict[str, Any]]) -> dict[str, str]:
    """The design's region roles by the op regions built for their requirements (an op's label names its requirement).
    An unknown role is dropped and a requirement none of whose ops owns a face of this build is noted: neither is placed
    on other faces."""
    faces = geom.index.drawn[0].regions or {}
    out: dict[str, str] = {}
    for req, given in sorted(look.region_roles.items()):
        if (role := _in_vocabulary(given)) is None:
            diagnostics.append({"code": "design_region_role_unknown", "requirement": req, "role": given,
                                "detail": f"the design role {given!r} of {req} is not in {roles.RULE_VERSION}; the region "
                                          "rules decide"})
            continue
        placed = [r for op in rev.ops or [] if isinstance(op, dict) and requirement_of(op) == req
                  and (r := f"op:{op.get('id')}") in faces]
        if not placed:
            diagnostics.append({"code": "design_region_unplaced", "requirement": req, "role": role,
                                "detail": f"the design role {role} of {req} is not colored: no face of this build comes "
                                          f"from {req}"})
        out.update(dict.fromkeys(placed, role))
    return out


def for_spec(version: EngineeringSpecVersion, snapshot: Any, design: ResolvedDesignPlan | None) -> Colorer | None:
    """The colorer of a build of ``version`` (None unless ``snapshot`` turns automatic coloring on): names and aliases
    from the compiled spec; roles, explicit colors and the person's words from ``design``, its authorized design as the
    caller resolved it (None: a spec without a design)."""
    if not auto_color.snapshot_allows_auto(snapshot):
        return None
    try:
        from . import design_spec

        content = version.content or {}
        definitions = [d for d in content.get("definitions") or [] if isinstance(d, dict) and d.get("key")]
        planned: dict[str, dict[str, Any]] = {}
        texts: tuple[str, ...] = ()
        provenance: dict[str, Any] = {"spec_version_id": str(version.id)}
        title = ""
        if design is not None:
            view = design_spec.expand_patterns(design.content.model_dump(mode="json"))  # handed copies of mirrored modules too
            planned = {d["key"]: d for d in view["definitions"]}
            texts = _texts(design_spec.human_texts(design.source_snapshot))
            provenance["design_version_id"] = str(design.ref.version_id)
            title = design.content.title
        looks = {d["key"]: Look(names=_texts([d.get("name"), *(d.get("aliases") or [])]), kind=d.get("kind") or "part",
                                role=(p := planned.get(d["key"]) or {}).get("role"), color=p.get("color"),
                                region_roles=p.get("region_roles") or {})
                 for d in definitions}
        root = next((d for d in definitions if d["key"] == content.get("root")), {})
        called = _texts([title, root.get("name")])
        product = _texts([*called, *(n for look in looks.values() for n in look.names)])
        return Colorer(snapshot=dict(snapshot), looks=looks, product=product, called=called, root=content.get("root"),
                       texts=texts, provenance=provenance)
    except Exception:  # noqa: BLE001 - without its design the build still runs; it is only not colored
        log.exception("automatic coloring of spec version %s is unavailable", version.id)
        return None


def for_part(snapshot: Any, part: Part) -> Colorer | None:
    """The colorer of a single part modeled without a design: its name is all there is (no explicit colors)."""
    if not auto_color.snapshot_allows_auto(snapshot):
        return None
    names = _texts([part.name])
    return Colorer(snapshot=dict(snapshot), looks={"": Look(names=names)}, product=names, called=names)
