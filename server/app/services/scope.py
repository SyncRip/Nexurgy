"""Request scope ``scope/1``: what a main-agent request is understood to ask, decided before its first write
(task 11-05-intent-scope-delivery, parent design §3; IS-R01 … R06, IS-R09; RD-S07, RD-A01, RD-A04, RD-A05, RD-A09).

The main agent declares the scope with the ``declare_scope`` tool (``services/orchestrator_tools.py``); :func:`declare`
validates it deterministically and stores it on the human request's root turn as ``request["scope"]`` (one per request;
a woken turn reads its root's). The write tools :data:`SCOPED_TOOLS` refuse with ``scope_required`` until it exists
(:func:`require`; main-agent turns only — workspace and workflow entries are not gated). The stored shape is exactly the
parent design's ``scope/1``::

    {fidelity, fidelity_basis, product_intent, structure, structure_basis,
     components: [{name, role, count, separate, basis}], topology,
     scale: {overall_mm, basis}, orientation: {front, up} | None, thickness_mm, material: {value, source, quote},
     deliverables: {item: {state, source, quote}},
     names: {assembly, parts: {component: name}, instances: [name]},
     reuse: [{part_id, revision_id, binding, ref, label, component?}], reuse_only, omitted, assumptions,
     capability: {verdict, missing}, enhancement_id, named: [{kind, quote, to, reason, state?}],
     lineage: [{operation_id, message_id}]}

(``lineage``, K15 / P08: the earlier requests of the person whose decisions the scope inherits — :func:`request_chain`
over what the request works on: its target, or the part its writes name (:func:`bind_part`). Exclusions are inherited
always, inclusions when it models the object again (:func:`inherit`); its own words — read by the resolver, or quoted
by the AI in ``named`` with a ``state`` — win in its own scope, the next version. A deliverable an inherited request
decided carries its ``origin`` {operation_id, message_id}. Absent on older scopes.)

(``component``: the declared component a reused revision fills, which must name one of ``components``; the delivery's
scope check counts that component by the revision. ``product_intent`` — ``whole_product`` | ``part`` | ``one_piece`` |
None for a declaration without it — each component's ``basis`` and ``named`` were added by CAP-01; a reader treats
them as optional. ``names.instances`` (RC-01, D2): the instance names the person requested, literal like the other
names; each is the name of exactly one design instance and of one saved component — absent on older scopes.
``orientation`` / ``thickness_mm`` / ``material`` (RC-05, D5 / D6) are absent on older scopes.)

Structured values (RC-05, D5): ``scale_mm`` [L, W, H] in mm, ``orientation`` (front and up axes, each one of ±X / ±Y /
±Z of the model frame, Z up) and ``thickness_mm`` (a solid's; a surface is never thickened) the person chose on the
scope card (``request["scope_choices"]``, validated at the send: 422 before any write) win over their words: the stored
scope carries the choice, and where the AI declared another value from the words a conflict line names both. Material
(D6): ``{value, source, quote}`` — ``choice`` (the scope card), ``user_text`` (the AI quotes the person's words
literally), ``ai_assumption`` (the AI's own value) or ``unknown``; an assumed or unknown material is disclosed by a
decision line and is never a value the person required.

``named`` (CAP-01, A01-06 / A01-10) is the AI's record of what the person named — each product, component and
constraint (``kind``) with their exact words (``quote``) — and where it went (``to``): a declared component's name, a
scope field (:data:`NAMED_FIELDS`; ``structure`` is the result as a whole) or ``omitted`` with its ``reason`` (also
listed under ``omitted``). The request's final intent-coverage table is built from it
(:mod:`app.services.intent_coverage`).

plus ``reuse_result: {built, reused, exact, bindings}`` once an assembly build of the request knows it
(:func:`record_reuse_result`). A failed reuse binding is kept in ``reuse`` with ``binding: "failed"`` and its ``reason``.

The AI decides structure, topology and ``reuse_only`` and records its basis. Word rules over the person's own words
(the request chain's texts, then the request text and their pinned constraints, oldest first; never a tool description)
never refuse a scope: where
the words suggest otherwise (:func:`warnings`) a decision line quoting them and the AI's basis is added to
``assumptions``, so the scope card shows both:

- structure (decision D5): separate-then-join words ("分别建模再装配", "as separate parts", "make it an assembly" — not a
  bare "assembly" / "装配体", which may name what a part is for) or two or more components the person named, against a
  ``single_part`` scope; one-piece words against an ``assembly`` scope;
- topology: open-surface words that are not negated ("零厚度", "open surface"; not "不要开放曲面", "not an open surface")
  against a ``solid`` scope.

Whole products (CAP-01, Plan A): a scope the AI itself reads as a whole product (``product_intent: whole_product``) but
declares as one part, with no structured structure choice, no one-piece words of the person and no edit of existing
objects, is answered once per request with a ``scope_invalid`` problem asking for the component plan or a stated reason
(:func:`whole_product_review`; details ``{"asked": "structure", …}``). The refusal stores nothing, so "once" is read
from the request's step log (:func:`_asked`); a second single-part declaration is stored, with a decision line
next to its basis. The same way (``asked: named``, :func:`named_review`), a named product or component that reaches no
declared component, or a named constraint that reaches neither a component nor a scope field, and is not omitted with a
reason is asked once: a consistency check between the declared fields only, never a reading of the person's words.

Refused (422 ``scope_invalid``, nothing stored) are only what can be verified: a structured choice
(``request["scope_choices"]``: structure, fidelity, topology) the scope contradicts, a requested name or material quote
that is not literally in the person's words (it becomes the saved name), a thickness on a surface scope and malformed
decision lines. ``needs`` outside the live
vocabulary (free names such as "open_surface") are dropped with a decision line in ``assumptions`` (:func:`warnings`),
never refused; the topology states what they meant. And deterministically:

- deliverables: :func:`app.services.deliverables.resolve` (structured choice > zh / en words > project default, which
  a surface result does not get: its drawings are refused), an exclusion in the person's own words is honoured by every
  tool; a choice against their words and an exclusion naming one of several separate components (D4: not for the whole
  request) are decision lines quoting the words;
- reuse: every reused revision is named by the person (in the text, or as a request reference) and resolves to one
  exact ready revision with its stored STEP (:func:`bind`). ``reuse_only`` is the flag, or "do not rebuild / otherwise
  stop" words with at least one reuse reference (a declared one, or an id in the text of a part or revision); then the
  part / revision ids the person wrote are bound too and any failed binding stops the request before its first write
  (``reuse_binding_failed``; it stays stopped for the rest of the request);
- capability: the declared topology and needs against the live op catalogue (:mod:`app.cad.capabilities`) and, for
  surface bodies, the CAD workers' capability table (an assembly of surface parts is ``surface_assembly``: assemblies
  take solids only); ``unsupported`` refuses every write until the request declares a
  scope that is supported (``capability_unsupported``, naming what is missing and the alternative) — so no record is
  created before the refusal.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from cad_engines import protocol

from ..errors import AppError, conflict
from ..models import AiOperation, ModelRevision, Part, User
from . import deliverables

FIDELITIES = ("display_concept", "functional_concept", "engineering")
STRUCTURES = ("single_part", "assembly")
TOPOLOGIES = ("solid", "surface", "mixed")
#: What the request names (CAP-01): a whole product made of components, one part of a product, or one piece asked for.
PRODUCT_INTENTS = ("whole_product", "part", "one_piece")
#: The structured choices a declared scope must equal (``request["scope_choices"]``; deliverables go to the resolver).
CHOSEN = ("structure", "fidelity", "topology")
#: The structured values a person may choose (RC-05, D5 / D6): the choice wins over the words and the AI's reading.
VALUE_CHOICES = ("scale_mm", "orientation", "thickness_mm", "material")
#: BHD1 WP02 (C06): the result facts a named sub-condition may go to — each evaluated on the request's current revision
#: by the coverage table (``intent_coverage``): the target held in full, its instances installed, each engineering check,
#: and every delivered file the model itself carries (STEP of each level, the BOM) or the delivery package.
RESULT_TARGETS = ("coverage", "placement", "checks.interference", "checks.dof", "checks.placement_geometry",
                  "deliverables.assembly_step", "deliverables.part_step", "deliverables.subassembly_step", "deliverables.bom",
                  "deliverables.delivery")
#: The scope fields a named item may go to besides a declared component (``named[].to``; CAP-01, A01-06).
NAMED_FIELDS = ("structure", "fidelity", "topology", "scale", "orientation", "thickness_mm", "material", "names", "reuse",
                *(f"deliverables.{i}" for i in deliverables.ITEMS), *RESULT_TARGETS)
#: C06: the deliverable / requirement nouns a quote may name and the targets each needs one of (``needs_split``). Only the
#: once-asked named review reads them (never a gate: a second declaration passes, the gap recorded on the item).
SPLIT_NOUNS: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = tuple((noun, re.compile(pattern, re.IGNORECASE), targets) for noun, pattern, targets in (
    ("STEP", r"(?<![A-Za-z])STEP(?![A-Za-z])|\bstep\s+files?\b", ("deliverables.assembly_step", "deliverables.part_step", "deliverables.subassembly_step")),
    ("BOM", r"(?<![A-Za-z])BOM(?![A-Za-z])|物料清单|明细表", ("deliverables.bom",)),
    ("交付包", r"交付包|交付物|\bdelivery\s+(?:package|bundle)\b", ("deliverables.delivery",)),
    ("图纸", deliverables.NOUN_PATTERNS["drawings"], ("deliverables.drawings",)),
    ("定位", r"定位(?![孔销块面槽])|\bplacement\b", ("placement", "checks.placement_geometry")),
    ("检查", r"检查|干涉|校核|\bchecks?\b|\binterference\b", ("checks.interference", "checks.dof", "checks.placement_geometry")),
    ("完整", r"(?:完整|全部|所有)\S{0,6}?(?:装配|零件|总装|部件)|\bcomplete\s+assembly\b|\ball\s+(?:the\s+)?(?:target\s+)?parts\b", ("coverage",)),
))


def named_targets(n: Mapping[str, Any]) -> list[str]:
    """The targets of a named item: its ``to`` (one, or the list a compound requirement maps to, C06)."""
    to = n.get("to")
    return [str(t) for t in to] if isinstance(to, (list, tuple)) else [str(to or "")]


def needs_split(n: Mapping[str, Any]) -> list[str]:
    """C06: the deliverable / requirement nouns of a named item's quote (:data:`SPLIT_NOUNS`) none of its targets carries
    — a compound requirement mapped to fewer sub-conditions than it names. Empty for an omitted item."""
    targets = set(named_targets(n))
    if "omitted" in targets:
        return []
    quote = str(n.get("quote") or "")
    return [noun for noun, pattern, wanted in SPLIT_NOUNS if pattern.search(quote) and not targets & set(wanted)]
#: The main agent's write tools that need the request's scope first.
SCOPED_TOOLS = frozenset({"plan_design", "create_part", "create_model", "modify_model", "create_assembly"})
#: Surface-body operations (parent design §4.2; the protocol's list, cad_engines/protocol.py). A surface / mixed
#: topology or one of these needs them in the live op catalogue and on an available CAD worker.
SURFACE_OPS = frozenset(protocol.SURFACE_OPS)
#: Surface operations that also name an edit of a solid ("thicken the wall", "fill the pocket"): in a solid scope they
#: are that edit, not a surface body.
SOLID_READINGS = frozenset({"thicken", "fill"})
#: What can be offered instead of a missing capability (never substituted silently: only when the person asks for it).
ALTERNATIVES = {"surface_bodies": "a thin solid with a stated thickness (a different result: only if the person asks for it)",
                "surface_assembly": "one surface part, or an assembly of solids (a different result: only if the person asks for it)"}

#: Separate-then-join words (a bare "assembly" / "装配体" is no such word: "a bracket for the pump assembly").
_SEPARATE = re.compile(
    r"分别(?:建模|设计|制作|做|画|生成)|分开(?:建模|做|设计)|(?:单独|独立)(?:建模|的零件)|(?:装配|组装|拼装|连接)在一起|"
    r"(?:组装|装配|拼)成|(?:做|建|设计)成(?:一个)?(?:装配体?|组件)|作为(?:一个)?装配体|"
    r"\b(?:as\s+separate|separate\s+(?:parts|pieces|components|bodies)|assembled\s+together|"
    r"(?:make|build|model|design)\s+(?:it|this|them)\s+(?:as\s+|into\s+)?an?\s+assembly|"
    r"separately\b.{0,40}?\b(?:join|assembl|attach|mount|connect))",
    re.IGNORECASE)
_ONE_PIECE = re.compile(
    r"一体(?:成型|化|式)?|整体(?:零件|件|实体)|单个零件|单一零件|单件|融合成一个|合并成一个|"
    r"\b(?:one[-\s]piece|single\s+(?:solid|part|body|piece)|one\s+(?:solid|body)|monolithic|fused\s+into\s+one)\b",
    re.IGNORECASE)
_SURFACE_WORDS = re.compile(
    r"零厚度|(?:开放|开口)(?:曲面|壳体?)|曲面片|"
    r"\b(?:zero[-\s]thickness|open\s+(?:surface|shell)s?|surface\s+patch(?:es)?|sheet\s+surface)\b",
    re.IGNORECASE)
#: Any mention of a surface body: the open-surface words, or a bare "曲面" / a phrase-final "surface" ("不要曲面",
#: "not a surface"), which on its own may be a solid's curved face and asks for nothing.
_SURFACE_MENTION = re.compile(rf"{_SURFACE_WORDS.pattern}|曲面|\bsurfaces?\b(?!\s*[A-Za-z])", re.IGNORECASE)
_SOLID_WORDS = re.compile(r"实体|实心|(?<![A-Za-z])solid(?![A-Za-z])", re.IGNORECASE)
#: "不以 / 不用 X 替代 Y" (do not put X in Y's place): the negation refuses X only; Y, read from the substitution verb
#: on, keeps its own polarity ("不以实体替代开放曲面" asks for the open surface).
_INSTEAD = re.compile(r"不(?:要|得|能)?(?:以|用|使用|采用)(?P<x>[^。！？!?；;，,\n]{1,40}?)(?:替代|代替|取代)")
_REUSE_ONLY = re.compile(
    r"不要重建|不要重新(?:建模|生成|制作|创建|做)|不得(?:重建|重新建模)|不重新建模|不要复制|不要新建零件|(?:只|仅)(?:能)?复用|直接复用|"
    r"原样复用|必须复用|"
    r"否则(?:请)?(?:停止|终止|不要继续)|"
    r"\b(?:do\s+not|don['’]?t|never)\s+(?:re-?build|re-?model|re-?create|recreate|copy|duplicate)\b|\breuse\s+only\b|"
    r"\bonly\s+reuse\b|\bmust\s+reuse\b|\bwithout\s+re-?(?:building|modell?ing|creating)\b|\botherwise\s+stop\b",
    re.IGNORECASE)
_IDS = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_UUID = re.compile(rf"^{_IDS.pattern}$", re.IGNORECASE)
_NUMBER_REV = re.compile(r"^(?P<number>.+?)(?:\s*[@#/,，:：]\s*|\s*的\s*|\s+)(?:R|rev(?:ision)?\.?\s*|版本\s*|第\s*)(?P<rev>\d+)\s*(?:版本?)?$",
                         re.IGNORECASE)
#: AC19: an engineering spec version by its system identifier ("SP-1 v1") — in a component name it is a group
#: reference, which only ``spec_ref`` resolves (:func:`resolve_group`), never the name.
_SPEC_VERSION = re.compile(r"(?<![A-Za-z0-9])SP-?\d+\s*v\d+(?!\d)", re.IGNORECASE)
_SPEC_CODE = re.compile(r"\s*(?:SP-?)?(\d+)\s*", re.IGNORECASE)


# --- the person's words ---------------------------------------------------------------------------------------


def person_texts(request: Mapping[str, Any]) -> list[str]:
    """The person's own words of a request, oldest first: their pinned constraints, then the request text."""
    from .assistant_tool_inputs import source_text

    pinned = [str(c.get("text") or "") for c in request.get("constraints") or [] if isinstance(c, dict)]
    return [t for t in [*pinned, source_text(dict(request))] if t]


def request_chain(db: Session, root: AiOperation, structure: str | None, part: Any = None) -> tuple[list[AiOperation], bool]:
    """K15 (P08, AC-17): (chain, remade). ``chain``: the earlier requests whose decisions this request inherits, oldest
    first — the person's requests of its conversation that worked on what this request works on, with the requests each
    of them inherited (``scope.lineage``). What it works on is structural, never words: the run its target names, and
    the part its target names, every part its own operations worked on and ``part`` (the part a write of it is about to
    work on, :func:`bind_part`) — except in an assembly scope, whose parts are source or component parts (RC-01 D1):
    it links by its run only. ``remade``: it models a part the chain worked on again (its own ``model_create`` of it);
    then the chain's inclusions apply as well (:func:`inherit`).
    Only a person's own request counts (an operation that is its own root, started by a ``user`` message before this
    one): an AI-written text — a tool description, a sub-agent's request, the AI's ``named`` / ``omitted`` — never does."""
    from ..models import AiMessage
    from .assistant import _uuid

    target = (root.request or {}).get("target")
    target = target if isinstance(target, dict) else {}
    kind = target.get("kind")
    own = db.execute(select(AiOperation.part_id, AiOperation.kind).where(
        AiOperation.conversation_id == root.conversation_id, AiOperation.request["root_op_id"].astext == str(root.id),
        AiOperation.part_id.is_not(None))).all()
    parts: set[uuid.UUID | None] = set()
    if structure != "assembly":
        parts = {p for p, _ in own} | {_uuid(part)}
        if kind in ("run", "part", "part_revision", "cad_selection"):
            parts.add(_uuid(target.get("part_id") or (target.get("object_id") if kind == "part" else None)))
    parts.discard(None)
    run = _uuid(target.get("object_id")) if kind == "run" else None
    if not parts and run is None:
        return [], False
    worked = [*([AiOperation.part_id.in_(parts)] if parts else []), *([AiOperation.run_id == run] if run else [])]
    ops = db.scalars(select(AiOperation).where(AiOperation.conversation_id == root.conversation_id, or_(*worked))).all()
    ids = {_uuid((o.request or {}).get("root_op_id")) or o.id for o in ops}
    found: dict[uuid.UUID, AiOperation] = {}
    for _ in range(2):  # the requests that worked on the target, then the lineage they recorded
        rows = db.scalars(select(AiOperation).where(AiOperation.id.in_(ids - set(found) - {root.id, None}))).all()
        found.update((r.id, r) for r in rows)
        ids = {_uuid(e.get("operation_id")) for r in rows for e in ((r.request or {}).get("scope") or {}).get("lineage") or []
               if isinstance(e, dict)}
    current = db.get(AiMessage, root.message_id)
    seq = {m.id: m for m in db.scalars(select(AiMessage).where(AiMessage.id.in_({r.message_id for r in found.values()})))}
    chain = sorted((r for r in found.values() if (m := seq.get(r.message_id)) is not None and m.role == "user"
                    and r.conversation_id == root.conversation_id and _uuid((r.request or {}).get("root_op_id")) in (None, r.id)
                    and current is not None and m.seq < current.seq), key=lambda r: (seq[r.message_id].seq, str(r.id)))
    members = {r.id for r in chain}
    made = {o.part_id for o in ops if (_uuid((o.request or {}).get("root_op_id")) or o.id) in members}
    return chain, any(k == "model_create" and p in made for p, k in own)


#: Who decides a deliverable: the person, by a structured choice or their words (a project default is nobody's decision).
HUMAN = ("choice", "user_text")


def _decisions(r: AiOperation) -> Mapping[str, Any]:
    """What a person's earlier request decided: its stored scope's deliverables (what it inherited carries its
    ``origin``); a request without a scope (no declare_scope) by the resolver over its own words."""
    scope = (r.request or {}).get("scope")
    if isinstance(scope, dict):
        return scope.get("deliverables") or {}
    return deliverables.resolve(person_texts(r.request or {}), new_object=False)


def inherit(own: Mapping[str, Any], chain: list[AiOperation], remade: bool) -> dict[str, Any]:
    """K15: the request's deliverables — ``own`` (this request's own words, choices and default) with the chain's
    decisions. An item this request's person decided (``source`` choice / user_text) stays; otherwise the latest
    decision a person of the chain made of it is inherited with its ``origin`` (the request whose words decided it): an
    exclusion always (an edit too: the AI's edits_existing never drops it), an inclusion only when the request models
    the object again (``remade``). A project default is never inherited."""
    out = dict(own)
    for item in deliverables.ITEMS:
        if (own.get(item) or {}).get("source") in HUMAN:
            continue
        for r in reversed(chain):
            d = _decisions(r).get(item) or {}
            if d.get("source") in HUMAN:
                if d.get("state") == "excluded" or remade:
                    out[item] = {"state": d["state"], "source": d["source"], "quote": d.get("quote") or "",
                                 "origin": d.get("origin") or {"operation_id": str(r.id), "message_id": str(r.message_id)}}
                break
    return out


def _lineage(chain: list[AiOperation]) -> list[dict[str, str]]:
    return [{"operation_id": str(r.id), "message_id": str(r.message_id)} for r in chain]


def _latest(texts: list[str], labelled: Mapping[str, re.Pattern[str]]) -> tuple[str, str] | None:
    """(label, words) of the pattern whose match comes last in ``texts`` (the latest statement wins)."""
    best: tuple[tuple[int, int], str, str] | None = None
    for n, text in enumerate(texts):
        for label, pattern in labelled.items():
            for m in pattern.finditer(text):
                if best is None or (n, m.start()) >= best[0]:
                    best = ((n, m.start()), label, m.group(0))
    return best[1:] if best else None


def _said(name: str, texts: list[str]) -> bool:
    name = " ".join(str(name or "").split())
    return bool(name) and any(name.casefold() in " ".join(t.split()).casefold() for t in texts)


def _literal(value: str, texts: list[str]) -> bool:
    return bool(value) and any(value in t for t in texts)


def _structure_words(texts: list[str]) -> tuple[str, str] | None:
    return _latest(texts, {"assembly": _SEPARATE, "single_part": _ONE_PIECE})


def stated_structure(texts: list[str]) -> str | None:
    """The structure the person's words state (decision D5): ``assembly`` for separate-then-join words, ``single_part``
    for one-piece words, the latest statement winning; None when they state neither."""
    said = _structure_words(texts)
    return said[0] if said else None


def topology_words(texts: list[str]) -> list[tuple[str, str]]:
    """``(solid | surface, words)`` of each statement of the body kind in the person's words, in order. A negator in
    the clause (``deliverables.negation``) decides each: an open-surface word no negator governs asks for a surface; a
    surface mentioned negated states a solid ("不要曲面", "不是曲面", "not an open surface"); a solid word no negator
    governs states a solid. A bare "曲面" not negated and a negated solid word ("不要实心": maybe a hollow solid) state
    nothing. In "不以 / 不用 X 替代 Y" only X is negated (:data:`_INSTEAD`): "不以开放曲面替代实体" states a solid,
    "不以实体替代开放曲面" a surface."""
    from .deliverables import clause, negation

    out = []
    for t in texts:
        instead = [(*m.span("x"), m.end()) for m in _INSTEAD.finditer(t)]
        found = sorted([(m.start(), m.group(0), "surface") for m in _SURFACE_MENTION.finditer(t)]
                       + [(m.start(), m.group(0), "solid") for m in _SOLID_WORDS.finditer(t)])
        for start, words, kind in found:
            begin = max([clause(t, start), *(end for _, _, end in instead if end <= start)])
            negated = negation(t[begin:start]) is not None or any(a <= start < b for a, b, _ in instead)
            if kind == "surface" and negated:
                out.append(("solid", words))
            elif not negated and (kind == "solid" or _SURFACE_WORDS.fullmatch(words)):
                out.append((kind, words))
    return out


def surface_words(texts: list[str]) -> str | None:
    """The latest words of the person asking for open faces / zero thickness (:func:`topology_words`), else None."""
    asked = [words for kind, words in topology_words(texts) if kind == "surface"]
    return asked[-1] if asked else None


def asks_surface(texts: list[str]) -> bool:
    """The person's words explicitly ask for open faces / zero thickness."""
    return surface_words(texts) is not None


def stated_topology(texts: list[str]) -> str | None:
    """The one body kind the person's words state (:func:`topology_words`), else None: none stated, or both (mixed or
    conflicting clauses — the person's choice decides, never one of their words picked silently)."""
    kinds = {kind for kind, _ in topology_words(texts)}
    return kinds.pop() if len(kinds) == 1 else None


# --- deterministic checks ----------------------------------------------------------------------------------------


def problems(args: Mapping[str, Any], texts: list[str], choices: Mapping[str, Any]) -> list[str]:
    """Every verifiable rule a declared scope breaks (the agent fixes them and declares again); nothing is stored while
    any. Word rules are never among them: they are :func:`warnings`."""
    from ..ai.turbo import parse_decision_line

    out: list[str] = []
    for field in CHOSEN:
        if choices.get(field) and (args.get(field) or ("solid" if field == "topology" else None)) != choices[field]:
            out.append(f"{field}: the person chose {choices[field]!r} (structured choice); declare it")
    names = [args.get("assembly_name") or "", *(args.get("part_names") or {}).values(), *(args.get("instance_names") or [])]
    out += [f"names: {n!r} is not literally in the person's words; a requested name is copied exactly, else leave it out"
            for n in names if n and not _literal(n, texts)]
    if (choices.get("thickness_mm") or args.get("thickness_mm")) and (args.get("topology") or "solid") == "surface":
        out.append("thickness_mm: a thickness belongs to a solid and a surface is never thickened automatically; declare "
                   "topology solid, or no thickness")
    quote = str(args.get("material_quote") or "").strip()
    if quote and not (str(args.get("material") or "").strip() and _literal(quote, texts)):
        out.append(f"material: {quote!r} must be the person's words copied exactly, with the material they state in "
                   "material; a material they did not state is your assumption: leave material_quote empty")
    components = {c.get("name") for c in args.get("components") or []}
    out += [f"reuse: {r['ref']!r} fills component {r['component']!r}, which is not one of the declared components; use a "
            f"component's name exactly" for r in args.get("reuse") or [] if r.get("component") and r["component"] not in components]
    out += [f"components: {c['name']!r} refers to a spec version as a group; declare it with spec_ref {{spec, version}} so it "
            "resolves to that version's exact definitions (a group is never one component name)"
            for c in args.get("components") or [] if _SPEC_VERSION.search(str(c.get("name") or "")) and not c.get("spec_ref")]
    out += [f"assumptions: {line!r} is no decision line \"scope.<field> = <value>; trigger: …; basis: …; affects: …\""
            for line in args.get("assumptions") or [] if not (parse_decision_line(line) or {}).get("subject", "").startswith("scope.")]
    return out


def whole_product_review(args: Mapping[str, Any], texts: list[str], choices: Mapping[str, Any], edits: bool) -> str | None:
    """Plan A (CAP-01): the problem of a new request the AI reads as a whole product (``product_intent``) but declares
    as one part although the person neither chose a structure nor asked for one piece; None otherwise. Not a word gate:
    the reading is the AI's own, and :func:`declare` asks it once per request — a stated reason passes."""
    if (args.get("product_intent") != "whole_product" or args.get("structure") != "single_part" or edits
            or choices.get("structure") or stated_structure(texts) == "single_part"):
        return None
    return ("structure: you read the request as a whole product (product_intent whole_product) and the person did not ask "
            "for one piece, so plan it as an assembly of its minimal physical components (each with count and separate; "
            "the fidelity stays as you judged it). Only if one piece really is right, declare single_part again with "
            "structure_basis saying why, still listing those components (separate false); this is asked once per request")


def named_reaches(n: Mapping[str, Any], components: Collection[Any]) -> bool:
    """CAP-01 (A01-06): whether a named item (``named[]``) reaches something of the scope — a product or component a
    declared component (a product may also be the whole result, ``structure``), a constraint a component or one of
    :data:`NAMED_FIELDS`, ``omitted`` with a reason. The one rule :func:`named_review` asks by and the intent-coverage
    table (:mod:`app.services.intent_coverage`) reads a check by."""
    targets = named_targets(n)
    if "omitted" in targets:
        return targets == ["omitted"] and bool(str(n.get("reason") or "").strip())
    return all(to in components or (to in ("structure", "coverage") if n.get("kind") == "product" else
                                    n.get("kind") == "constraint" and to in NAMED_FIELDS) for to in targets)


def named_review(args: Mapping[str, Any]) -> str | None:
    """CAP-01 (A01-06): the problem of named items that reach nothing (:func:`named_reaches`) and (C06) of compound
    requirements mapped to fewer sub-conditions than the deliverables they name (:func:`needs_split`); None when every
    item reaches something with a target for each. Only the declared fields are compared; :func:`declare` asks it once
    per request — never a gate: a second declaration passes and keeps the gap on the item (``needs_split``)."""
    components = {c.get("name") for c in args.get("components") or []}
    named = [n for n in args.get("named") or [] if isinstance(n, Mapping)]
    loose = [str(n.get("quote")) for n in named if not named_reaches(n, components)]
    split = [f"{n.get('quote')!r} names {', '.join(nouns)} but goes only to {', '.join(named_targets(n))}"
             for n in named if (nouns := needs_split(n))]
    problems = []
    if loose:
        problems.append(f"named: {', '.join(map(repr, loose))} reach nothing in this scope: put each named product or component into "
                        "components (an assembly: its own part; one part: a recognisable feature, separate false) and set to its name "
                        "(a product may be the whole result: structure), a constraint to the component or scope field that records it, "
                        "or set to omitted with the reason")
    if split:
        problems.append("needs_split: " + "; ".join(split) + ": give such an item one target per deliverable or requirement it "
                        "names (to as a list, e.g. placement, checks.interference, checks.placement_geometry, deliverables.drawings, "
                        "deliverables.assembly_step, deliverables.delivery; a complete / all-parts product also coverage)")
    return "; ".join(problems) + "; this is asked once per request" if problems else None


def known_needs(needs: Iterable[str] | None) -> tuple[list[str], list[str]]:
    """(kept, dropped) of declared ``needs``: those in the live :func:`vocabulary`, and the free names outside it."""
    known, needs = vocabulary(), list(dict.fromkeys(needs or []))
    return [n for n in needs if n in known], [n for n in needs if n not in known]


def _line(field: str, value: str, basis: str, trigger: str = "conflict") -> str:
    basis = " ".join(basis.replace(";", ",").replace("；", "，").split())
    return f"scope.{field} = {value}; trigger: {trigger}; basis: {basis}; affects: scope"


def _shown(field: str, value: Any) -> str:
    """A structured value in the words of a decision line ("300 × 200 × 100 mm", "front +X, up +Z")."""
    if field == "scale_mm":
        return " × ".join(f"{float(v):g}" for v in value) + " mm"
    if field == "orientation":
        return f"front {value.get('front')}, up {value.get('up')}"
    return f"{float(value):g} mm" if field == "thickness_mm" else str(value)


def material(args: Mapping[str, Any], choices: Mapping[str, Any]) -> dict[str, Any]:
    """The request's material (D6): the person's structured choice, else what the AI declared — quoted from the
    person's words (``user_text``, literal: :func:`problems`) or its own assumption — else ``unknown``."""
    if choices.get("material"):
        return {"value": str(choices["material"]), "source": "choice", "quote": ""}
    value, quote = str(args.get("material") or "").strip(), str(args.get("material_quote") or "").strip()
    if value and quote:
        return {"value": value, "source": "user_text", "quote": quote}
    return {"value": value or None, "source": "ai_assumption" if value else "unknown", "quote": ""}


def _separate(args: Mapping[str, Any]) -> list[str]:
    """The names of an assembly scope's separate components when there are several (an exclusion naming one of them
    is local to it, D4); none otherwise (a single part's components are its features)."""
    names = [str(c.get("name")) for c in args.get("components") or [] if c.get("name") and c.get("separate") is not False]
    return names if args.get("structure") == "assembly" and len(names) >= 2 else []


def choice_lines(args: Mapping[str, Any], texts: list[str], choices: Mapping[str, Any], material_: Mapping[str, Any],
                 resolved: Mapping[str, Any], edits: bool = False) -> list[str]:
    """RC-05 decision lines (D4 / D5 / D6): a structured value the person chose against another the AI declared from
    their words (both named, the choice wins); a deliverables choice against their own words; an exclusion naming some
    components (not for the whole request); an assumed or unknown material of a new object, disclosed (unless the AI
    wrote that line; a changed object keeps its material)."""
    from ..ai.turbo import parse_decision_line

    out: list[str] = []
    for field in VALUE_CHOICES:
        chose, said = choices.get(field), args.get(field)
        if chose in (None, "", [], {}) or said in (None, "", [], {}) or _shown(field, chose).casefold() == _shown(field, said).casefold():
            continue
        out.append(_line(field.removesuffix("_mm") if field == "scale_mm" else field, _shown(field, chose),
                         f"the person's structured choice, confirmed before sending, wins over {_shown(field, said)} "
                         f"declared from their words"))
    stated, notes = deliverables.parse(texts, _separate(args))
    for item, chose in ((choices.get("deliverables") or {}) if isinstance(choices.get("deliverables"), dict) else {}).items():
        if item in stated and stated[item][0] != chose:
            out.append(_line(f"deliverables.{item}", chose, f"the person's structured choice wins over their words "
                             f"{stated[item][1]!r} ({stated[item][0]})"))
    for n in notes:
        state = (resolved.get(n["item"]) or {}).get("state") or "not_required"
        out.append(_line(f"deliverables.{n['item']}", state, f"{n['quote']!r} names only {', '.join(n['components'])}: it "
                         f"does not decide {n['item']} for the whole request", "ambiguous"))
    disclosed = any((parse_decision_line(a) or {}).get("subject") == "scope.material" for a in args.get("assumptions") or [])
    if material_["source"] in ("ai_assumption", "unknown") and not disclosed and not edits:
        out.append(_line("material", material_["value"] or "unknown", (
            "the person stated no material: an AI assumption, never a material they required" if material_["value"] else
            "the person stated no material and none is assumed"), "missing"))
    return out


def warnings(args: Mapping[str, Any], texts: list[str], choices: Mapping[str, Any], edits: bool = False) -> list[str]:
    """Decision lines for what the person's words (or the AI's whole-product reading, :func:`whole_product_review`)
    suggest against the declared structure and topology: the AI's decision is kept, the words and its basis are shown
    side by side (``trigger: conflict``). Needs outside the live vocabulary are dropped with a line naming them
    (``trigger: ambiguous``)."""
    out: list[str] = []
    structure, basis = args.get("structure"), str(args.get("structure_basis") or "")
    said = None if choices.get("structure") else _structure_words(texts)
    named = [c["name"] for c in args.get("components") or [] if _said(c.get("name"), texts)]
    if structure == "single_part" and not choices.get("structure") and (said or ("",))[0] != "single_part":
        why = (f"the person wrote {said[1]!r} (separate parts, then joined), decision D5" if said else
               f"the person named the components {', '.join(named[:6])}, decision D5" if len(named) >= 2 else
               "a whole product without one-piece words, Plan A" if whole_product_review(args, texts, choices, edits) else "")
        if why:
            out.append(_line("structure", "single_part", f"{why} reads this as an assembly; declared single_part: {basis}"))
    elif structure == "assembly" and said and said[0] == "single_part":
        out.append(_line("structure", "assembly", f"the person wrote {said[1]!r} (one piece); declared assembly: {basis}"))
    if (args.get("topology") or "solid") == "solid" and (words := surface_words(texts)):
        out.append(_line("topology", "solid", f"the person wrote {words!r} (open faces / zero thickness); declared solid"))
    kept, dropped = known_needs(args.get("needs"))
    if dropped:
        out.append(_line("needs", ", ".join(kept) or "none", f"dropped {', '.join(dropped)}: not operations or features of "
                         "this system (the capability check reads only those; the topology states the result)", "ambiguous"))
    return out


def vocabulary() -> frozenset[str]:
    """What ``needs`` may name: the op catalogue's op types, the capability codes and the surface-body operations."""
    from ..cad import capabilities

    return capabilities._op_types() | frozenset(capabilities.CAPABILITIES) | SURFACE_OPS


def _surface_supported(ops: frozenset[str]) -> bool:
    """Surface bodies are built only when the op catalogue has surface operations, their feature is on (when the
    deployment knows that flag) and an available CAD worker lists one of them."""
    if not SURFACE_OPS & ops:
        return False
    from . import feature_flags as features

    if "surface_bodies" in features.FEATURE_NAMES and not features.enabled("surface_bodies"):  # type: ignore[arg-type]
        return False
    from ..cad import tool_registry

    return any(h.available and SURFACE_OPS & set(h.capabilities.get("ops") or ()) for h in tool_registry.health().values())


#: Pipeline stages without which nothing of the request is built (the others only leave a deliverable out).
CORE_STAGES = ("read", "spec", "assembly", "check")


def capability(topology: str, needs: Iterable[str], structure: str | None = None) -> dict[str, Any]:
    """``{verdict, missing, unknown}`` of the declared topology and needs against the live capability table:
    ``unsupported`` when they need what nothing builds (surface bodies for a surface / mixed topology or a surface
    operation, a surface operation outside the op catalogue, an assembly of surface parts — ``mixed`` sews surfaces into
    solids and stays allowed — or a core pipeline stage, :data:`CORE_STAGES`, that is unavailable), ``partial`` when a
    feature is simplified (a capability code not available: a thread as a plain bore) or a deliverable stage (drawings,
    export, delivery) is unavailable, ``unknown`` when a needed pipeline stage's state is not known, else ``supported``.
    In a solid scope :data:`SOLID_READINGS` are edits of the solid. Pipeline needs (WP10 C42) name a stage of
    :data:`app.cad.capabilities.PIPELINE_STAGES`, or one of its formats (``read:dwg``); a declared scope's needs never
    do (:func:`vocabulary`)."""
    from ..cad import capabilities

    ops = capabilities._op_types()
    needs = list(dict.fromkeys(needs))
    surface = [n for n in needs if n in SURFACE_OPS and (topology != "solid" or n not in SOLID_READINGS)]
    missing: list[str] = ["surface_assembly"] if structure == "assembly" and topology == "surface" else []
    if (topology != "solid" or surface) and not _surface_supported(ops):
        missing.append("surface_bodies")
    else:
        missing += [f"op:{n}" for n in surface if n not in ops]
    simplified = [f"feature:{n}" for n in needs if n in capabilities.CAPABILITIES and n not in capabilities.available()]
    stages = [n for n in needs if n.partition(":")[0] in capabilities.PIPELINE_STAGES]
    snapshot = capabilities.pipeline() if stages else {}
    state = {n: capabilities.pipeline_state(snapshot, n) for n in stages}
    lost = [n for n in stages if state[n] == "unavailable"]
    unknown = [n for n in stages if state[n] not in ("available", "unavailable")]
    core = missing or [n for n in lost if n.partition(":")[0] in CORE_STAGES]
    verdict = "unsupported" if core else "partial" if simplified or lost else "unknown" if unknown else "supported"
    return {"verdict": verdict, "missing": missing + lost + simplified, "unknown": unknown}


def stop_of(scope: Mapping[str, Any] | None) -> tuple[str, str] | None:
    """(code, message) when the scope ends the request before any write, else None."""
    if not scope:
        return None
    cap = scope.get("capability") or {}
    if cap.get("verdict") == "unsupported":
        missing = [m for m in cap.get("missing") or [] if not str(m).startswith("feature:")]
        alternatives = [ALTERNATIVES[m] for m in missing if m in ALTERNATIVES]
        return ("capability_unsupported", f"this request needs {', '.join(missing)}, which this system cannot build now; no record "
                f"was created" + (f". Available alternative: {'; '.join(alternatives)}" if alternatives else ""))
    failed = [b for b in scope.get("reuse") or [] if b.get("binding") != "exact"]
    if scope.get("reuse_only") and failed:
        what = "; ".join(f"{b.get('ref')}: {b.get('reason')}" for b in failed)
        return ("reuse_binding_failed", f"the request reuses existing revisions only and a binding failed ({what}); nothing "
                "was built or saved")
    return None


# --- reuse binding -----------------------------------------------------------------------------------------------


def bind(db: Session, user: User, project_id: uuid.UUID, ref: str, request: Mapping[str, Any], texts: list[str]) -> dict[str, Any]:
    """One reused revision as the person named it — a revision id, a part id, a part number with ``R<n>`` (or
    "rev n" / "版本 n"), or a part number alone (its latest usable revision, pinned now) — resolved to the exact ready
    revision with its stored STEP: ``{part_id, revision_id, binding: "exact", ref, label}``, else ``{binding: "failed",
    reason}``. The person must have named it: literally in their words or as a reference of the request."""
    from . import assemblies, assistant_refs

    ref = " ".join(str(ref or "").split())
    failed = {"part_id": None, "revision_id": None, "binding": "failed", "ref": ref, "label": ref}
    rev: ModelRevision | None = None
    part: Part | None = None
    if _UUID.match(ref):
        rid = uuid.UUID(ref)
        rev = db.get(ModelRevision, rid)
        part = db.get(Part, rev.part_id) if rev is not None else db.get(Part, rid)
        if part is not None and rev is None:
            rev = assemblies._latest_part_definition(db, part.id)
    else:
        m = _NUMBER_REV.match(ref)
        number, rev_no = (m.group("number").strip(), int(m.group("rev"))) if m else (ref, None)
        part = db.scalar(select(Part).where(Part.project_id == project_id, Part.archived_at.is_(None),
                                            func.lower(Part.number) == number.lower()))
        if part is not None:
            rev = (db.scalar(select(ModelRevision).where(ModelRevision.part_id == part.id, ModelRevision.rev_no == rev_no))
                   if rev_no is not None else assemblies._latest_part_definition(db, part.id))
    if part is None or part.project_id != project_id or part.archived_at is not None:
        return {**failed, "reason": "no part of this project has this id or number"}
    if rev is None:
        return {**failed, "reason": f"part {part.number} has no such ready revision with STEP"}
    referenced = {str(r.get("object_id")) for r in [request.get("target"), *(request.get("references") or [])] if isinstance(r, dict)}
    # named as written, or its part number with that revision written in the person's own way ("QA-1 的 R2 版本")
    revision_said = any(re.search(rf"(?<![A-Za-z0-9])(?:R|rev(?:ision)?\.?\s*)0*{rev.rev_no}(?!\d)|(?:版本|第)\s*0*{rev.rev_no}(?!\d)",
                                  t, re.IGNORECASE) for t in texts)
    if not (_said(ref, texts) or (_said(part.number, texts) and (revision_said or not _NUMBER_REV.match(ref)))
            or {str(rev.id), str(part.id)} & referenced):
        return {**failed, "reason": "the person did not name this revision (in their words or as a reference)"}
    try:
        assemblies.existing_revision(db, project_id, {"part_id": str(part.id), "revision_id": str(rev.id)})
        exact = assistant_refs.normalize_ref(db, user, project_id, assistant_refs.AiRefInput(kind="part_revision", object_id=rev.id))
    except AppError as exc:
        return {**failed, "reason": exc.message}
    return {"part_id": str(part.id), "revision_id": str(rev.id), "binding": "exact", "ref": ref,
            "label": " ".join(str(v) for v in (exact.get("title"), exact.get("version_label")) if v) or f"{part.number} R{rev.rev_no}"}


def resolve_group(db: Session, project_id: uuid.UUID, ref: Mapping[str, Any]) -> dict[str, Any]:
    """AC19: a group the person names by an engineering spec version ("the parts defined in the original SP-1 v1",
    ``components[].spec_ref`` {spec, version}) as the exact IDs of that version of this project: its part definition
    keys and every expanded leaf instance path with its definition (:func:`app.services.spec_coverage.target_ids`).
    The version named — never the latest — and usable; else 422 ``scope_resolution_failed`` (nothing is stored)."""
    from ..models import EngineeringSpec, EngineeringSpecVersion
    from .engineering_spec import get_content
    from .spec_coverage import target_ids

    m = _SPEC_CODE.fullmatch(str(ref.get("spec") or ""))
    label = f"{ref.get('spec')} v{ref.get('version')}"
    spec = db.scalar(select(EngineeringSpec).where(EngineeringSpec.project_id == project_id, EngineeringSpec.number == int(m.group(1)))) if m else None
    v = db.scalar(select(EngineeringSpecVersion).where(EngineeringSpecVersion.spec_id == spec.id,
                                                       EngineeringSpecVersion.version_no == int(ref.get("version") or 0))) if spec else None
    why, ids = "no such spec" if spec is None else "no such version of it (the latest is never taken instead)", {}
    if v is not None:
        try:
            ids, why = target_ids(get_content(db, v.id, project_id))["leaf_instances"], "it defines no part"
        except AppError as exc:
            why = exc.message
    if not ids:
        raise AppError(422, "scope_resolution_failed", f"the group {label} does not resolve: {why}", {"spec_ref": dict(ref)})
    return {"spec": f"SP-{spec.number}", "version": v.version_no, "spec_version_id": str(v.id),  # type: ignore[union-attr]
            "definitions": sorted(set(ids.values())), "instances": ids}


# --- storage and the gate ----------------------------------------------------------------------------------------


def root_of(db: Session, op: AiOperation) -> AiOperation:
    """The human request's root turn of a turn, a woken turn or a sub-agent of the chain."""
    try:
        rid = uuid.UUID(str((op.request or {}).get("root_op_id")))
    except (TypeError, ValueError):
        return op
    return db.get(AiOperation, rid) or op


def request_ops(db: Session, turn: AiOperation) -> tuple[AiOperation, list[AiOperation]] | None:
    """The request's root turn and every operation of the request (``request.root_op_id``, oldest first) when ``turn``
    ends it — nothing else of the request is pending, running or waiting; else None (the request goes on)."""
    from .assistant import TERMINAL

    root = root_of(db, turn)
    ops = list(db.scalars(select(AiOperation).where(AiOperation.project_id == root.project_id,
                                                    AiOperation.request["root_op_id"].astext == str(root.id))
                          .order_by(AiOperation.created_at, AiOperation.id)))
    return None if any(o.status not in TERMINAL and o.id != turn.id for o in ops) else (root, ops)


def of(db: Session, op: AiOperation) -> dict[str, Any] | None:
    """The request's stored scope (None: no scope was declared — not a main-agent request, or before the first write)."""
    scope = (root_of(db, op).request or {}).get("scope")
    return scope if isinstance(scope, dict) else None


def require(db: Session, turn: AiOperation) -> dict[str, Any]:
    """The gate of :data:`SCOPED_TOOLS`: 409 ``scope_required`` without a scope, the stop's code when it stopped."""
    scope = of(db, turn)
    if scope is None:
        raise conflict("scope_required", "declare the request's scope with declare_scope before any write tool")
    stop = stop_of(scope)
    if stop is not None:
        raise conflict(stop[0], stop[1] + "; end the turn and tell the person")
    return scope


#: The details of a step refused with a review when the step keeps them as JSON text (the ``asked`` key first, so a
#: clipped text still shows it).
_ASKED = re.compile(r'^\{\s*"asked"\s*:\s*"([^"]*)"')


def _asked(turn: AiOperation, root: AiOperation, review: str) -> bool:
    """Whether a declare_scope of this request was already answered with the review (``structure``:
    :func:`whole_product_review`; ``named``: :func:`named_review`) — its turns' step logs, ``result["steps"]`` (the
    refusal itself stores nothing): a ``scope_invalid`` step whose details, a dict or their JSON text, list the review
    under ``asked`` (space-separated)."""
    def asked(error: Mapping[str, Any]) -> bool:
        details = error.get("details")
        said = details.get("asked") if isinstance(details, dict) else (m.group(1) if (m := _ASKED.match(str(details or ""))) else "")
        return error.get("code") == "scope_invalid" and review in str(said or "").split()

    return any(s.get("tool") == "declare_scope" and asked(s.get("error") or {})
               for op in (turn, root) for s in (op.result or {}).get("steps") or [] if isinstance(s, dict))


def declare(db: Session, user: User, turn: AiOperation, args: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[str, str] | None]:
    """Validate the declared scope against the person's words and the live tables, store it on the root turn and
    return (scope, stop). 422 ``scope_invalid`` lists every broken rule (nothing stored), and each review the first time
    it applies to the request (:func:`whole_product_review`, :func:`named_review`). A declaration replaces an
    earlier one of the request — an unsupported one too, so a corrected scope continues the request — except after a
    failed reuse binding, which keeps the request stopped."""
    from .assistant import _lock_op

    root = _lock_op(db, root_of(db, turn).id)
    request = root.request or {}
    if (earlier := stop_of(request.get("scope"))) is not None and earlier[0] == "reuse_binding_failed":
        raise conflict(earlier[0], "this request already stopped: " + earlier[1])
    choices = request.get("scope_choices") if isinstance(request.get("scope_choices"), dict) else {}
    target = request.get("target") if isinstance(request.get("target"), dict) else {}
    # a part target of an assembly scope is one of its source parts (RC-01 D1), not the object the request changes
    edits = bool(args.get("edits_existing")) or target.get("kind") == "assembly_revision" or (
        target.get("kind") in ("part_revision", "cad_selection") and args.get("structure") != "assembly")
    chain, remade = request_chain(db, root, args.get("structure"))
    own = person_texts(request)
    texts = [*(t for r in chain for t in person_texts(r.request or {})), *own]
    found = problems(args, texts, choices)
    reviews = {"structure": whole_product_review(args, texts, choices, edits), "named": named_review(args)}
    asked = {k: v for k, v in reviews.items() if v is not None and not _asked(turn, root, k)}
    if found or asked:
        found = [*found, *asked.values()]
        raise AppError(422, "scope_invalid", "the scope breaks these rules; fix every one and declare it again: " + "; ".join(found),
                       {**({"asked": " ".join(asked)} if asked else {}), "problems": found})
    # AC19: each group reference as the exact IDs of the spec version it names (a failed one stores nothing)
    groups = {n: resolve_group(db, root.project_id, c["spec_ref"]) for n, c in enumerate(args.get("components") or [])
              if isinstance(c.get("spec_ref"), Mapping)}
    # C06: one sub-condition per target (``to`` a list for a compound requirement; one target stays a string); a gap the
    # once-asked review named and the AI kept is recorded (``needs_split``), never refused
    named = [{"kind": n["kind"], "quote": n["quote"], "to": t[0] if len(t := named_targets(n)) == 1 else t, "reason": n.get("reason") or "",
              **({"state": n["state"]} if n.get("state") else {}), **({"needs_split": gap} if (gap := needs_split(n)) else {})}
             for n in args.get("named") or []]
    # K15: the AI's reading of what this message's own words ask of a deliverable (verified literally by the resolver)
    read = [(item, n["state"], n["quote"]) for n in named if n.get("state") for t in named_targets(n)
            if (item := t.removeprefix("deliverables.")) in deliverables.ITEMS and t.startswith("deliverables.")]
    # Reuse is this request's own decision: only a request that makes its target again (a retry of a run, a
    # regeneration of a part) also reads the chain's words for it; an edit or a new assembly of a source part has its own.
    again = not edits and (target.get("kind") == "run" or target.get("kind") == "part" and args.get("structure") != "assembly")
    said = texts if again else own
    # Ids the person wrote of a part or revision (an assembly, file or project id is no reuse reference).
    ids = [i for i in dict.fromkeys(m.group(0) for t in said for m in _IDS.finditer(t))
           if db.get(ModelRevision, uuid.UUID(i)) is not None or db.get(Part, uuid.UUID(i)) is not None]
    # "Do not rebuild" words make the request reuse-only only when it reuses something ("不要重新建模整个零件" on a
    # change does not); then every part / revision id the person wrote is bound too.
    fills: dict[str, str] = {}  # each declared reference → the component it fills ("" for none)
    for r in args.get("reuse") or []:
        fills.setdefault(r["ref"], r.get("component") or "")
    reuse_only = bool(args.get("reuse_only")) or (bool(fills or ids) and bool(_REUSE_ONLY.search("\n".join(said))))
    refs = [*fills, *(ids if reuse_only else [])]
    # One binding per bound revision (A08-06: a revision named by its part id and by its own id is one reuse, the first
    # reference's binding with the first component named for it), a failed binding per reference.
    bound: dict[str, dict[str, Any]] = {}
    for ref in dict.fromkeys(refs):
        b = {**bind(db, user, root.project_id, ref, request, said), **({"component": fills[ref]} if fills.get(ref) else {})}
        key = str(b["revision_id"]) if b["binding"] == "exact" else "ref:" + b["ref"]
        bound[key] = {**b, **bound.get(key, {})}
    reuse = list(bound.values())
    structure, topology = args["structure"], args.get("topology") or "solid"
    declared_scale = [float(v) for v in args.get("scale_mm") or []]
    scale = [float(v) for v in choices.get("scale_mm") or declared_scale]
    material_ = material(args, choices)
    # this request's own words (and choices, default), then what the person decided in the chain (K15)
    resolved = inherit(deliverables.resolve(own, choices=choices.get("deliverables"), new_object=not edits and topology != "surface",
                                            components=_separate(args), read=read), chain, remade)
    scope = {
        "fidelity": args["fidelity"], "fidelity_basis": args["fidelity_basis"],
        "product_intent": args.get("product_intent") if args.get("product_intent") in PRODUCT_INTENTS else None,
        "structure": structure, "structure_basis": args["structure_basis"],
        "components": [{"name": c["name"], "role": c.get("role") or "", "count": int(c.get("count") or 1),
                        "separate": structure == "assembly" if c.get("separate") is None else bool(c["separate"]),
                        "basis": c.get("basis") or "", **({"group": groups[n]} if n in groups else {})}
                       for n, c in enumerate(args.get("components") or [])],
        "topology": topology,
        "scale": {"overall_mm": scale, "basis": (args.get("scale_basis") or "") if scale == declared_scale
                  else "the person's structured choice"},
        # RC-05 (D5): the chosen orientation / thickness, else the AI's reading of the words
        "orientation": dict(choices.get("orientation") or args.get("orientation") or {}) or None,
        "thickness_mm": float(choices.get("thickness_mm") or args.get("thickness_mm") or 0) or None,
        "material": material_,
        # A surface result gets no project-default drawing: drawings of surfaces are refused (surface_not_supported).
        # Drawings the person asks for stay included, and fail honestly.
        "deliverables": resolved,
        "names": {"assembly": args.get("assembly_name") or None, "parts": dict(args.get("part_names") or {}),
                  "instances": list(dict.fromkeys(n.strip() for n in args.get("instance_names") or [] if n.strip()))},
        "reuse": reuse,
        "reuse_only": reuse_only,
        # a named item left out is listed with its reason (the scope card shows what is left out before any work)
        "omitted": list(dict.fromkeys([*(args.get("omitted") or []),
                                       *(f"{n['quote']}: {n['reason']}" for n in named if n["to"] == "omitted" and n["reason"])])),
        "assumptions": [*(args.get("assumptions") or []), *warnings(args, texts, choices, edits),
                        *choice_lines(args, texts, choices, material_, resolved, edits)],
        "capability": capability(topology, known_needs(args.get("needs"))[0], structure),
        "enhancement_id": request.get("enhancement_id"),
        "named": named,
        # K15: the earlier requests of the chain whose decisions this scope inherits (a later request's scope is the next one)
        "lineage": _lineage(chain),
    }
    root.request = {**request, "scope": scope}
    db.flush()
    return scope, stop_of(scope)


def bind_part(db: Session, turn: AiOperation, part: Any) -> dict[str, Any] | None:
    """K15: a write of the request works on ``part`` — a request without a target ("重新生成这个模型。" in the chat)
    learns what it works on only here. Its stored scope takes in what the person decided in the earlier requests on it
    (:func:`request_chain`, :func:`inherit`) and records them as ``lineage``; the root is locked and the scope written
    only when that changes. Called after a model write and before a deliverable tool's exclusion check. None without a
    scope (a workspace or workflow entry)."""
    from .assistant import _lock_op

    root = root_of(db, turn)

    def bound(scope: dict[str, Any]) -> dict[str, Any]:
        chain, remade = request_chain(db, root, scope.get("structure"), part)
        own = {k: v for k, v in (scope.get("deliverables") or {}).items() if "origin" not in v}
        return {**scope, "deliverables": inherit(own, chain, remade), "lineage": _lineage(chain)}

    scope = (root.request or {}).get("scope")
    if not isinstance(scope, dict):
        return None
    if bound(scope) == scope:
        return scope
    root = _lock_op(db, root.id)
    scope = bound(root.request["scope"])
    root.request = {**root.request, "scope": scope}
    db.flush()
    return scope


# --- checks of later tools against the scope ---------------------------------------------------------------------


def requested_part_name(scope: Mapping[str, Any] | None) -> str | None:
    """The one part name a single-part request named (saved literally), else None."""
    names = [n for n in ((scope or {}).get("names") or {}).get("parts", {}).values() if n]
    return names[0] if (scope or {}).get("structure") == "single_part" and len(set(names)) == 1 else None


def structure_problem(scope: Mapping[str, Any] | None, root_kind: str | None) -> str | None:
    """CAP-01 (A01-09): the problem of a design whose root kind (``part`` / ``assembly``) differs from the structure
    the request's scope declared; None when they agree or there is no scope (workspace, workflow)."""
    declared = (scope or {}).get("structure")
    if declared not in STRUCTURES or not root_kind or (root_kind == "assembly") == (declared == "assembly"):
        return None
    return (f"the design root is {'an assembly' if root_kind == 'assembly' else 'a part'} but the request's scope declared "
            f"{declared}: author a design with {'an assembly' if declared == 'assembly' else 'a part'} root, or "
            "declare_scope again first if the scope was wrong")


def design_problems(scope: Mapping[str, Any] | None, definitions: Iterable[Mapping[str, Any]], root: str,
                    instances: Iterable[Mapping[str, Any]] = ()) -> list[str]:
    """What a design breaks of the scope: its root kind against the declared structure (:func:`structure_problem`), the
    requested assembly name on its root, each requested instance name on exactly one design instance (RC-01, D2),
    every exact reuse binding bound by one definition (``source.existing``; a second definition of a revision is
    refused — its copies are instances, RC01-A07), and no definition reusing a revision the person did not name."""
    if not scope:
        return []
    defs = {str(d.get("key")): d for d in definitions}
    kind = structure_problem(scope, (defs.get(root) or {}).get("kind"))
    out: list[str] = [kind] if kind else []
    names = scope.get("names") or {}
    wanted = names.get("assembly")
    if wanted and (defs.get(root) or {}).get("name") != wanted:
        out.append(f"the root definition's name must be the requested name {wanted!r} exactly")
    given = [str(i.get("name") or "").strip() for i in instances]
    out += [f"the requested instance name {n!r} must be the name of exactly one design instance (found {given.count(n)}); "
            "copy it exactly" for n in names.get("instances") or [] if given.count(n) != 1]
    exact = {b["revision_id"]: b for b in scope.get("reuse") or [] if b.get("binding") == "exact"}
    used: dict[str, list[str]] = {}
    for k, d in defs.items():
        if (d.get("source") or {}).get("existing"):
            used.setdefault(str(d["source"]["existing"].get("revision_id")), []).append(k)
    out += [f"definitions {', '.join(ks)} reuse the same revision {rid}: one definition per reused revision; place it "
            "again as more instances of that definition" for rid, ks in used.items() if len(ks) > 1]
    out += [f"definition {ks[0]} reuses revision {rid}, which the request's scope did not bind" for rid, ks in used.items() if rid not in exact]
    out += [f"reuse {b['label']} (part_id {b['part_id']}, revision_id {b['revision_id']}) needs a definition with "
            f"source.existing; it must not be modelled again" for rid, b in exact.items() if rid not in used]
    return out


def reuse_result(scope: Mapping[str, Any], assembly: Mapping[str, Any]) -> dict[str, Any]:
    """``{built, reused, exact, bindings}`` of an assembly build (its ``assembly`` port value) against the request
    (RC01-A07): ``built`` / ``reused`` are the build's own ``progress`` (``AssemblyBuild.counts``), ``exact`` the
    definitions bound to an exact existing revision (``reused_from.existing``); each binding says whether the build
    really used its exact revision."""
    used = [str(d["reused_from"]["existing"].get("revision_id")) for d in assembly.get("definitions") or []
            if d.get("status") == "built" and (d.get("reused_from") or {}).get("existing")]
    progress = assembly.get("progress") or {}
    return {"built": progress.get("built", 0), "reused": progress.get("reused", 0), "exact": len(used),
            "bindings": [{"ref": b.get("ref"), "part_id": b.get("part_id"), "revision_id": b.get("revision_id"),
                          "reused": b.get("binding") == "exact" and str(b.get("revision_id")) in used}
                         for b in scope.get("reuse") or []]}


def record_reuse_result(db: Session, op: AiOperation, assembly_value: Mapping[str, Any] | None) -> None:
    """Store the build's :func:`reuse_result` on the request's scope (once the build knows it; unchanged otherwise)."""
    if not isinstance(assembly_value, Mapping):
        return
    root = root_of(db, op)
    scope = (root.request or {}).get("scope")
    if root.id == op.id or not isinstance(scope, dict):
        return
    result = reuse_result(scope, assembly_value)
    if scope.get("reuse_result") != result:
        root.request = {**root.request, "scope": {**scope, "reuse_result": result}}
