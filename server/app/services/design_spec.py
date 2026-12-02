"""Compile authorized AI design data without relabeling it as measured source evidence.

The plan is validated before storage and resolved again at every engineering boundary. Ordinary
source extraction never consumes this authority. Geometry still passes the normal independent STEP checks.
"""
from __future__ import annotations

import math
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import product
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import policy as pol
from ..ai.design_contracts import APPEARANCE_FIELDS, DesignPlanContent
from ..ai.spec_agent import SpecReply
from ..cad.requirements import DesignDefinitionContext, gate, requirements_sha256
from ..errors import AppError
from ..models import AiDesignPlanVersion, EngineeringSpec, EngineeringSpecVersion, User, WorkflowDesignPlanVersion
from ..security import ProjectAccess
from .assistant_tool_inputs import ResolvedDesignPlan
from .design_quote import DIMENSION as _DIMENSION, VALUE as _VALUE, count as _count, dimensions as _dimensions
from .design_quote import for_field, literal as _literal, stated as _stated

COMPILER_VERSION = "design-spec-1"
MAX_OCCURRENCES = 1024
#: The compiled specification's relation limit (``SpecReply.relations``).
MAX_RELATIONS = 2000


def _fail(message: str, *, code: str = "design_plan_invalid", **details: Any) -> None:
    raise AppError(422, code, message, details or None)


def _finite(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_finite(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_finite(v) for v in value)
    return True


def semantic_anchor(content: dict[str, Any], path: list[str | int]) -> dict[str, str]:
    """Stable owner of a bounded editable field; array position alone is not an identity."""
    try:
        head = path[0]
        if head == "part_requirements":
            return {"definition_key": str(path[1]), "requirement_id": content[head][path[1]][path[2]]["id"]}
        if head in {"quantities", "assembly_envelope"}:
            return {"definition_key": str(path[1])}
        item = content[head][path[1]]
        if head == "definitions":
            return {"definition_key": item["key"]}
        if head == "instances":
            return {"instance_key": item["key"], "definition_key": item["definition"]}
        key = {"relations": "relation_key", "facts": "fact_id", "interfaces": "interface_key",
               "parameters": "parameter_key"}.get(str(head))
        return {key: item["id" if head == "facts" else "key"]} if key else {}
    except (IndexError, KeyError, TypeError):
        return {}


def _path_value(content: dict[str, Any], path: list[str | int], quantities: Counter[str]) -> Any:
    try:
        if len(path) == 2 and path[0] == "quantities":
            return quantities[str(path[1])]
        if len(path) == 4 and path[0] == "assembly_envelope" and path[2] == "size" and path[3] in (0, 1, 2):
            low, high = _design_bounds(content, str(path[1]))
            return high[path[3]] - low[path[3]]
        value: Any = content
        for key in path:
            if isinstance(key, bool) or isinstance(key, int) and key < 0:
                raise KeyError(key)
            value = value[key]
        return value
    except (KeyError, IndexError, TypeError):
        _fail("design constraint field is missing", code="design_constraint_invalid", field_path=path)


def _design_bounds(content: dict[str, Any], key: str) -> tuple[list[float], list[float]]:
    """Static assembly bounds composed from independently checked local part envelopes."""
    from ..cad.assembly_model import placement

    content = expand_patterns(content)
    requirements = content["part_requirements"].get(key)
    if requirements is not None:
        envelope = next(r for r in requirements if r["kind"] == "envelope")
        low = envelope["min"]
        return low, [low[n] + envelope["size"][n] for n in range(3)]
    points: list[list[float]] = []
    for instance in content["instances"]:
        if instance["parent"] != key:
            continue
        low, high = _design_bounds(content, instance["definition"])
        pose = instance["placement"]
        matrix = placement(tuple(pose["translate"]), tuple(pose["rotate"]))
        for point in product(*zip(low, high)):
            points.append([sum(matrix[row][col] * point[col] for col in range(3)) + matrix[row][3] for row in range(3)])
    if not points:
        _fail("assembly dimension constraint names an unknown definition", code="design_constraint_invalid", definition=key)
    return [min(p[n] for p in points) for n in range(3)], [max(p[n] for p in points) for n in range(3)]


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=0, abs_tol=1e-8)
    return a == b


_AXIS = {"length": 0, "长度": 0, "总长": 0, "长": 0, "width": 1, "宽度": 1, "宽": 1,
         "height": 2, "高度": 2, "高": 2, "thickness": 2, "厚度": 2, "厚": 2}
_MATERIALS = {"aluminum": "aluminium", "aluminium": "aluminium", "铝合金": "aluminium", "铝": "aluminium",
              "steel": "steel", "钢": "steel", "stainless steel": "stainless_steel", "不锈钢": "stainless_steel",
              "carbon steel": "carbon_steel", "碳钢": "carbon_steel",
              "plastic": "plastic", "塑料": "plastic", "木材": "wood", "wood": "wood"}


def _owners(text: str, content: dict[str, Any]) -> set[str]:
    lowered = text.casefold()
    names = [(d["key"], n.casefold()) for d in content["definitions"] for n in [d.get("name", ""), *d.get("aliases", [])] if n]
    hits = [(key, name) for key, name in names if name in lowered]
    # A short alias inside a longer component name must not steal that component's constraint.
    return {key for key, name in hits if not any(name != other and name in other for _, other in hits)}


def _dimension_owner(sentence: str, match: re.Match[str], content: dict[str, Any]) -> str | None:
    """A dimension belongs to its nearest named component, never every name in a sentence."""
    if match["label"] == "总长" or re.search(r"(?:overall|total|整机|整车|整体)\s*$", sentence[:match.start()], re.I):
        return content["root"]
    mentions = [(m.start(), m.end(), d["key"]) for d in content["definitions"]
                for name in [d.get("name", ""), *d.get("aliases", [])] if name
                for m in re.finditer(re.escape(name), sentence, re.I)]
    mentions = [m for m in mentions if not any(n[0] <= m[0] and n[1] >= m[1]
                and (n[0], n[1]) != (m[0], m[1]) for n in mentions)]
    before = [m for m in mentions if m[1] <= match.start()]
    if before:
        nearest = max(m[1] for m in before)
        owners = {m[2] for m in before if m[1] == nearest}
    else:
        owners = {m[2] for m in mentions if m[0] >= match.end()}
    if owners:
        return next(iter(owners)) if len(owners) == 1 else None
    children = [i["definition"] for i in content["instances"] if i["parent"] == content["root"]]
    parts = {d["key"] for d in content["definitions"] if d["kind"] != "assembly"}
    return children[0] if len(children) == 1 and children[0] in parts else content["root"]


def _bindings(content: dict[str, Any], path: list[str | int]) -> tuple[str, list[tuple[list[str | int], str]]]:
    """The key of the parameter a ``["parameters", i, "value"]`` path addresses and each (field, expression) of its
    bindings ("" and none for any other path)."""
    from .design_params import ExpressionError, names

    if len(path) != 3 or path[0] != "parameters" or path[2] != "value" or type(path[1]) is not int or path[1] < 0:
        return "", []
    try:
        key = content["parameters"][path[1]]["key"]
    except (KeyError, IndexError, TypeError):
        return "", []
    bound = []
    for binding in content.get("bindings") or []:
        try:
            if key in names(binding["expr"]):
                bound.append((binding["field_path"], binding["expr"]))
        except ExpressionError:
            continue
    return key, bound


def _bound_fields(content: dict[str, Any], path: list[str | int]) -> list[list[str | int]]:
    """The fields driven by the parameter a ``["parameters", i, "value"]`` path addresses (none for any other path)."""
    return [field for field, _ in _bindings(content, path)[1]]


def _length_field(content: dict[str, Any], path: list[str | int]) -> bool:
    """A field a stated length fixes: a part dimension, an assembly's overall size, or a millimetre parameter that
    drives geometry (system quantities such as a wheelbase or track have no single part field)."""
    if path[0] == "assembly_envelope":
        return len(path) == 4 and path[2] == "size" and path[3] in (0, 1, 2)
    if path[0] == "parameters":
        return bool(_bound_fields(content, path)) and content["parameters"][path[1]].get("unit") == "mm"
    return path[0] == "part_requirements" and len(path) >= 4


def _role(path: list[str | int]) -> str:
    """How a length field is written: "dia" (a diameter), "radius" or "" (a plain size), by its last key."""
    key = next((p for p in reversed(path) if isinstance(p, str)), "")
    return "dia" if key.endswith("diameter") else "radius" if key.endswith("radius") else ""


def _length_targets(content: dict[str, Any], path: list[str | int], value: Any) -> list[tuple[str, float, bool]]:
    """What a stated length must match for a length constraint of ``value`` on ``path``: (field role, value, direct)
    for ``design_quote.for_field``. A field matches by its own role (``_role``). A parameter matches by the role of each
    field an identity binding drives ("top_side"); a field it drives through an expression ("2*col_r") matches at its
    evaluated value by that field's role, and the parameter's own value by the role its key or label names (…radius /
    …diameter / 半径 / 直径), else as a plain value. ``direct`` marks the targets in the parameter's own terms
    (``stated_mm``)."""
    from .design_params import ExpressionError, evaluate

    if path[0] != "parameters":
        return [(_role(path), value, True)]
    key, bound = _bindings(content, path)
    targets = [(_role(field), value, True) for field, expr in bound if expr.strip() == key]
    driven = [(field, expr) for field, expr in bound if expr.strip() != key]
    if driven and isinstance(value, (int, float)) and not isinstance(value, bool):
        values = {p["key"]: float(p["value"]) for p in content.get("parameters") or []
                  if isinstance(p, dict) and isinstance(p.get("value"), (int, float)) and "key" in p}
        values[key] = float(value)
        for field, expr in driven:
            try:
                targets.append((_role(field), evaluate(expr, values), False))
            except ExpressionError:
                continue
        words = " ".join(str(content["parameters"][path[1]].get(k) or "") for k in ("key", "label")).casefold()
        own = "radius" if re.search(r"radius|半径", words) else "dia" if re.search(r"diameter|直径", words) else ""
        targets.append((own, value, True))
    return targets or [("", value, True)]


def _field_key(path: list[str | int], anchor: dict[str, str] | None) -> tuple | None:
    """A field's identity across versions: its collection, semantic anchor and the path below that anchor (array
    positions may move between versions; the anchor does not)."""
    if not path or not anchor:
        return None
    return (str(path[0]), *sorted(anchor.items()), *path[3 if path[0] == "part_requirements" else 2:])


def _field(content: dict[str, Any], path: list[str | int]) -> tuple | None:
    return _field_key(path, semantic_anchor(content, path))


#: The words a millimetre parameter's key or label uses for a dimension label's kind (``_dimension_path``).
_KIND_WORDS = (("length", "长"), ("width", "宽"), ("height", "高"), ("thickness", "厚"), ("diameter", "直径", "孔径"),
               ("radius", "半径"), ("depth", "深"))


def _position(path: list[str | int]) -> bool:
    """A field that only places something: a hole's entry coordinate or an instance's placement translate."""
    return (len(path) == 6 and path[0] == "part_requirements" and path[3] == "entries"
            or len(path) == 5 and path[0] == "instances" and path[2:4] == ["placement", "translate"])


def _dimension_path(content: dict[str, Any], path: list[str | int], label: str, owners: set[str] | None = None) -> bool:
    """``path`` is the field a ``label`` dimension states (of a component in ``owners``, when given): an envelope's or an
    assembly's size on the label's axis, or a prism's ``s1`` from ``s0`` 0 along that axis (the body's extent); a
    requirement's depth, diameter or radius, also one key down (a counterbore's depth, a band's outer diameter; never
    inside a list such as entries, voids or edge_rounds). A parameter is when a field its bindings drive is. Only a
    diameter or radius with no field of its own (a pitch circle) may be a parameter by name: a millimetre parameter
    whose key or label names that kind (直径 / diameter, 半径 / radius) and whose bindings drive only positions
    (``_position``), one of them of that component. A length, width, height, thickness or depth has a field of its own,
    so a parameter that does not drive that field states none of it; an unbound parameter states nothing (task
    11-27-ux-first-minutes, R17-1 / R17-5, Gate GC2)."""
    if path[:1] == ["parameters"]:
        fields = _bound_fields(content, path)
        if any(_dimension_path(content, field, label, owners) for field in fields):
            return True
        kind = next((kind for kind in _KIND_WORDS if any(word in label.casefold() for word in kind)), ())
        if kind[:1] not in (("diameter",), ("radius",)) or not fields or not all(map(_position, fields)):
            return False
        parameter = content["parameters"][path[1]]
        words = " ".join(str(parameter.get(k) or "") for k in ("key", "label")).casefold()
        return (parameter.get("unit") == "mm" and any(word in words for word in kind)
                and any(owners is None or semantic_anchor(content, field).get("definition_key") in owners for field in fields))
    if owners is not None and semantic_anchor(content, path).get("definition_key") not in owners:
        return False
    label = label.casefold()
    if len(path) == 4 and path[0] == "assembly_envelope":
        return label in _AXIS and path[2:] == ["size", _AXIS[label]]
    if len(path) < 4 or path[0] != "part_requirements":
        return False
    try:
        requirement = content[path[0]][path[1]][path[2]]
    except (KeyError, IndexError, TypeError):
        return False
    tail = path[3:]
    if label in _AXIS:
        axis = _AXIS[label]
        if requirement["kind"] == "envelope":
            return tail == ["size", axis]
        normal = (requirement.get("plane") or {}).get("normal") or []
        return (requirement["kind"] == "prism" and tail == ["s1"] and not requirement.get("s0") and len(normal) == 3
                and abs(normal[axis]) > 1e-9 and all(abs(n) < 1e-9 for i, n in enumerate(normal) if i != axis))
    field = "depth" if label in {"depth", "深度", "深"} else "diameter" if label in {"diameter", "直径", "孔径"} else "radius"
    if tail == [field]:
        return field in requirement
    if len(tail) != 2 or tail[1] != field or not isinstance(tail[0], str):
        return False
    holder = requirement.get(tail[0])
    return (requirement["kind"] == "band" and tail[0] == "outer" and field == "diameter"
            or isinstance(holder, dict) and field in holder)


def _dimension_key(content: dict[str, Any], owner: str | None, label: str) -> tuple | None:
    """Only a unique typed field can be superseded by a later bound free-text reply."""
    if owner is None:
        return None
    label = label.casefold()
    requirements = content["part_requirements"].get(owner)
    if requirements is None:
        return ("dimension", owner, "size", _AXIS[label]) if label in _AXIS else None
    candidates = []
    for index, requirement in enumerate(requirements):
        tails = [["size", _AXIS[label]]] if label in _AXIS else [["depth"], ["diameter"], ["radius"], ["outer", "diameter"]]
        for tail in tails:
            if _dimension_path(content, ["part_requirements", owner, index, *tail], label):
                candidates.append(("dimension", owner, requirement["id"], *tail))
    return candidates[0] if len(candidates) == 1 else None


def _material_mentions(sentence: str):
    from ..domain.materials import MATERIALS

    tokens = dict(_MATERIALS)
    for material in MATERIALS.values():
        tokens.update({alias: 'grade:' + alias for alias in (material.id, *material.aliases)})
    # An explicitly named unpriced alloy is still a source constraint, not permission to substitute a priced one.
    for match in re.finditer(r'(?<![a-z0-9.])(?:AL|AA)?[1-8]\d{3}(?:-?T\d+)?(?![a-z0-9.])', sentence, re.I):
        if (match[0][:2].upper() in {'AL', 'AA'} or re.match(r'\s*(铝|alumin(?:i)?um)', sentence[match.end():], re.I)
                or re.search(r'(铝合金|铝|alumin(?:i)?um)\s*$', sentence[:match.start()], re.I)):
            tokens.setdefault(match[0], 'grade:' + match[0])
    mentions = []
    for token, material in tokens.items():
        match = re.search((r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])") if token.isascii() else re.escape(token), sentence, re.I)
        if match:
            # Numeric aliases are not material declarations when they are a dimension value.
            if re.fullmatch(r'\d+(\.\d+)?', token) and (
                    re.match(r'\s*(mm|cm|毫米|厘米|m\b|米|kg|公斤|个|件|套|parts?\b|units?\b|[x×*]\s*\d)', sentence[match.end():], re.I)
                    or re.search(r'\d\s*[x×*]\s*$', sentence[:match.start()], re.I)
                    or any(m.start() <= match.start() < m.end() for m in _DIMENSION.finditer(sentence))):
                continue
            mentions.append((match, material))
    for match, material in mentions:
        # A grade/longer family owns its whole spelling (e.g. POM's alias 赛钢 is not a steel request).
        if any(other.start() <= match.start() and other.end() >= match.end()
               and other.end() - other.start() > match.end() - match.start() for other, _ in mentions):
            continue
        prefix = re.split(r"[,，]", sentence[:match.start()])[-1]
        excluded = bool(re.search(r"(?:not\s+(?:use\s+)?|without\s+|不要(?:用|使用)?|不(?:用|使用|要)|不得(?:用|使用)?|不是)\s*$", prefix, re.I))
        yield match, material, excluded


def _material_matches(actual: str, material: str) -> bool:
    from ..domain.materials import find_material

    known = find_material(actual)
    if material.startswith('grade:'):
        requested = material.removeprefix('grade:')
        expected = find_material(requested)
        if known is not None and expected is not None:
            same_grade = known.id == expected.id
        else:
            # Normalize only spelling prefixes, not grade/temper differences; no unknown value is replaced.
            def normalize(value: str) -> str:
                return re.sub(r'^(AL|AA)(?=\d)', '', re.sub(r'[\s\-_/]', '', value.upper()))

            same_grade = normalize(actual) == normalize(requested)
        requested_temper = re.search(r'T\d+|(?<=POM-)[CH]$', requested, re.I)
        actual_temper = re.search(r'T\d+|(?<=POM-)[CH]$', actual, re.I)
        return same_grade and (requested_temper is None or actual_temper is not None
            and requested_temper[0].upper() == actual_temper[0].upper())
    if known is not None:
        return known.family == material or material == 'steel' and known.family in {'carbon_steel', 'stainless_steel'}
    if material == 'aluminium' and re.fullmatch(r'(AL|AA)[1-8]\d{3}(-?T\d+)?', actual, re.I):
        return True
    return any(alias in actual.casefold() for alias, category in _MATERIALS.items() if category == material)


def _quantity_match(sentence: str, name: str) -> tuple[re.Match[str], int] | None:
    """A count stated right before a component name ("3 Brackets", "四条支腿", "两根A臂")."""
    for match in re.finditer(_VALUE + r"\s*" + re.escape(name) + r"s?", sentence, re.I):
        if (count := _count(match)) is not None:
            return match, count
    return None


#: The revision of a field no text states: below every text's (``latest.get(key, UNSTATED)``), so each statement is covered.
UNSTATED = -(10 ** 6)


def _source_revisions(texts: list[str], content: dict[str, Any], continued: int = 0
                      ) -> tuple[list[tuple[int, str, str]], dict[tuple, int]]:
    # Original text and original constraints share one revision; only bound replies can replace them. Each sentence
    # comes with its text: the quote reader reads a statement in its text (a unit stated once for the text applies).
    # The first ``continued`` texts are the earlier requests this one continues (``_source_texts``: a text and its
    # constraints each, oldest first): each request its own revision, the newest -2, the oldest -1 - continued // 2. Then
    # every statement is recorded, the request's own (-1) too, so a field a later request (a middle one of a chain
    # included) or this one states again supersedes the older words. Without them every revision and record is as
    # before (texts -1, replies >= 0, only replies recorded).
    sentences = [(-2 - (continued - 1 - i) // 2 if i < continued else max(-1, i - continued - 2), sentence, text)
                 for i, text in enumerate(texts) for sentence in re.split(r"[。\n;；!?！？]|\.(?!\d)", text)]
    latest: dict[tuple, int] = {}
    part_keys = {d["key"] for d in content["definitions"] if d["kind"] != "assembly"}
    for revision, sentence, _ in sentences:
        if revision < 0 and not continued:
            continue
        for match, _ in _dimensions(sentence):
            key = _dimension_key(content, _dimension_owner(sentence, match, content), match["label"])
            if key is not None:
                latest[key] = revision
        owners = _owners(sentence, content)
        material_owners = owners if owners else part_keys
        if len(material_owners) == 1 and material_owners <= part_keys and any(not excluded for _, _, excluded in _material_mentions(sentence)):
            latest[("material", next(iter(material_owners)))] = revision
        for definition in content["definitions"]:
            if any(name and _quantity_match(sentence, name) for name in [definition.get("name", ""), *definition.get("aliases", [])]):
                latest[("quantity", definition["key"])] = revision
    return sentences, latest


def _continued_texts(source: dict[str, Any]) -> list[str]:
    """The words of the earlier requests this request continues (``continued``, oldest first; task 11-26-ai-assembly-p0
    design §4.4): each one's text and constraints, as this request's own older words (quotable and covered)."""
    return [text for entry in source.get("continued") or [] if isinstance(entry, dict)
            for text in (str(entry.get("text") or ""), str(entry.get("constraints") or ""))]


def _source_texts(source: dict[str, Any]) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    """This request's human texts oldest first and each bound reply with its revision; the request and its
    constraints share revision -1. The continued requests' words come first (revision -2, ``_source_revisions``)."""
    older = _continued_texts(source)
    texts = [*older, str(source.get("text") or ""), str(source.get("constraints") or "")]
    replies: list[tuple[int, dict[str, Any]]] = []
    for row in source.get("user_responses") or []:
        if isinstance(row, dict):
            replies.append((len(texts) - len(older) - 2, row))
            texts.append(str(row.get("text") or ""))
    return texts, replies


#: The web's change-only Apply clause of one typed answer (task 11-27-ux-first-minutes design §6.2): "将{label}改为{value}
#: {unit}" / "Change {label} to {value} {unit}" (a boolean as 是 / 否, yes / no), between the "；" / "; " that join them.
_APPLY_FORMS = ((r"将\s*", r"\s*改为\s*", "是", "否"), (r"change\s+", r"\s+to\s+", "yes", "no"))
_CLAUSE_START, _CLAUSE_END = r"(?:^|(?<=[；;\n]))\s*", r"\s*(?=[；;\n]|$)"
_APPLY_NUMBER = r"(?P<number>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?)"


def _without_answers(text: str, overrides: list[dict[str, Any]]) -> str:
    """``text`` without each clause that states exactly one of ``overrides`` (this request's typed answers) in the web's
    Apply form (``_APPLY_FORMS``). Such a clause says only what its typed answer says, which holds on its own
    (:func:`honoured_overrides`); read as a statement, its label could state a size ("齿宽1" reads 宽 1 mm, "Width 1")
    or a material of every part (a question "材料" naming no part). A clause with another value or more words is still
    read; quotes read the text as it was."""
    for override in overrides:
        label, value, unit = override.get("label"), override.get("value"), override.get("unit")
        if not isinstance(label, str) or not label.strip() or value is None:
            continue
        number = type(value) in (int, float)
        for before, after, yes, no in _APPLY_FORMS:
            shown = (yes if value else no) if type(value) is bool else _APPLY_NUMBER if number else re.escape(str(value))
            pattern = (_CLAUSE_START + before + re.escape(label) + after + shown
                       + (r"(?:\s*" + re.escape(str(unit)) + ")?" if unit else "") + _CLAUSE_END)
            text = re.sub(pattern, lambda m: "\n" if not number or _equal(float(m["number"]), float(value)) else m[0],
                          text, flags=re.I)
    return text


def human_texts(source: dict[str, Any]) -> list[str]:
    """Every human text a literal quote may cite: a revised design's earlier requests (``lineage``, each with the requests
    it continued), then this one (its continued requests first)."""
    return [text for entry in [*(source.get("lineage") or []), source] for text in _source_texts(entry)[0]]


def _renewed(content: dict[str, Any], source: dict[str, Any]) -> set[tuple]:
    """The fields this request itself states: a hard constraint quoting its own words, or one of its typed answers."""
    texts, _ = _source_texts(source)
    fields = {_field(content, c["field_path"]) for c in content.get("hard_constraints") or []
              if _literal(c["source_quote"], texts)}
    fields |= {_field(content, o.get("field_path") or []) for o in source.get("parameter_overrides") or []}
    return fields - {None}


def honoured_overrides(content: dict[str, Any], source: dict[str, Any]) -> list[dict[str, Any]]:
    """The typed answers a version keeps: this request's, then those its revised design carried (``carried``) unless
    this request states the same field again."""
    renewed = _renewed(content, source)
    carried = (source.get("carried") or {}).get("parameter_overrides") or []
    return [*(source.get("parameter_overrides") or []),
            *(o for o in carried if _field_key(o["field_path"], o.get("semantic_anchor")) not in renewed)]


def carried_records(content: dict[str, Any], source: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """A version's typed user authority, which a revision of it carries: its hard constraints and the typed answers it
    keeps, each with its semantic anchor (a constraint on a field stands for an older answer on it)."""
    constraints = [{**c, "semantic_anchor": semantic_anchor(content, c["field_path"])} for c in content.get("hard_constraints") or []]
    fields = {_field(content, c["field_path"]) for c in constraints}
    overrides = []
    for override in honoured_overrides(content, source):
        field = _field(content, override["field_path"])
        if field not in fields:
            fields.add(field)
            overrides.append({"semantic_anchor": semantic_anchor(content, override["field_path"]), **override})
    return {"hard_constraints": constraints, "parameter_overrides": overrides}


def effective_parameter_overrides(prior_plan: dict[str, Any], source_snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep this request's typed answers unless a provably later bound reply revises their exact semantic field.

    Question UUIDs identify the actual persisted answer event. A missing receipt, same-response
    ambiguity and changed array owners all retain the typed choice for normal validation to resolve.
    Raw replies and immutable choice receipts remain untouched.
    """
    texts, replies = _source_texts(source_snapshot)
    _, latest = _source_revisions(texts, prior_plan, len(_continued_texts(source_snapshot)))
    effective = []
    for override in source_snapshot.get("parameter_overrides") or []:
        path = override.get("field_path") or []
        anchor = semantic_anchor(prior_plan, path)
        events = [revision for revision, response in replies for answer in response.get("answers") or []
                  if override.get("question_id") and answer.get("question_id") == override["question_id"]]
        key = None
        if anchor and override.get("semantic_anchor") == anchor:
            owner = anchor.get("definition_key")
            if path[0] == "part_requirements":
                key = ("dimension", owner, anchor["requirement_id"], *path[3:])
            elif path[0] == "assembly_envelope":
                key = ("dimension", owner, *path[2:])
            elif len(path) == 3 and path[0] == "definitions" and path[2] == "material":
                key = ("material", owner)
            elif len(path) == 2 and path[0] == "quantities":
                key = ("quantity", owner)
        if not events or key is None or latest.get(key, UNSTATED) <= max(events):
            effective.append(override)
    return effective


def _refuse(report: Callable[..., None], constraint: dict[str, Any], message: str, failed: str, *,
            code: str = "design_constraint_mismatch", **extra: Any) -> None:
    """A hard constraint's refusal, saying what the server read: ``id``, ``failed`` (the cause), ``field_path``,
    ``value``, the cause's own key (``actual``, ``stated_counts``, ``stated_mm``), then ``source_quote`` last, so the
    record bound (``design_agent.bounded_validation_issues``, which drops keys from the end) drops the quote first."""
    report(message, code=code, id=constraint["id"], failed=failed, field_path=constraint["field_path"],
           value=constraint["value"], **extra, source_quote=constraint["source_quote"])


def _validate_constraints(content: dict[str, Any], source: dict[str, Any], quantities: Counter[str],
                          report: Callable[..., None] = _fail) -> None:
    """Typed user authority: each hard constraint quotes a human text literally and fixes its field to a value the quote
    states; typed answers hold; a revision keeps each earlier request's typed record unless this request states that
    field again; this request's explicit dimensions, materials, counts and exclusions are all honoured, and so are the
    words of the earlier requests it continues (``continued``) unless this request or a reply states that field again."""
    texts, _ = _source_texts(source)
    quotable = human_texts(source)
    constraints = content["hard_constraints"]
    overrides = source.get("parameter_overrides") or []
    renewed = _renewed(content, source)
    for record in (source.get("carried") or {}).get("hard_constraints") or []:
        field = _field_key(record["field_path"], record["semantic_anchor"])
        if field not in renewed and not any(_field(content, c["field_path"]) == field and _equal(c["value"], record["value"])
                                            for c in constraints):
            report("an earlier user constraint was dropped; keep it or replace it with a constraint quoting this request",
                  code="design_constraint_missing", id=record["id"], source_quote=record["source_quote"])
    for override in honoured_overrides(content, source):
        path, expected = override.get("field_path") or [], override.get("value")
        actual_anchor = semantic_anchor(content, path)
        if not path or not _equal(_path_value(content, path, quantities), expected):
            report("user constraint override was changed or omitted", code="design_constraint_mismatch", field_path=path)
        if override.get("semantic_anchor") and override["semantic_anchor"] != actual_anchor:
            report("user constraint override changed its semantic owner", code="design_constraint_mismatch", field_path=path)
    for deliverable in content.get("deliverables") or []:
        if deliverable.get("source_quote") and not _literal(deliverable["source_quote"], quotable):
            report("a deliverable's source_quote must be the human's exact words", code="design_constraint_mismatch",
                  deliverable=deliverable["kind"])
    for constraint in constraints:
        path, quote, value = constraint["field_path"], constraint["source_quote"], constraint["value"]
        found = _literal(quote, quotable)
        if not found:
            _refuse(report, constraint, "a hard constraint's source_quote must be the human's exact words",
                    "quote_not_in_source")
        held = _path_value(content, path, quantities)
        if not _equal(held, value):
            _refuse(report, constraint, "a hard constraint's value differs from its field in the design", "value_differs",
                    actual=held)
        lengths, counts = _stated(quote, found)  # read where the person wrote it
        if path[0] == "definitions" and path[-1] == "material":
            if str(value).casefold() not in quote.casefold() and not any(
                    not excluded and _material_matches(str(value), material) for _, material, excluded in _material_mentions(quote)):
                _refuse(report, constraint, "material constraint differs from its source", "material_not_stated")
        elif (len(path) == 3 and path[0] == "definitions" and path[-1] == "number"
              and semantic_anchor(content, path).get("definition_key") == content["root"]):
            label = r"(?:编号|零件号|图号|(?<!\w)(?i:part\s+(?:number|no\.?)|p/n))\s*(?:(?i:is)|为|是)?\s*[:：=]?\s*[\"'“‘]?"
            if not isinstance(value, str) or not value.strip() or not re.search(label + re.escape(value) + r"(?![\w.-])", quote):
                _refuse(report, constraint, "part number constraint differs from its explicit source", "part_number_not_stated")
        elif path[0] == "quantities":
            if value not in counts:
                _refuse(report, constraint, "quantity constraint differs from its source", "count_not_stated",
                        stated_counts=sorted(counts)[:8])
        elif _length_field(content, path):
            targets = _length_targets(content, path, value)  # which part or axis a size is of: not checked (D §3.0)
            if not any(_equal(length, target) for role, target, _ in targets for length in for_field(lengths, role)):
                stated = {length for role, _, direct in targets if direct for length in for_field(lengths, role)}
                _refuse(report, constraint, "length constraint differs from its source", "length_not_stated",
                        stated_mm=sorted(stated)[:8])
        else:
            # A parameter's value is a length field only as a bound millimetre parameter (``_length_field``): say so.
            needs = ({"needs": "a millimetre parameter that a binding uses (a count, module or angle is the parameter's "
                               "value, no hard constraint)"}
                     if len(path) == 3 and path[0] == "parameters" and path[2] == "value" else {})
            _refuse(report, constraint, "this source constraint needs a supported typed field", "unsupported_field",
                    code="design_constraint_unsupported", **needs)
    # Independently enumerate this request's explicit statements; model-written coverage is not proof of completeness.
    # A definition that reuses an existing revision (source.existing, IS-R06) is that stored geometry: a dimension the
    # person states of it describes the revision, it is no modelling input and has no field to fix. A statement is
    # skipped only when a later text states the same field (default UNSTATED: a continued statement the request does not
    # restate is still covered). A clause of this request's text that states exactly one of its typed answers in the
    # web's Apply form is that answer, not a statement (``_without_answers``).
    reused = {d["key"] for d in content["definitions"] if d.get("source")}
    own = len(_continued_texts(source))
    texts[own] = _without_answers(texts[own], overrides)
    sentences, latest = _source_revisions(texts, content, own)
    for source_revision, sentence, text in sentences:
        owners = _owners(sentence, content)
        for match, _ in _dimensions(sentence):
            owner = _dimension_owner(sentence, match, content)
            if owner in reused or latest.get(_dimension_key(content, owner, match["label"]), UNSTATED) > source_revision:
                continue
            # The statement's sizes as the quote check reads them in its text (its unit, the text's, the clause's one).
            fragment = match.group(0)
            read = {length for length, _ in _stated(fragment, _literal(fragment, [text]))[0]}
            if not read:  # no length there (an angle, a non-length unit, a code): nothing a constraint could fix
                continue
            covered = [c for c in constraints if _literal(fragment, [c["source_quote"]])
                       and any(_equal(c["value"], length) for length in read)
                       and owner is not None and _dimension_path(content, c["field_path"], match["label"], {owner})]
            replaced = any(owner is not None and _dimension_path(content, o["field_path"], match["label"], {owner})
                           for o in overrides)
            if not covered and not replaced:
                report("explicit user dimension constraint is missing", code="design_constraint_missing", source_quote=match.group(0))
        for material_match, material, excluded in _material_mentions(sentence):
            targets = [d for d in content["definitions"] if d["kind"] != "assembly" and (not owners or d["key"] in owners)]
            if owners and not targets:
                report("explicit user material constraint names an unsupported assembly scope", code="design_constraint_unsupported",
                      definitions=sorted(owners))
            for definition in targets:
                path = ["definitions", content["definitions"].index(definition), "material"]
                if (any(o["field_path"] == path for o in overrides)
                        or not excluded and latest.get(("material", definition["key"]), UNSTATED) > source_revision):
                    continue
                actual = str(definition.get("material") or "").casefold()
                matches = _material_matches(actual, material)
                if matches == excluded:
                    report("explicit user material constraint was changed", code="design_constraint_mismatch", definition=definition["key"])
                if not excluded and not any(c["field_path"] == path and _literal(material_match.group(0), [c["source_quote"]])
                                            for c in constraints):
                    report("explicit user material constraint is missing", code="design_constraint_missing", definition=definition["key"])
        # Excluding a named component is a source rule even if no model constraint reports it.
        for definition in content["definitions"]:
            names = [definition.get("name", ""), *definition.get("aliases", [])]
            if any(n and re.search(r"(?:不要|不含|排除|without\s+|exclude\s+)" + re.escape(n), sentence, re.I) for n in names):
                report("design includes a component explicitly excluded by the user", code="design_constraint_mismatch", definition=definition["key"])
            for name in names:
                stated = _quantity_match(sentence, name) if name else None
                if stated:
                    match, count = stated
                    path = ["quantities", definition["key"]]
                    if (any(o["field_path"] == path for o in overrides)
                            or latest.get(("quantity", definition["key"]), UNSTATED) > source_revision):
                        continue
                    if count != quantities[definition["key"]]:
                        report("explicit user quantity constraint was changed", code="design_constraint_mismatch", definition=definition["key"])
                    if not any(c["field_path"] == path and _literal(match.group(0), [c["source_quote"]]) for c in constraints):
                        report("explicit user quantity constraint is missing", code="design_constraint_missing", definition=definition["key"])


def _checked_plan(content: DesignPlanContent | dict[str, Any]) -> tuple[DesignPlanContent, dict[str, Any], Counter[str]]:
    """The schema, identity, graph, requirement, relation and interface contract, before any derived value is checked."""
    raw = content.model_dump(mode="json") if isinstance(content, DesignPlanContent) else content
    if not _finite(raw):
        _fail("design numbers must be finite")
    try:
        plan = DesignPlanContent.model_validate(raw)
    except (ValidationError, TypeError, ValueError) as exc:
        _fail("design plan schema is invalid", problems=str(exc)[:4000])
    data = plan.model_dump(mode="json")
    for collection, key in (("definitions", "key"), ("instances", "key"), ("relations", "key"), ("facts", "id"),
                            ("interfaces", "key"), ("decisions", "id"), ("hard_constraints", "id"), ("questions", "id"),
                            ("parameters", "key"), ("overlaps", "key")):
        occurrences: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for index, item in enumerate(data.get(collection, [])):  # empty parameters / overlaps are left out of the dump
            occurrences[item[key]].append({"index": index, **({"owner": item["owner"]} if "owner" in item else {})})
        duplicates = [{key: value, "occurrences": entries} for value, entries in occurrences.items() if len(entries) > 1]
        if duplicates:
            _fail("design identifiers must be globally unique within their collection, including across owners",
                  collection=collection, scope="global", duplicates=duplicates)
    definitions = {d.key: d for d in plan.definitions}
    instances = {i.key: i for i in plan.instances}
    if any(not re.fullmatch(r"D-\d{2,}", key) for key in definitions) or any(not re.fullmatch(r"I-\d{2,}", key) for key in instances):
        _fail("design definitions and instances need canonical stable IDs")
    if plan.root not in definitions:
        _fail("design root must name an existing definition")
    part_root = definitions[plan.root].kind != "assembly"
    if part_root:
        if len(definitions) != 1 or plan.instances or plan.relations or plan.locked_placements:
            _fail("a single-part design must contain only its root part without assembly structure")
        if any(item.kind in {"assembly_step", "assembly_dwg"} for item in plan.deliverables):
            _fail("a single-part design cannot request an assembly export")
        if len(definitions[plan.root].material or "") > 40:
            _fail("a single-part material designation must fit the part metadata limit",
                  code="design_part_metadata_invalid", definition=plan.root, max_length=40)
        if len(definitions[plan.root].number or "") > 80:
            _fail("a single-part number must fit the part metadata limit",
                  code="design_part_metadata_invalid", definition=plan.root, max_length=80)
    for instance in plan.instances:
        if instance.definition not in definitions or instance.parent not in definitions or definitions[instance.parent].kind != "assembly":
            _fail("design instance references a missing definition or non-assembly parent", instance=instance.key)
        if instance.placement is None:
            _fail("design instances require an explicit local pose", instance=instance.key)
    # Occurrences, quantities and required connections count every pattern copy and mirrored module.
    view = expand_patterns(data)
    kinds = {d["key"]: d["kind"] for d in view["definitions"]}
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in view["instances"]:
        children[item["parent"]].append(item)
    reachable: set[str] = set()
    paths: set[str] = set()
    quantities: Counter[str] = Counter()
    if part_root:
        quantities[plan.root] = 1

    def visit(key: str, ancestors: tuple[str, ...], path: str) -> None:
        if key in ancestors or len(ancestors) > 12:
            _fail("design graph has a cycle or exceeds its depth bound")
        reachable.add(key)
        if kinds[key] == "assembly" and not children[key]:
            _fail("design assembly cannot be empty", definition=key)
        for child in children[key]:
            full = f"{path}/{child['key']}" if path else child["key"]
            paths.add(full)
            quantities[child["definition"]] += 1
            if len(paths) > MAX_OCCURRENCES:
                _fail(f"expanded design exceeds {MAX_OCCURRENCES} occurrences")
            visit(child["definition"], (*ancestors, key), full)

    visit(plan.root, (), "")
    if unreachable := set(definitions) - reachable:
        _fail("design has unreachable definitions", definitions=sorted(unreachable))
    if any(p not in paths for p in plan.locked_placements):
        _fail("locked design placements must name exact occurrence paths")
    # IS-R06: a source.existing part is that revision's stored geometry (checked when it was saved): never modelled, so it
    # has no requirements and the design-time part and preflight checks skip it; the post-build checks load its STEP.
    existing = {d.key for d in plan.definitions if d.source is not None}
    if reused_assemblies := sorted(k for k in existing if definitions[k].kind == "assembly"):
        _fail("source.existing names a part revision; an assembly definition cannot reuse one", definitions=reused_assemblies)
    parts = {d.key for d in plan.definitions if d.kind != "assembly"} - existing
    if set(plan.part_requirements) != parts:
        _fail("design requirements must cover exactly every modelled part definition (none for a source.existing one)",
              missing=sorted(parts - set(plan.part_requirements)), extra=sorted(set(plan.part_requirements) - parts))
    # RD-A02: a declared embedding names two different planned part instances (pattern and mirrored copies included);
    # the check matches a leaf's own key only, so a sub-assembly instance key would declare nothing
    occurrences = {i["key"] for i in view["instances"] if kinds[i["definition"]] != "assembly"}
    for overlap in plan.overlaps:
        if overlap.a == overlap.b or not {overlap.a, overlap.b} <= occurrences:
            _fail("a declared overlap names two different planned part instance keys (I-xx)", code="design_overlap_invalid",
                  overlap=overlap.key, a=overlap.a, b=overlap.b)
    for key, requirements in plan.part_requirements.items():
        if not 1 <= len(requirements) <= 128 or sum(r.kind == "envelope" for r in requirements) != 1:
            _fail("each design part requires one envelope and a bounded requirement set", definition=key)
        if gate(requirements) or any(r.assumed for r in requirements):
            _fail("design requirements must resolve critical fields without assumed geometry", definition=key)
        if any(r.kind == "envelope" and r.min is None for r in requirements):
            _fail("design part envelope must pin its local origin with min XYZ", definition=key)
        if definitions[key].template is not None:
            _fail("design parts must pass the independent modeling path; templates are not accepted", definition=key)
        for requirement in requirements:
            if any(e.source != "design_plan" or e.ref != f"{key}/{requirement.id}" or e.value is not None for e in requirement.evidence) or not requirement.evidence:
                _fail("design requirements cite their own server-bound definition and requirement", definition=key, requirement=requirement.id)
    for relation in plan.relations:
        fields = {"fixed": {}, "parallel": {}, "perpendicular": {}, "coaxial": {"aligned": (bool,)},
            "planar": {"flip": (bool,), "distance": (int, float), "offset": (int, float)},
            "offset": {"distance": (int, float), "flip": (bool,)}, "angle": {"angle": (int, float)},
            "pattern_match": {"shift": (int,)}}[relation.kind]
        required = {"offset": {"distance"}, "angle": {"angle"}}.get(relation.kind, set())
        if (required - relation.params.keys() or any(k not in fields or type(v) not in fields[k] for k, v in relation.params.items())
                or {"distance", "offset"} <= relation.params.keys()):
            _fail("design relation parameters must use the supported solver fields and types", relation=relation.key)
        endpoints = [relation.a.instance, relation.b.instance]
        owners = [e[1:] if e.startswith("@") else instances[e].parent if e in instances else None for e in endpoints]
        if None in owners or owners[0] != owners[1] or owners[0] not in children or endpoints[0] == endpoints[1]:
            _fail("design relations must join concrete children of the same assembly or its own frame", relation=relation.key)
    fact_ids = {f.id for f in plan.facts}
    for item in [*plan.definitions, *plan.instances, *plan.relations]:
        if set(item.fact_ids) - fact_ids:
            _fail("design references missing facts")
    for interface in plan.interfaces:
        if interface.owner not in definitions or interface.at is None or interface.kind in {"axis", "plane"} and not interface.dir:
            _fail("design interfaces need concrete owner and local geometry", interface=interface.key)
        if interface.dir and sum(v * v for v in interface.dir) < 1e-12:
            _fail("design interface direction cannot be zero", interface=interface.key)
    return plan, data, quantities


def _validate_connections(data: dict[str, Any], report: Callable[..., None] = _fail) -> None:
    """Connectivity is independent of source/geometry once instance and relation owners are valid."""
    view = expand_patterns(data)
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in view["instances"]:
        children[item["parent"]].append(item)
    graphs: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    parents = {item["key"]: item["parent"] for item in view["instances"]}
    for relation in view["relations"]:
        a, b = relation["a"]["instance"], relation["b"]["instance"]
        owner = a[1:] if a.startswith("@") else parents[a]
        graphs[owner][a].add(b)
        graphs[owner][b].add(a)
    for owner, items in children.items():
        if len(items) < 2:
            continue
        seen, pending = set(), [items[0]["key"]]
        while pending:
            key = pending.pop()
            if key not in seen:
                seen.add(key)
                pending.extend(graphs[owner][key] - seen)
        if loose := sorted({i["key"] for i in items} - seen):
            report("multi-component design assembly needs connected required relations", code="design_relations_missing",
                  definition=owner, unconnected=loose[:8],
                  **({"fix": "a pattern copy I-xx.k relates only through a seed relation whose other end is a pattern "
                             "interface if.<key>, which binds copy k to if.<key>.axis[k]"} if any("." in k for k in loose) else {}))


def _mirror_source(definitions: dict[str, dict[str, Any]], key: str, spec: dict[str, Any],
                   requirements: dict[str, Any]) -> None:
    """A ``mirror_of`` names a non-mirrored definition of its own kind: a part with requirements, or an assembly."""
    source = definitions.get(spec["definition"])
    if (source is None or source.get("mirror_of") or (source["kind"] == "assembly") != (definitions[key]["kind"] == "assembly")
            or source["kind"] != "assembly" and spec["definition"] not in requirements):
        _fail("mirror_of names another non-mirrored definition of the same kind: a part with its own requirements, "
              "or an assembly", code="design_mirror_invalid", definition=key, mirror_of=spec)


def _derive_mirrors(data: dict[str, Any]) -> dict[str, Any]:
    """Handed copies: each ``mirror_of`` part's requirements, and the interfaces of each ``mirror_of`` part or assembly
    unless the author declared its own. A mirrored assembly's children stay a view (:func:`_mirror_modules`).

    Derived interfaces are replaced in place and stale ones dropped, so array positions of the author's interfaces
    stay stable and a normalized plan derives to itself.
    """
    from ..cad.mirror_reqs import MirrorUnsupported, is_mirror_interface, mirror_interface, mirror_requirements
    from ..cad.requirements import RequirementList

    definitions = {d["key"]: d for d in data["definitions"]}
    mirrored = {key: d["mirror_of"] for key, d in definitions.items() if d.get("mirror_of")}
    kept = [i for i in data["interfaces"] if not is_mirror_interface(i, data["definitions"])]
    if not mirrored and len(kept) == len(data["interfaces"]):
        return data
    out = {**data, "part_requirements": dict(data["part_requirements"])}
    derived: dict[tuple[str, str], dict[str, Any]] = {}
    for key, spec in mirrored.items():
        _mirror_source(definitions, key, spec, data["part_requirements"])
        if definitions[key]["kind"] != "assembly":
            try:
                requirements = mirror_requirements(data["part_requirements"][spec["definition"]], spec["plane"],
                                                   evidence_owner=key)
            except MirrorUnsupported as exc:
                _fail(f"this requirement cannot be mirrored exactly: {exc.reason}", code="design_mirror_unsupported",
                      definition=key, source=spec["definition"], requirement=exc.requirement, kind=exc.kind)
            except ValueError as exc:
                _fail("the mirrored requirements are invalid", code="design_mirror_invalid", definition=key,
                      problems=str(exc)[:2000])
            out["part_requirements"][key] = RequirementList.dump_python(requirements, mode="json")
        if any(i["owner"] == key for i in kept):
            continue
        for interface in kept:
            if interface["owner"] == spec["definition"]:
                name = f"{interface['key']}_m"
                if len(name) > 60 or any(i["key"] == name for i in kept) or any(k == name for _, k in derived):
                    _fail("the derived mirrored interface key is too long or already used; declare the mirrored "
                          "definition's interfaces explicitly", code="design_mirror_invalid", definition=key,
                          interface=interface["key"], derived_key=name)
                derived[(key, name)] = mirror_interface(interface, spec["plane"], owner=key, key=name)
    interfaces = []
    for interface in data["interfaces"]:
        if not is_mirror_interface(interface, data["definitions"]):
            interfaces.append(interface)
        elif (interface["owner"], interface["key"]) in derived:
            interfaces.append(derived.pop((interface["owner"], interface["key"])))
    out["interfaces"] = [*interfaces, *derived.values()]
    return out


def _copy_poses(placement: dict[str, Any], pattern: dict[str, Any]) -> list[dict[str, list[float]]]:
    """Local placements of copies 1 … count-1: the pattern's k-th move in the parent frame after the seed's placement.
    A linear copy keeps the seed's rotation angles; a circular step is angle/count for a full turn, else
    angle/(count-1) (the assembly ``pattern_circular`` edit's rule)."""
    from ..cad import assembly_model as am

    translate, rotate = placement.get("translate") or [0.0, 0.0, 0.0], placement.get("rotate") or [0.0, 0.0, 0.0]
    count = pattern["count"]
    if pattern["kind"] == "linear":
        return [{"translate": _clean(t + k * s for t, s in zip(translate, pattern["step"])), "rotate": list(rotate)}
                for k in range(1, count)]
    angle = pattern["angle"]
    step = angle / count if abs(angle - 360.0) < 1e-9 else angle / (count - 1)
    seed = am.placement(tuple(translate), tuple(rotate))
    poses = []
    for k in range(1, count):
        world = am.compose(am.rotation_about(tuple(pattern["axis_origin"]), tuple(pattern["axis"]), k * step), seed)
        poses.append({"translate": _clean(world[i][3] for i in range(3)), "rotate": _clean(am.rotation_angles(world))})
    return poses


def _clean(values: Any) -> list[float]:
    """Deterministic JSON of computed coordinates, without float noise or -0.0."""
    return [round(float(v), 9) + 0.0 for v in values]


_PLANES = ("YZ", "ZX", "XY")
#: The local axis along which each frame datum points (an axis, a plane's normal, a frame's Z).
_FRAME_AXIS = {"origin": 2, "X": 0, "Y": 1, "Z": 2, "XY": 2, "YZ": 0, "ZX": 1}


def _reflection(plane: str) -> tuple[tuple[float, ...], ...]:
    """The 4x4 reflection across a principal plane through the origin (not rigid)."""
    from ..cad.mirror_reqs import MIRROR_AXIS

    return tuple(tuple(-1.0 if i == j == MIRROR_AXIS[plane] else float(i == j) for j in range(4)) for i in range(4))


def _mirrored_pattern(pattern: dict[str, Any], plane: str) -> dict[str, Any]:
    """An instance pattern reflected in its parent frame: step ``M·s``; a turn about ``−M·a`` through ``M·o`` by the
    same angle (a reflection reverses the turning sense), so copy k of the mirrored seed is the mirror of copy k."""
    from ..cad.mirror_reqs import mirror_vector

    if pattern["kind"] == "linear":
        return {**pattern, "step": mirror_vector(pattern["step"], plane)}
    return {**pattern, "axis_origin": mirror_vector(pattern["axis_origin"], plane),
            "axis": [-v if v else v for v in mirror_vector(pattern["axis"], plane)]}


def _mirrored_params(kind: str, params: dict[str, Any], signs: list[int], kinds: list[str]) -> dict[str, Any]:
    """A relation's parameters on the reflected datums of its two endpoints.

    An interface maps onto its exact mirror image (sign +1). A frame datum keeps its name; its direction is the reverse
    of the image (sign −1) when the mirror negates that local axis. Reflection keeps distances and the angle between
    two image directions, so with one reversed endpoint coaxial ``aligned`` and two-plane ``flip`` toggle and an angle
    becomes its supplement, and a reversed plane normal negates the signed distance along it. Every residual then
    equals the source relation's."""
    out = dict(params)
    planes = all(k in ("plane", "frame") for k in kinds)
    if signs[0] != signs[1]:
        if kind == "coaxial" and "aligned" in out:
            out["aligned"] = not out["aligned"]
        if kind in ("planar", "offset") and planes:
            if not out.pop("flip", False):
                out["flip"] = True
        if kind == "angle":
            out["angle"] = 180.0 - out["angle"]
    sign = signs[0] if planes or kinds[0] == "plane" else signs[1] if kinds[1] == "plane" else 1
    if kind in ("planar", "offset") and sign < 0:
        out.update({name: -out[name] if out[name] else out[name] for name in ("distance", "offset") if name in out})
    return out


def _mirror_modules(data: dict[str, Any]) -> dict[str, Any]:
    """The occurrence view of every ``mirror_of`` assembly: its children and relations written out as the exact
    reflection ``M`` of its source assembly across that principal plane of the assembly frame. The stored plan keeps
    only the declaration and its interfaces (``<key>_m``, derived like a handed part's by :func:`_derive_mirrors`).

    A source child at pose ``(R, t)`` becomes ``definition'`` at ``(M·R·M_q, M·t)`` (``det = +1``), where
    ``definition'`` is the child's geometry mirrored across its own principal plane ``q``: the child itself when it is
    its own mirror (its requirements, or a sub-assembly's derived content, and its interfaces map onto themselves);
    else an existing definition that is that mirror (a handed child's source, or an author's ``mirror_of`` of it);
    else a derived handed copy ``<key>.<q>`` named ``<name> (mirror)``: a part's requirements by
    :func:`mirror_requirements`, a sub-assembly by this derivation, recursively, with interfaces ``<key>_m``. ``q`` is
    preferably the child's plane parallel to the mirror plane, so the child keeps its rotation. Patterns stay compact
    and mirrored (:func:`_mirrored_pattern`). A relation keeps its kind and key suffix: each endpoint names the image
    of its datum (:func:`_mirrored_params`). Derived children are ``I-03.D-07`` and relations ``M-02.D-07`` (source
    key . owning assembly). Pure and deterministic; a plan without mirrored assemblies is returned unchanged.
    """
    from ..cad import assembly_model as am
    from ..cad.mirror_reqs import MIRROR_AXIS, MirrorUnsupported, mirror_interface, mirror_requirements, mirror_vector
    from ..cad.requirements import RequirementList, parse_requirements

    definitions = {d["key"]: d for d in data["definitions"]}
    modules = {d["key"]: d["mirror_of"] for d in data["definitions"] if d.get("mirror_of") and d["kind"] == "assembly"}
    if not modules:
        return data
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in data["instances"]:
        children[item["parent"]].append(item)
    parents = {item["key"]: item["parent"] for item in data["instances"]}
    owned_relations: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for relation in data.get("relations") or []:
        owners = {end[1:] if end.startswith("@") else parents.get(end) for end in (relation["a"]["instance"], relation["b"]["instance"])}
        if len(owners) == 1:  # a relation across assemblies is refused by the graph check
            owned_relations[owners.pop()].append(relation)
    interfaces = list(data.get("interfaces") or [])
    taken = {i["key"] for i in interfaces}
    derived_definitions: dict[str, dict[str, Any]] = {}
    derived_requirements: dict[str, list[dict[str, Any]]] = {}
    derived_instances: list[dict[str, Any]] = []
    derived_relations: list[dict[str, Any]] = []
    own_mirrors: dict[tuple[str, str], dict[str, str] | None] = {}

    def owned(key: str) -> list[dict[str, Any]]:
        return [i for i in interfaces if i["owner"] == key]

    def dump(requirements: Any) -> list[dict[str, Any]]:
        return RequirementList.dump_python(parse_requirements(requirements), mode="json")

    def geometry(interface: dict[str, Any]) -> tuple:
        return interface["kind"], interface.get("at"), interface.get("dir"), interface.get("points") or []

    def counterpart(interface: dict[str, Any], target: str, plane: str) -> str | None:
        """The interface of ``target`` that is ``interface`` mirrored across ``plane`` (its own key, ``_m`` name or
        ``_m`` source preferred)."""
        image = geometry(mirror_interface(interface, plane, owner=target, key=interface["key"]))
        found = [i["key"] for i in owned(target) if geometry(i) == image]
        names = {interface["key"], f"{interface['key']}_m", interface["key"].removesuffix("_m")}
        return next((key for key in found if key in names), found[0] if found else None)

    def datum_map(source: str, target: str, plane: str) -> dict[str, str] | None:
        keys = {i["key"]: counterpart(i, target, plane) for i in owned(source)}
        return None if None in keys.values() else keys  # type: ignore[return-value]

    def pose_of(instance: dict[str, Any]) -> dict[str, Any]:
        return {"translate": [0.0, 0.0, 0.0], "rotate": [0.0, 0.0, 0.0], **(instance.get("placement") or {})}

    def same_pose(a: dict[str, Any], b: dict[str, Any]) -> bool:
        turns = zip(am.rotation(*a["rotate"]), am.rotation(*b["rotate"]))
        return (all(abs(x - y) < 1e-9 for x, y in zip(a["translate"], b["translate"]))
                and all(abs(x - y) < 1e-9 for p, q in turns for x, y in zip(p, q)))

    def own_mirror(key: str, plane: str, ancestors: tuple[str, ...]) -> dict[str, str] | None:
        """The interface map when definition ``key`` is its own mirror across its local ``plane`` (canonical requirement
        JSON, or a sub-assembly's derived children, poses, patterns and relations, unchanged), else None."""
        if (key, plane) not in own_mirrors:
            own_mirrors[(key, plane)] = None  # a cyclic graph is not its own mirror (the graph check refuses it)
            own_mirrors[(key, plane)] = datum_map(key, key, plane) if own_content(key, plane, ancestors) else None
        return own_mirrors[(key, plane)]

    def own_content(key: str, plane: str, ancestors: tuple[str, ...]) -> bool:
        if definitions[key]["kind"] != "assembly":
            try:
                requirements = data["part_requirements"][key]
                return dump(mirror_requirements(requirements, plane, evidence_owner=key)) == dump(requirements)
            except (KeyError, MirrorUnsupported, ValueError):
                return False
        if definitions[key].get("mirror_of"):
            return False
        probe = module(key, plane, key, (*ancestors, key), probe=True)
        return probe is not None and probe[1] == owned_relations[key] and all(
            mirrored["definition"] == authored["definition"] and mirrored.get("pattern") == authored.get("pattern")
            and same_pose(mirrored["placement"], pose_of(authored)) for authored, mirrored in zip(children[key], probe[0]))

    def image(key: str, prefer: str, ancestors: tuple[str, ...], probe: bool) -> tuple[str, str, dict[str, str]] | None:
        """(definition, local plane q, interface key map): a definition whose geometry is ``key`` mirrored across q.
        In a probe, None instead of a new handed copy."""
        order = [prefer, *(p for p in _PLANES if p != prefer)]
        for plane in order:
            if (keys := own_mirror(key, plane, ancestors)) is not None:
                return key, plane, keys
        spec = definitions[key].get("mirror_of")
        mirrors = [(spec["definition"], spec["plane"])] if spec else []
        mirrors += sorted(((d["key"], d["mirror_of"]["plane"]) for d in data["definitions"]
                           if (d.get("mirror_of") or {}).get("definition") == key), key=lambda m: order.index(m[1]))
        for other, plane in mirrors:
            if (keys := datum_map(key, other, plane)) is not None:
                return other, plane, keys
        if probe:
            return None
        return derived(key, prefer, ancestors), prefer, {i["key"]: f"{i['key']}_m" for i in owned(key)}

    def derived(key: str, plane: str, ancestors: tuple[str, ...]) -> str:
        new = f"{key}.{plane}"
        if new in derived_definitions:
            return new
        if key in ancestors:
            _fail("design graph has a cycle or exceeds its depth bound", definition=key)
        source = definitions[key]
        derived_definitions[new] = {**{k: v for k, v in source.items() if k != "mirror_of"}, "key": new, "number": None,
                                    "name": f"{(source.get('name') or key)[:191]} (mirror)"}
        for interface in owned(key):
            name = f"{interface['key']}_m"
            if len(name) > 60 or name in taken:
                _fail("the derived mirrored interface key is too long or already used; declare that handed definition "
                      "(mirror_of) with its own interfaces", code="design_mirror_invalid", definition=new,
                      interface=interface["key"], derived_key=name)
            taken.add(name)
            interfaces.append(mirror_interface(interface, plane, owner=new, key=name))
        if source["kind"] == "assembly":
            instances, relations = module(key, plane, new, (*ancestors, key))  # type: ignore[misc]
            derived_instances.extend(instances)
            derived_relations.extend(relations)
            return new
        derived_definitions[new]["mirror_of"] = {"definition": key, "plane": plane}
        if key not in data["part_requirements"]:  # the requirement coverage check refuses the source
            return new
        try:
            derived_requirements[new] = dump(mirror_requirements(data["part_requirements"][key], plane, evidence_owner=new))
        except MirrorUnsupported as exc:
            _fail(f"this requirement cannot be mirrored exactly: {exc.reason}", code="design_mirror_unsupported",
                  definition=new, source=key, requirement=exc.requirement, kind=exc.kind)
        return new

    def endpoint(end: dict[str, Any], ends: dict[str, tuple]) -> tuple[dict[str, Any], int, str] | None:
        """The reflected endpoint, its direction sign and datum kind; None when its image is no datum of the copy."""
        instance, local, keys, source = ends[end["instance"]]
        datum = end.get("datum") or "origin"
        if datum in _FRAME_AXIS:
            kind = "frame" if datum == "origin" else "axis" if len(datum) == 1 else "plane"
            return {**end, "instance": instance}, -1 if MIRROR_AXIS[local] == _FRAME_AXIS[datum] else 1, kind
        named = {i["key"]: i["kind"] for i in owned(source)}
        if not datum.startswith("if.") or datum[3:] not in named:  # the graph and static checks judge the source
            return ({**end, "instance": instance}, 1, "point") if datum.startswith("if.") else None
        return ({**end, "instance": instance, "datum": f"if.{keys[datum[3:]]}"}, 1, named[datum[3:]]) if keys.get(datum[3:]) else None

    def module(source: str, plane: str, owner: str, ancestors: tuple[str, ...],
               probe: bool = False) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
        """(instances, relations) of ``source`` reflected across its ``plane`` as the content of ``owner``. A probe
        keeps the source keys and gives None where a child needs a new handed copy or a datum has no image."""
        mirror = _reflection(plane)
        named = (lambda key: key) if probe else (lambda key: f"{key}.{owner}")
        ends: dict[str, tuple] = {f"@{source}": (f"@{owner}", plane, {i["key"]: counterpart(i, owner, plane)
                                                                       for i in owned(source)}, source)}
        instances = []
        for child in children[source]:
            pose = pose_of(child)
            turn = am.rotation(*pose["rotate"])
            row = [abs(v) for v in turn[MIRROR_AXIS[plane]][:3]]  # the mirror normal in the child frame
            found = image(child["definition"], _PLANES[row.index(max(row))] if max(row) > 1 - 1e-9 else plane,
                          ancestors, probe)
            if found is None:
                return None
            definition, local, keys = found
            turned = am.compose(mirror, am.compose(turn, _reflection(local)))
            kept = all(abs(turned[i][j] - turn[i][j]) < 1e-12 for i in range(3) for j in range(3))
            placed = {**child, "key": named(child["key"]), "parent": owner, "definition": definition,
                      "placement": {"translate": mirror_vector(pose["translate"], plane),
                                    "rotate": list(pose["rotate"]) if kept else _clean(am.rotation_angles(turned))}}
            if child.get("pattern"):
                placed["pattern"] = _mirrored_pattern(child["pattern"], plane)
            instances.append(placed)
            ends[child["key"]] = (placed["key"], local, keys, child["definition"])
        relations = []
        for relation in owned_relations[source]:
            mapped = [endpoint(relation[side], ends) for side in "ab"]
            if None in mapped:
                if probe:
                    return None
                side = "ab"[mapped.index(None)]
                _fail(f"relation {relation['key']} of the mirrored assembly {source} names {relation[side]['datum']} on "
                      f"{relation[side]['instance']}, whose mirror image is no interface of its mirrored counterpart; let "
                      "that counterpart derive its interfaces (<key>_m) or declare the mirrored interface",
                      code="design_mirror_invalid", relation=relation["key"], owner=owner)
            (a, sa, ka), (b, sb, kb) = mapped  # type: ignore[misc]
            relations.append({**relation, "key": named(relation["key"]), "a": a, "b": b,
                              "params": _mirrored_params(relation["kind"], relation.get("params") or {}, [sa, sb], [ka, kb])})
        return instances, relations

    for key, spec in modules.items():
        _mirror_source(definitions, key, spec, data["part_requirements"])
        if children[key]:
            _fail("a mirrored assembly's children are derived from its source; remove its instances",
                  code="design_mirror_invalid", definition=key, instances=[i["key"] for i in children[key]][:8])
        instances, relations = module(spec["definition"], spec["plane"], key, (spec["definition"],))  # type: ignore[misc]
        derived_instances.extend(instances)
        derived_relations.extend(relations)
    return {**data, "definitions": [*({k: v for k, v in d.items() if k != "mirror_of"} if d["key"] in modules else d
                                      for d in data["definitions"]), *derived_definitions.values()],
            "instances": [*data["instances"], *derived_instances],
            "relations": [*(data.get("relations") or []), *derived_relations], "interfaces": interfaces,
            "part_requirements": {**data["part_requirements"], **derived_requirements}}


def expand_patterns(data: dict[str, Any]) -> dict[str, Any]:
    """The occurrence view of a canonical plan: every ``mirror_of`` assembly written out (:func:`_mirror_modules`), then
    every instance ``pattern`` written out as its copies and their relations.

    Copy k (1 ≤ k < count) of seed ``I-03`` is instance ``I-03.k`` (named ``<name> <k+1>``): the seed's definition,
    parent and facts at the pattern's k-th pose. A seed relation (other than ``pattern_match``) whose other end names a
    ``pattern`` interface ``if.<key>`` binds the seed to ``if.<key>.axis[0]`` and copy k, as relation ``M-xx.k``, to
    ``if.<key>.axis[k]``; the interface has exactly one axis per copy. Every other seed relation is the seed's own.
    Pure and deterministic; a plan without mirrored assemblies and patterns is returned unchanged, so a view expands to
    itself. The stored plan keeps only seeds, patterns and mirror declarations.
    """
    data = _mirror_modules(data)
    patterns = {item["key"]: item["pattern"] for item in data.get("instances") or [] if item.get("pattern")}
    if not patterns:
        return data
    copies: dict[str, list[str]] = {}
    instances: list[dict[str, Any]] = []
    for item in data["instances"]:
        seed = {k: v for k, v in item.items() if k != "pattern"}
        instances.append(seed)
        if item["key"] in patterns:
            poses = _copy_poses(seed.get("placement") or {}, patterns[item["key"]])
            copies[seed["key"]] = [f"{seed['key']}.{k}" for k in range(1, len(poses) + 1)]
            name = seed.get("name") or ""
            instances += [{**seed, "key": key, "name": f"{name[:193]} <{k + 1}>" if name else "", "placement": pose}
                          for k, (key, pose) in enumerate(zip(copies[seed["key"]], poses), 1)]
    if len(instances) > MAX_OCCURRENCES:
        _fail(f"expanded design exceeds {MAX_OCCURRENCES} occurrences", instances=len(instances))
    definition_of = {item["key"]: item["definition"] for item in data["instances"]}
    axes = {(f["owner"], f["key"]): len(f.get("points") or []) for f in data.get("interfaces") or [] if f.get("kind") == "pattern"}
    authored = {relation["key"] for relation in data.get("relations") or []}
    relations: list[dict[str, Any]] = []
    for relation in data.get("relations") or []:
        bound = []
        for side, other in (("a", "b"), ("b", "a")):
            end, datum = relation[other], str(relation[other].get("datum") or "")
            owner = end["instance"][1:] if end["instance"].startswith("@") else definition_of.get(end["instance"])
            if (relation["kind"] != "pattern_match" and relation[side]["instance"] in copies and datum.startswith("if.")
                    and (owner, datum[3:]) in axes):
                bound.append((side, other, (owner, datum[3:])))
        if not bound:
            relations.append(relation)
            continue
        if len(bound) > 1:
            _fail(f"relation {relation['key']} joins two pattern seeds through each other's pattern interfaces; relate "
                  "each pattern to a pattern interface of an unpatterned instance", code="design_pattern_invalid",
                  relation=relation["key"])
        side, other, (owner, key) = bound[0]
        seed = relation[side]["instance"]
        count = len(copies[seed]) + 1
        if axes[(owner, key)] != count:
            _fail(f"relation {relation['key']} binds the {count} occurrences of pattern {seed} to pattern interface {key} "
                  f"with {axes[(owner, key)]} axes; occurrence k (the seed is 0) takes axis k, so give the interface "
                  "exactly one point per occurrence",
                  code="design_pattern_invalid", relation=relation["key"], instance=seed, count=count, interface=key,
                  axes=axes[(owner, key)])
        for k, instance in enumerate([seed, *copies[seed]]):
            name = relation["key"] if k == 0 else f"{relation['key']}.{k}"
            if k and name in authored:
                _fail("a pattern copy's relation key is already used", code="design_pattern_invalid", relation=name)
            relations.append({**relation, "key": name, side: {**relation[side], "instance": instance},
                              other: {**relation[other], "datum": f"if.{key}.axis[{k}]"}})
    if len(relations) > MAX_RELATIONS:
        _fail(f"expanded design exceeds {MAX_RELATIONS} relations", code="design_pattern_invalid", relations=len(relations))
    return {**data, "instances": instances, "relations": relations}


def validate_plan_content(content: DesignPlanContent | dict[str, Any], source_snapshot: dict[str, Any]) -> DesignPlanContent:
    """Validate a complete static design graph and its exact per-part geometric contract.

    Pure: server-derived values (bindings, mirrored parts) must already be in the plan; they are
    checked, never recomputed into it.
    """
    from .design_geometry import validate_design_geometry
    from .design_params import check_bindings
    from .design_static import validate_static_plan
    from .design_validation import DesignProblems

    plan, data, quantities = _checked_plan(content)
    check_bindings(data)
    derived = _derive_mirrors(data)
    for key in sorted({*data["part_requirements"], *derived["part_requirements"]}):
        if derived["part_requirements"].get(key) != data["part_requirements"].get(key):
            _fail("a mirrored definition's requirements differ from its mirrored source; normalize the plan again",
                  code="design_mirror_mismatch", definition=key)
    if derived["interfaces"] != data["interfaces"]:
        _fail("mirrored interfaces differ from their source interfaces; normalize the plan again",
              code="design_mirror_mismatch", interfaces=sorted({i["key"] for i in derived["interfaces"]}
                                                               ^ {i["key"] for i in data["interfaces"]}))
    problems = DesignProblems()
    _validate_connections(data, report=problems.report)
    problems.check(lambda: _validate_constraints(data, source_snapshot, quantities, report=problems.report))
    validate_design_geometry(plan, report=problems.add)
    problems.check(lambda: validate_static_plan(data))
    problems.refuse()
    return plan


def normalize_plan_content(content: DesignPlanContent | dict[str, Any]) -> DesignPlanContent | dict[str, Any]:
    """Write the server-derived values of a newly authored plan: bindings, then mirrored parts.

    Idempotent: a normalized plan normalizes to itself. Content that does not parse is returned unchanged so that
    :func:`validate_plan_content` reports its schema problems.
    """
    from .design_params import apply_bindings

    raw = content.model_dump(mode="json") if isinstance(content, DesignPlanContent) else content
    try:
        data = DesignPlanContent.model_validate(raw).model_dump(mode="json")
    except (ValidationError, TypeError, ValueError):
        return content
    return _derive_mirrors(apply_bindings(data))


def prepare_plan_content(content: DesignPlanContent | dict[str, Any], source_snapshot: dict[str, Any]) -> DesignPlanContent:
    """The one authoring pipeline for a new design version: normalize, validate the graph, build each part, then run
    the assembly interference rule on the planned poses.

    Execution re-validates stored versions with :func:`validate_plan_content` only; the geometric preflight belongs
    to authoring, where its problems can still be repaired by the author.
    """
    from .design_geometry import preflight_geometry

    plan = validate_plan_content(normalize_plan_content(content), source_snapshot)
    preflight_geometry(plan)
    return plan


def has_design(version: EngineeringSpecVersion) -> bool:
    return bool((version.content or {}).get("design") or (version.planning or {}).get("design_ref")
                or any(s.get("kind") == "design_plan" for s in version.sources or []))


def _authority_row(db: Session, version_id: uuid.UUID) -> AiDesignPlanVersion | WorkflowDesignPlanVersion | None:
    """Only the actual database table identifies authority; client JSON never chooses its resolver."""
    assistant = db.get(AiDesignPlanVersion, version_id)
    workflow = db.get(WorkflowDesignPlanVersion, version_id)
    if assistant is not None and workflow is not None:
        raise AppError(409, "design_scope_mismatch", "the design reference has ambiguous persisted authority")
    return assistant if assistant is not None else workflow


def _resolved(db: Session, user: User, ref: Any, *, project_id: uuid.UUID, tool_kind: str,
              node_run_id: uuid.UUID | None = None) -> ResolvedDesignPlan:
    from ..ai.design_contracts import DesignRef
    from . import design_plans

    try:
        reference = ref if isinstance(ref, DesignRef) else DesignRef.model_validate(ref)
    except (ValidationError, TypeError, ValueError) as exc:
        raise AppError(409, "design_reference_invalid", "the stored design reference is invalid") from exc
    row = _authority_row(db, reference.version_id)
    if row is None or row.project_id != project_id or row.user_id != user.id:
        raise AppError(404, "design_plan_not_found", "design plan not found")
    if isinstance(row, WorkflowDesignPlanVersion):
        from . import workflow_design

        resolved = workflow_design.resolve_authorized_design(db, user, reference, project_id=project_id,
            node_run_id=node_run_id, tool_kind=tool_kind)
    else:
        resolved = design_plans.resolve_authorized_design(db, user, reference, conversation_id=row.conversation_id,
            root_operation_id=row.root_operation_id, tool_kind=tool_kind)
    validate_plan_content(resolved.content, resolved.source_snapshot)
    return resolved


def _compiled_content(resolved: ResolvedDesignPlan) -> dict[str, Any]:
    plan = expand_patterns(resolved.content.model_dump(mode="json"))  # every mirrored module and pattern copy
    existing: dict[str, Any] = {}
    for definition in plan["definitions"]:  # a mirrored part is an ordinary definition with its derived requirements
        definition.pop("mirror_of", None)
        for key in APPEARANCE_FIELDS:  # appearance is no spec field: build reuse and the spec check never see it
            definition.pop(key, None)
        if source := definition.pop("source", None):  # IS-R06: read by assemblies.existing_source
            existing[definition["key"]] = source["existing"]
    # overlaps (RD-A02) only when declared: the spec structure and the delivery interference check read them
    fields = ("summary", "root", "definitions", "instances", "relations", "facts", "interfaces", "deliverables", "overlaps")
    content = SpecReply.model_validate({k: plan[k] for k in fields if k in plan}).model_dump(mode="json")
    ref = resolved.ref.model_dump(mode="json")
    # These are planned values. No fake sent chunks, source quotes, human answers or Turbo confirmations.
    for fact in content["facts"]:
        fact.update(status="derived", evidence=[], origin="ai_design", design_ref=ref,
                    derivation="Compiled from the authorized AI design plan")
    for interface in content["interfaces"]:
        interface.update(status="derived", sources=[], how="Compiled from the authorized AI design plan", origin="ai_design")
    content["design"] = {"origin": "ai_design", "ref": ref, "source_sha256": resolved.source_sha256,
        "compiler": COMPILER_VERSION, "required_relations": plan["relations"],
        "locked_placements": plan["locked_placements"], "static_poses": True,
        "requirements_sha256": {key: requirements_sha256(reqs) for key, reqs in plan["part_requirements"].items()},
        **({"existing": existing} if existing else {})}
    return content


def compile_design_spec(db: Session, access: ProjectAccess, resolved: ResolvedDesignPlan, *, policy: str,
                        frozen_planning: dict[str, Any] | None = None,
                        node_run_id: uuid.UUID | None = None) -> tuple[EngineeringSpec, EngineeringSpecVersion]:
    """Idempotently compile one exact authorized plan/policy; never run prose extraction."""
    from . import design_plans, engineering_spec, spec_identity
    from .audit import audit

    access.require("design")
    policy = pol.parse_policy(policy)
    live = _resolved(db, access.user, resolved.ref, project_id=access.project.id, tool_kind="spec_extract", node_run_id=node_run_id)
    if (live.authorization.get("kind") == "workflow_design_request"
            and live.authorization.get("execution_policy") != policy):
        raise AppError(409, "design_scope_mismatch", "the compiler must preserve the design workflow's frozen policy")
    if (design_plans.digest(live.content.model_dump(mode="json")) != design_plans.digest(resolved.content.model_dump(mode="json"))
            or live.source_sha256 != resolved.source_sha256 or live.source_snapshot != resolved.source_snapshot
            or live.authorization != resolved.authorization):
        raise AppError(409, "design_hash_mismatch", "the supplied design carrier differs from the authorized version")
    key = f"design-spec:{live.ref.version_id}:{policy}"
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
    prior = db.scalar(select(EngineeringSpecVersion).where(EngineeringSpecVersion.project_id == access.project.id,
        EngineeringSpecVersion.execution_policy == policy,
        EngineeringSpecVersion.planning["design_ref"]["version_id"].astext == str(live.ref.version_id)))
    if prior is not None:
        resolve_spec_design(db, access.user, prior, tool_kind="spec_extract", node_run_id=node_run_id)
        return db.get(EngineeringSpec, prior.spec_id), prior
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"engineering_spec.number:{access.project.id}"})
    number = (db.scalar(select(func.max(EngineeringSpec.number)).where(EngineeringSpec.project_id == access.project.id)) or 0) + 1
    spec = EngineeringSpec(project_id=access.project.id, number=number, title=live.content.title, created_by=access.user.id)
    db.add(spec)
    db.flush()
    row = _authority_row(db, live.ref.version_id)
    planning = {**(frozen_planning or {}), "compiler": COMPILER_VERSION, "design_ref": live.ref.model_dump(mode="json"),
                "source_sha256": live.source_sha256, "ai_call_ids": [], "chunks_total": 0, "chunks_sent": 0}
    if isinstance(row, WorkflowDesignPlanVersion):
        planning["ai_call_ids"] = list(row.provenance.get("call_ids") or [])
    sources = [{"id": "DESIGN", "kind": "design_plan", "label": live.content.title, "sha256": live.ref.sha256,
                "design_ref": live.ref.model_dump(mode="json"), "origin": "ai_design", "read_status": "compiled"}]
    version = engineering_spec._new_version(db, spec, origin="rule", policy=policy, created_by=access.user.id,
                                            sources=sources, frozen_planning=planning)
    version.content = spec_identity.freeze(_compiled_content(live), version=version, reason="authorized_design")
    version.status, version.finished_at = "ready", datetime.now(UTC)
    version.simulated = bool((row.provenance or {}).get("simulated"))
    version.validation = {"compiler": COMPILER_VERSION, "problems": [], "design_ref": planning["design_ref"]}
    version.checks = [{"check": "spec.clarification_gate", **pol.run_check("spec.clarification_gate", policy,
        lambda: {"status": "passed", "questions": 0, "origin": "ai_design"})}]
    audit(db, action="engineering_spec.design_compile", subject_type="engineering_spec", subject_id=spec.id,
        user_id=access.user.id, project_id=access.project.id,
        data={"version_id": str(version.id), "design_ref": planning["design_ref"], "execution_policy": policy})
    db.flush()
    return spec, version


def resolve_spec_design(db: Session, user: User, version: EngineeringSpecVersion, *, tool_kind: str = "modeling",
                        node_run_id: uuid.UUID | None = None) -> ResolvedDesignPlan | None:
    """A persisted spec JSON cannot grant itself design authority or alter the compiled graph."""
    from .design_plans import digest

    if not has_design(version):
        return None
    live = _resolved(db, user, (version.planning or {}).get("design_ref"), project_id=version.project_id,
                     tool_kind=tool_kind, node_run_id=node_run_id)
    expected = _compiled_content(live)
    actual = {k: v for k, v in (version.content or {}).items() if k not in {"identity", "baseline", "target_history"}}
    if (digest(actual) != digest(expected) or version.planning.get("compiler") != COMPILER_VERSION
            or version.planning.get("source_sha256") != live.source_sha256
            or live.authorization.get("kind") == "workflow_design_request"
            and version.execution_policy != live.authorization.get("execution_policy")):
        raise AppError(409, "design_spec_mismatch", "the compiled design specification no longer matches its exact plan")
    return live


def design_part_contract(content: dict[str, Any], key: str) -> str:
    """Digest of everything a built part of design definition ``key`` rests on, read from its compiled specification
    ``content``: the requirements digest, the interfaces it owns (assembly mates take their datums from them) and every
    definition field the new part takes (number, name, kind, material, procurement, representation, size, template,
    notes) except its key and fact ids. The plan version, poses and counts are assembly data, so an unchanged definition
    of a revised design keeps its digest. Equal digests are build reuse and the assembly design contract check."""
    from .design_plans import digest

    definition = next(d for d in content["definitions"] if d["key"] == key)
    return digest({"requirements_sha256": content["design"]["requirements_sha256"].get(key),
                   "definition": {k: v for k, v in definition.items() if k not in ("key", "fact_ids")},
                   "interfaces": [i for i in content.get("interfaces") or [] if i.get("owner") == key]})


def definition_contexts(db: Session, user: User, version: EngineeringSpecVersion, *,
                        node_run_id: uuid.UUID | None = None) -> dict[str, DesignDefinitionContext]:
    return contexts_of(version, resolve_spec_design(db, user, version, node_run_id=node_run_id))


def contexts_of(version: EngineeringSpecVersion, live: ResolvedDesignPlan | None) -> dict[str, DesignDefinitionContext]:
    """Each definition's design inputs from the version's design as :func:`resolve_spec_design` returned it."""
    if live is None:
        return {}
    view = expand_patterns(live.content.model_dump(mode="json"))  # with the handed copies of mirrored modules
    return {key: DesignDefinitionContext(plan_ref=live.ref.model_dump(mode="json"), spec_version_id=str(version.id),
        definition_key=key, requirements=tuple(reqs),
        interfaces=tuple(i for i in view["interfaces"] if i["owner"] == key),
        contract=design_part_contract(version.content, key))
        for key, reqs in view["part_requirements"].items()}
