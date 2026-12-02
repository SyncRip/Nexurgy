"""Turn one proven reflected source mapping into a right-handed modeling frame.

Only an explicitly owned plain-text mapping and an ordered local-axis declaration
can prove a reflection. Anything else stays an ordinary missing rotation. This is
not a general frame interpreter.
"""

from __future__ import annotations

import ast
import math
import re
import unicodedata
from fractions import Fraction
from typing import Any


def _normal(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("−", "-")


def _plain_line(text: str, start: int, end: int) -> bool:
    """A whole source sentence at a line start, outside quoted JSON and fenced examples."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    if text[line_start:line_start + 1].isspace():
        return False  # indented code / structured-data scalars are not plain source statements
    if text[line_start:start].strip() or "\n" in text[start:end]:
        return False
    if any(c in text[line_start:line_end] for c in '{}"“”`'):
        return False
    tail = text[end:line_end].lstrip()
    if tail and tail[0] not in ".。":
        return False  # a truncated quote can omit a qualifier of the same statement
    fence: str | None = None
    for line in text[:line_start].splitlines():
        marker = line.strip()[:3]
        if marker in ("```", "~~~"):
            fence = None if marker == fence else marker if fence is None else fence
    return fence is None


def _owner(prefix: str, definitions: list[dict[str, Any]]) -> str | None:
    """Require a complete canonical name/alias with only explicit grammatical wrappers."""
    value = _normal(prefix).strip().casefold()
    owners: set[str] = set()
    for definition in definitions:
        for raw in (definition.get("name"), definition.get("number"), *(definition.get("aliases") or [])):
            name = _normal(str(raw or "")).strip().casefold()
            if not name:
                continue
            pattern = (r"(?:建立\s*|(?:define|establish)\s+)?"
                       r"(?:(?:[一二三四五六七八九十百]+|[0-9]+)\s*[根件个条]\s*)?"
                       + re.escape(name) + r"\s*(?:的)?")
            if re.fullmatch(pattern, value):
                owners.add(str(definition["key"]))
    return next(iter(owners)) if len(owners) == 1 else None


_DECLARATION = re.compile(
    r"(?P<owner>.+?)(?:局部(?:参数)?坐标(?:系)?|local (?:parameter )?coordinates?)\s*(?:为|are|is)?\s*"
    r"\(?([a-z])\s*[,、]\s*([a-z])\s*[,、]\s*([a-z])\)?(?=[:.。\s]|$)", re.I)
_MAPPING = re.compile(
    r"(?P<owner>.+?)(?:全局(?:放置|坐标)(?:关系|映射)|global (?:placement|coordinate) (?:mapping|relation))"
    r"\s*(?:为|is)?\s*:\s*X\s*=\s*(?P<x>[^,;]+)[,;]\s*Y\s*=\s*(?P<y>[^,;]+)[,;]\s*Z\s*=\s*(?P<z>[^,;。]+?)"
    r"(?:[,;](?:其中|where)\s*(?P<parameters>[^。]+?))?[。.]?$")
_STRUCTURED = re.compile(r"(?m)^\s*(?:[\{\[]|<[!?/A-Za-z]|[A-Za-z_][\w.-]*\s*:\s*[|>][-+]?\d?\s*$)")
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"


def _independent_parameters(names: set[str], declaration: str | None) -> bool:
    """Only an explicit finite literal list proves an extra symbol independent of local axes."""
    if declaration is not None and len(declaration) > 120:
        return False
    if not names:
        return declaration is None
    if len(names) != 1 or declaration is None:
        return False
    name = next(iter(names))
    found = re.fullmatch(re.escape(name) + rf"\s*=\s*({_NUMBER}(?:\s*[,、]\s*{_NUMBER})*)", declaration.strip())
    return found is not None and all(abs(Fraction(value.strip())) <= 1_000_000_000
                                     for value in re.split("[,、]", found[1]))


def _linear(expression: str) -> dict[str, Fraction]:
    """Bounded exact affine arithmetic; callers must establish every symbol's meaning."""
    expression = expression.strip()
    if len(expression) > 120:
        raise ValueError("expression too long")
    expression = re.sub(r"(?<=[0-9])\s*(?=[a-z])", "*", expression)
    tree = ast.parse(expression, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 60:
        raise ValueError("expression too complex")

    def scale(value: dict[str, Fraction], factor: Fraction) -> dict[str, Fraction]:
        return {key: number * factor for key, number in value.items() if number * factor}

    def read(node: ast.AST) -> dict[str, Fraction]:
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            literal = ast.get_source_segment(expression, node)
            if literal is None or re.fullmatch(_NUMBER, literal) is None:
                raise ValueError("number is not a bounded plain decimal literal")
            value = Fraction(literal)
            if abs(value) > 1_000_000_000:
                raise ValueError("constant out of range")
            return {"": value} if value else {}
        if isinstance(node, ast.Name) and re.fullmatch("[a-z]", node.id):
            return {node.id: Fraction(1)}
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return scale(read(node.operand), Fraction(-1 if isinstance(node.op, ast.USub) else 1))
        if isinstance(node, ast.BinOp):
            left, right = read(node.left), read(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                factor = -1 if isinstance(node.op, ast.Sub) else 1
                result = {key: left.get(key, 0) + factor * right.get(key, 0) for key in left.keys() | right.keys()}
                return {key: value for key, value in result.items() if value}
            if isinstance(node.op, ast.Mult):
                if not (left.keys() - {""}):
                    return scale(right, left.get("", Fraction(0)))
                if not (right.keys() - {""}):
                    return scale(left, right.get("", Fraction(0)))
            if isinstance(node.op, ast.Div) and not (right.keys() - {""}) and right.get(""):
                return scale(left, 1 / right[""])
        raise ValueError("not bounded affine arithmetic")

    return read(tree.body)


_CAD_AXES = ("x", "y", "z")


def _json_number(value: Fraction) -> int | float:
    return int(value) if value.denominator == 1 else float(value)


def _parameter_list(name: str | None, declaration: str | None) -> list[Fraction]:
    if not name or declaration is None:
        return []
    found = re.fullmatch(re.escape(name) + rf"\s*=\s*({_NUMBER}(?:\s*[,、]\s*{_NUMBER})*)", declaration.strip())
    if found is None:
        return []
    return [Fraction(value.strip()) for value in re.split("[,、]", found[1])]


def _euler(matrix: list[list[Fraction]]) -> list[float]:
    """Degrees of ``R = Rz·Ry·Rx``, the same order as ``assembly_model.rotation``."""
    raw = [[float(value) for value in row] for row in matrix]
    sine = max(-1.0, min(1.0, raw[2][0]))
    ry = math.asin(-sine)
    if abs(sine) < 1 - 1e-9:
        rx, rz = math.atan2(raw[2][1], raw[2][2]), math.atan2(raw[1][0], raw[0][0])
    else:
        rx, rz = 0.0, math.atan2(-raw[0][1], raw[1][1])
    return [round(math.degrees(angle), 6) + 0.0 for angle in (rx, ry, rz)]


def _right_handed_correction(axes: list[str], rows: list[dict[str, Fraction]], matrix: list[list[Fraction]],
                             parameters: str | None) -> dict[str, Any]:
    """Flip the first local axis so the remaining map is a rigid rotation.

    Geometry is built in CAD x, y, z. ``source_from_cad`` sends those axes back to the
    source parameters (local = S · cad). Assembly placement then applies ``R = M · S``.
    """
    source_from_cad = [[-1 if row == col == 0 else int(row == col) for col in range(3)] for row in range(3)]
    rotated = [[sum(matrix[row][k] * source_from_cad[k][col] for k in range(3)) for col in range(3)] for row in range(3)]
    extra = set().union(*(row.keys() for row in rows)) - {"", *axes}
    name = next(iter(extra)) if len(extra) == 1 else None
    values = _parameter_list(name, parameters)
    poses = [{name: value} for value in values] if name and values else [{}]
    translations: list[list[int | float]] = []
    for pose in poses:
        point: list[int | float] = []
        for row in rows:
            total = row.get("", Fraction(0))
            for symbol, coef in row.items():
                if symbol in ("", *axes):
                    continue
                total += coef * pose[symbol]
            point.append(_json_number(total))
        translations.append(point)
    relations = [f"{axis}={cad}" if sign == 1 else f"{axis}=-{cad}"
                 for axis, sign, cad in zip(axes, (-1, 1, 1), _CAD_AXES)]
    return {"source_from_cad": source_from_cad, "rotate": _euler(rotated), "parameter": name if values else None,
            "parameter_values": [_json_number(value) for value in values], "translations": translations,
            "cad_relations": relations}


def _next_id(rows: list[dict[str, Any]], field: str, prefix: str) -> str:
    n = 0
    for row in rows:
        found = re.fullmatch(rf"{prefix}-(\d+)", str(row.get(field) or ""))
        if found:
            n = max(n, int(found.group(1)))
    width = 3 if prefix == "F" else 2
    return f"{prefix}-{n + 1:0{width}d}"


def apply_reflected_frames(content: dict[str, Any], corrections: list[dict[str, Any]]) -> dict[str, Any]:
    """Replace an open rotation with the verified rigid pose and the modeling-frame contract.

    Instance poses are written only when their count matches the source parameter list.
    A second, different proof for the same definition is left unresolved.
    """
    if not corrections:
        return content
    by_definition: dict[str, dict[str, Any]] = {}
    conflicted: set[str] = set()
    for item in corrections:
        key = str(item.get("definition") or "")
        if not key or "rotate" not in item or "translations" not in item:
            continue
        previous = by_definition.get(key)
        if key in conflicted or (previous is not None and previous.get("matrix") != item.get("matrix")):
            by_definition.pop(key, None)
            conflicted.add(key)
            continue
        by_definition[key] = item
    definitions = {d.get("key"): d for d in content.get("definitions") or [] if isinstance(d, dict)}
    facts = [f for f in content.get("facts") or [] if isinstance(f, dict)]
    subjects = {str(item["subject"]) for item in by_definition.values() if item.get("subject")}
    content["questions"] = [q for q in content.get("questions") or [] if str((q or {}).get("subject") or "") not in subjects]
    content["assumptions"] = [a for a in content.get("assumptions") or [] if str((a or {}).get("subject") or "") not in subjects]
    for key, item in by_definition.items():
        definition = definitions.get(key)
        if definition is None:
            continue
        subject = str(item["subject"])
        fact = next((row for row in facts if row.get("subject") == subject), None)
        if fact is None:
            fact = {"id": _next_id(facts, "id", "F"), "subject": subject, "kind": "dimension"}
            facts.append(fact)
        fact.update(value=list(item["rotate"]), unit="deg", status="derived",
                    evidence=[{"source": item.get("source"), "chunk": item.get("chunk"),
                               "quote": str(item.get("quote") or "")[:400], "entity": None, "region": None,
                               "detail": "reflected source mapping"}],
                    derivation="right-handed frame of a verified reflected source mapping")
        definition.setdefault("fact_ids", [])
        if fact["id"] not in definition["fact_ids"]:
            definition["fact_ids"].append(fact["id"])
        definition["model_frame"] = {"kind": "reflected_source", "local_axes": list(item.get("local_axes") or []),
                                     "source_from_cad": item.get("source_from_cad"), "rotate": list(item["rotate"]),
                                     "cad_relations": list(item.get("cad_relations") or [])}
        instances = [row for row in content.get("instances") or [] if isinstance(row, dict) and row.get("definition") == key]
        translations = item["translations"]
        if len(instances) == len(translations):
            for inst, translate in zip(instances, translations):
                inst["placement"] = {"translate": list(translate), "rotate": list(item["rotate"])}
    content["facts"] = facts
    return content


def reflected_source_mapping(text: str, span: tuple[int, int], definition: str,
                             definitions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A proof of an explicitly owned signed-axis reflection, or no conclusion.

    Call only after verifying the original source/chunk/quote. Names alone do not
    select a source. Unrecognized syntax is not treated as an invalid transform.
    """
    start, end = span
    if _STRUCTURED.search(_normal(text)) or not _plain_line(text, start, end):
        return None
    match = _MAPPING.fullmatch(_normal(text[start:end]))
    if match is None or _owner(match["owner"], definitions) != definition:
        return None
    declarations: list[tuple[tuple[str, ...], int, int]] = []
    offset = 0
    for line in text[:start].splitlines(keepends=True):
        body = line.rstrip("\r\n")
        found = _DECLARATION.match(_normal(body))
        if found is not None and _plain_line(text, offset, offset + len(body)) and _owner(found["owner"], definitions) == definition:
            axes = found.group(2, 3, 4)
            if len(set(axes)) == 3 and all(re.fullmatch("[a-z]", axis) for axis in axes):
                declarations.append((axes, offset, offset + len(body)))
        offset += len(line)
    if len(declarations) != 1:
        return None
    axes, decl_start, decl_end = declarations[0]
    try:
        rows = [_linear(expression) for expression in match.group("x", "y", "z")]
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError):
        return None
    extra_symbols = set().union(*(row.keys() for row in rows)) - {"", *axes}
    if not _independent_parameters(extra_symbols, match["parameters"]):
        return None
    matrix = [[row.get(axis, Fraction(0)) for axis in axes] for row in rows]
    # This first guard proves signed permutations only, not arbitrary affine or
    # nonlinear maps, frame chains, mirror geometry or any usable Euler rotation.
    if any(sum(abs(value) for value in row) != 1 or any(value not in (-1, 0, 1) for value in row) for row in matrix):
        return None
    if any(sum(abs(matrix[row][col]) for row in range(3)) != 1 for col in range(3)):
        return None
    a, b, c = matrix
    determinant = a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0])
    if determinant != -1:
        return None
    correction = _right_handed_correction(list(axes), rows, matrix, match["parameters"])
    return {"local_axes": list(axes), "target_axes": ["X", "Y", "Z"], "matrix": [[int(v) for v in row] for row in matrix],
            "determinant": -1, "declaration": text[decl_start:decl_end], "declaration_start": decl_start,
            "declaration_end": decl_end, "start": start, "end": end, **correction}
