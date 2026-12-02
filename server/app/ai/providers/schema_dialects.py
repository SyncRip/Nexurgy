"""Convert Pydantic-generated JSON Schemas into what each provider accepts.

One source of truth (``ModelSpec`` / agent reply models) produces a Pydantic
JSON Schema. Providers accept different subsets, so we send a simplified,
provider-compatible schema and ALWAYS validate the reply with Pydantic on the
server. Dialects:

``gemini``
    The ``response_json_schema`` subset documented on
    ``GenerateContentConfig`` in google-genai 2.28 ($defs, $ref, type, format,
    description, enum, items, prefixItems, minItems, maxItems, minimum,
    maximum, anyOf, properties, additionalProperties, required). ``oneOf`` is
    rewritten to ``anyOf``; ``const`` to a one-value ``enum``; ``$ref`` keeps
    no siblings; defaults move into descriptions. Variable-length array upper
    bounds move into descriptions to avoid native schema compiler complexity;
    fixed-length arrays keep both bounds. Source models still enforce every bound.
``portable``
    The documented JSON Schema subset above, retaining variable-array upper
    bounds; used for OpenAI-compatible servers in non-strict ``json_schema`` mode.
``openai_strict``
    OpenAI Structured Outputs strict mode: every object lists all properties
    in ``required`` and sets ``additionalProperties: false``; optional fields
    become nullable (``null`` = "use the default"); numeric/array bounds and
    tuple ``prefixItems`` are dropped and restated in descriptions. A node with
    none of type / $ref / anyOf / enum (an ``Any`` field) is refused with
    :class:`SchemaDialectError` naming its path (AC37): the provider falls back
    for that schema locally instead of sending a request the server rejects.

OpenAI-compatible Chat Completions additionally run :func:`inline_schema_refs` on
the converted schema (see :func:`wire_schema_for_compatible`) so gateways that
collapse ``$ref`` nodes to ``{}`` still receive nested object shapes.

Because optional fields may come back as ``null``, consumers call
:func:`drop_nulls` before validation. That is lossless only if every nullable
field in the source model is optional with default ``None`` — checked by
:func:`nullable_required_violations` in the tests.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Literal

Dialect = Literal["gemini", "portable", "openai_strict"]

_GEMINI_KEYS = {
    "$defs", "$ref", "type", "format", "description", "enum", "items", "prefixItems",
    "minItems", "maxItems", "minimum", "maximum", "anyOf", "properties",
    "additionalProperties", "required",
}
_OPENAI_STRICT_KEYS = {
    "$defs", "$ref", "type", "description", "enum", "items", "anyOf", "properties",
    "additionalProperties", "required",
}
_BOUND_WORDS = {
    "minimum": ">=", "maximum": "<=", "exclusiveMinimum": ">", "exclusiveMaximum": "<",
}


class SchemaDialectError(ValueError):
    """The schema cannot be expressed in the requested dialect."""


def to_dialect(schema: dict[str, Any], dialect: Dialect) -> dict[str, Any]:
    """Return a converted deep copy of ``schema``."""
    if schema.get("type") != "object":
        raise SchemaDialectError("root schema must be an object")
    out = _clean(copy.deepcopy(schema), dialect)
    if dialect == "openai_strict":
        out = _strictify(out)
    return out


def inline_schema_refs(schema: dict[str, Any], *, max_depth: int = 32) -> dict[str, Any]:
    """Return a deep copy with every ``$ref`` substituted from ``$defs``.

    Some OpenAI-compatible gateways accept a schema that uses ``$ref`` but emit
    ``{}`` at each referenced node (seen as ``ops: [{}]`` or ``content: {}`` while
    free-text sibling fields stay filled). Inlining keeps the same shape without
    references. Cyclic, unsupported or overly deep references fail explicitly;
    replacing them with object stubs would discard the nested field contract.
    """
    if not isinstance(schema, dict):
        raise SchemaDialectError("schema must be an object")
    root = copy.deepcopy(schema)
    defs = root.get("$defs") if isinstance(root.get("$defs"), dict) else {}

    def walk(node: Any, stack: frozenset[str], depth: int) -> Any:
        if isinstance(node, list):
            return [walk(v, stack, depth) for v in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            prefix = "#/$defs/"
            if not ref.startswith(prefix):
                raise SchemaDialectError(f"unsupported $ref {ref}")
            name = ref[len(prefix):]
            if name in stack:
                raise SchemaDialectError(f"cyclic $ref {ref}")
            if depth <= 0:
                raise SchemaDialectError(f"reference depth exceeded at {ref}")
            target = defs.get(name)
            if not isinstance(target, dict):
                raise SchemaDialectError(f"unresolved $ref {ref}")
            return walk(copy.deepcopy(target), stack | {name}, depth - 1)
        return {k: walk(v, stack, depth) for k, v in node.items() if k != "$defs"}

    out = walk(root, frozenset(), max_depth)
    if not isinstance(out, dict) or out.get("type") != "object":
        raise SchemaDialectError("inlined schema must be an object")
    return out


def wire_schema_for_compatible(json_schema: dict[str, Any], *, strict: bool) -> dict[str, Any]:
    """Dialect conversion plus ``$ref`` inlining for OpenAI-compatible gateways."""
    return inline_schema_refs(to_dialect(json_schema, "openai_strict" if strict else "portable"))


def _def_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _refs(node: Any) -> set[str]:
    """Names of the ``$defs`` referenced inside ``node`` (not followed into those defs)."""
    if isinstance(node, dict):
        own = {_def_name(node["$ref"])} if "$ref" in node else set()
        return own.union(*(_refs(v) for v in node.values()))
    if isinstance(node, list):
        return set().union(*(_refs(v) for v in node))
    return set()


def _object_ref(node: Any) -> tuple[str | None, bool]:
    """``(def name, in an array)`` when ``node`` is one def, optionally nullable or as array items, else no name."""
    if not isinstance(node, dict):
        return None, False
    branches = [b for b in node.get("anyOf", [node]) if b.get("type") != "null"]
    if len(branches) != 1:
        return None, False
    node = branches[0]
    if node.get("type") == "array":
        name, _ = _object_ref(node.get("items"))
        return name, True
    return (_def_name(node["$ref"]) if "$ref" in node else None), False


def key_index(schema: dict[str, Any], prop: str, noun: str) -> str:
    """The keys of every kind of the tagged-union list ``schema.properties[prop]``, one line per kind ('' when ``prop``
    is not such a list).

    For a transport that sends no response schema: names only, generated from the schema that validates the reply, so
    a field that exists only in the schema still reaches the model and a field hidden from the schema stays hidden.
    Keys every kind has are named once in the header. An object def used by one kind only is expanded one level
    (``key{a, b}`` / ``key[{a, b}]``); shared defs are named by key only.
    """
    defs = schema.get("$defs") or {}
    items = ((schema.get("properties") or {}).get(prop) or {}).get("items") or {}
    tag = (items.get("discriminator") or {}).get("propertyName")
    kinds = [_def_name(b["$ref"]) for b in items.get("oneOf") or items.get("anyOf") or [] if "$ref" in b]
    if not tag or not kinds:
        return ""
    props = {k: defs[k].get("properties") or {} for k in kinds}
    used = {k: _refs(defs[k]) for k in kinds}
    own = {d for k in kinds for d in used[k] if sum(d in used[o] for o in kinds) == 1}
    common = [p for p in props[kinds[0]] if all(p in props[k] for k in kinds)]
    lines = []
    for k in kinds:
        keys = []
        for name, p in props[k].items():
            if name in common:
                continue
            ref, array = _object_ref(p)
            inner = ", ".join(defs[ref].get("properties") or {}) if ref in own else ""
            keys.append(name + ((f"[{{{inner}}}]" if array else f"{{{inner}}}") if inner else ""))
        lines.append(f"- {props[k][tag].get('const', k)}: " + ", ".join(keys))
    return (f"\n\nKeys of each {noun} kind in the {prop} list, from the reply schema (every kind also has "
            f"{', '.join(common)}; no other key is accepted; operations keep their own keys):\n" + "\n".join(lines))


def _fmt(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(", ", ": "))


def _clean(node: Any, dialect: Dialect) -> Any:
    if isinstance(node, list):
        return [_clean(v, dialect) for v in node]
    if not isinstance(node, dict):
        return node
    node = dict(node)
    notes: list[str] = []

    if "const" in node:
        node["enum"] = [node.pop("const")]
    if "oneOf" in node:
        node["anyOf"] = list(node.pop("oneOf")) + list(node.get("anyOf", []))
    if "default" in node:
        default = node.pop("default")
        if default is not None and len(node.get("enum", [None, None])) != 1:
            notes.append(f"default {_fmt(default)}")

    if dialect == "gemini" and node.get("type") == "array" and "maxItems" in node:
        upper = node["maxItems"]
        if node.get("minItems", 0) != upper:
            # Large variable bounds can exhaust Gemini's native schema compiler even in a small schema. Preserve
            # fixed coordinate lengths on the wire; the original Pydantic model remains the authority for all limits.
            node.pop("maxItems")
            notes.append(f"at most {upper} items")

    if dialect == "openai_strict":
        if "prefixItems" in node:
            prefix = [_clean(p, dialect) for p in node.pop("prefixItems")]
            uniq: list[Any] = []
            for p in prefix:
                if p not in uniq:
                    uniq.append(p)
            node["items"] = uniq[0] if len(uniq) == 1 else {"anyOf": uniq}
        lo, hi = node.pop("minItems", None), node.pop("maxItems", None)
        if lo is not None and lo == hi:
            notes.append(f"exactly {lo} items")
        elif lo is not None or hi is not None:
            notes.append(f"{lo if lo is not None else 0}..{hi if hi is not None else 'n'} items")
        for key, word in _BOUND_WORDS.items():
            if key in node:
                notes.append(f"{word} {node.pop(key)}")
        for key in ("multipleOf", "minLength", "maxLength", "pattern", "format"):
            if key in node:
                notes.append(f"{key} {node.pop(key)}")

    for key in ("properties", "$defs"):
        if isinstance(node.get(key), dict):
            node[key] = {k: _clean(v, dialect) for k, v in node[key].items()}
    for key in ("items", "additionalProperties"):
        if isinstance(node.get(key), dict):
            node[key] = _clean(node[key], dialect)
    if isinstance(node.get("prefixItems"), list):
        node["prefixItems"] = [_clean(v, dialect) for v in node["prefixItems"]]
    if isinstance(node.get("anyOf"), list):
        flat: list[Any] = []
        for v in node["anyOf"]:
            v = _clean(v, dialect)
            if isinstance(v, dict) and set(v) == {"anyOf"}:
                flat.extend(v["anyOf"])
            else:
                flat.append(v)
        deduped: list[Any] = []
        for v in flat:
            if v not in deduped:
                deduped.append(v)
        node["anyOf"] = deduped

    if "$ref" in node:  # both Gemini and OpenAI strict reject siblings of $ref
        return {"$ref": node["$ref"]}

    if isinstance(node.get("properties"), dict):
        required = list(node.get("required", []))
        for name, prop in node["properties"].items():
            # Discriminator-like single-value enums must always be present.
            if isinstance(prop, dict) and isinstance(prop.get("enum"), list) and len(prop["enum"]) == 1 and name not in required:
                required.append(name)
        node["required"] = required

    if notes:
        desc = node.get("description")
        node["description"] = (desc.rstrip(". ") + ". " if desc else "") + "; ".join(notes)

    allowed = _OPENAI_STRICT_KEYS if dialect == "openai_strict" else _GEMINI_KEYS
    return {k: v for k, v in node.items() if k in allowed}


def admits_null(node: Any, defs: dict[str, Any] | None = None) -> bool:
    if not isinstance(node, dict):
        return False
    t = node.get("type")
    if t == "null" or (isinstance(t, list) and "null" in t):
        return True
    if "$ref" in node and defs is not None:
        return admits_null(_resolve(node["$ref"], defs), defs)
    return any(admits_null(v, defs) for v in node.get("anyOf", []) + node.get("oneOf", []))


def _resolve(ref: str, defs: dict[str, Any]) -> Any:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise SchemaDialectError(f"unsupported $ref {ref}")
    return defs.get(ref[len(prefix):], {})


def _make_nullable(node: dict[str, Any]) -> dict[str, Any]:
    if "anyOf" in node:
        return {**node, "anyOf": [*node["anyOf"], {"type": "null"}]}
    desc = node.get("description")
    inner = {k: v for k, v in node.items() if k != "description"}
    out: dict[str, Any] = {"anyOf": [inner, {"type": "null"}]}
    if desc and "$ref" not in node:
        out["description"] = desc + " (null = default)"
    return out


#: What a strict node must name (AC37, BHD1-022): OpenAI rejects the whole request (HTTP 400 invalid_json_schema) for one
#: node without them, e.g. ``{}`` from an ``Any`` field made nullable (``anyOf: [{}, {"type": "null"}]``).
_TYPED_KEYS = ("type", "$ref", "anyOf", "enum")


def _strictify(node: Any, path: str = "$") -> Any:
    """Close every object and make its optional fields nullable; an untyped node raises :class:`SchemaDialectError`
    naming its path, so the caller falls back locally instead of spending a rejected request."""
    if isinstance(node, list):
        return [_strictify(v, f"{path}|{i}") for i, v in enumerate(node)]
    if not isinstance(node, dict):
        return node
    if not any(k in node for k in _TYPED_KEYS):
        raise SchemaDialectError(f"strict mode needs a type at every node; untyped node at {path}")
    node = dict(node)
    if isinstance(node.get("$defs"), dict):
        node["$defs"] = {k: _strictify(v, f"{path}.$defs.{k}") for k, v in node["$defs"].items()}
    if node.get("type") == "object":
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            raise SchemaDialectError("strict mode cannot express free-form objects")
        if node.get("additionalProperties") not in (None, False):
            raise SchemaDialectError("strict mode needs additionalProperties: false")
        required = set(node.get("required", []))
        new_props = {}
        for name, prop in props.items():
            prop = _strictify(prop, f"{path}.{name}")
            if name not in required and not admits_null(prop):
                prop = _make_nullable(prop)
            new_props[name] = prop
        node["properties"] = new_props
        node["required"] = list(new_props)
        node["additionalProperties"] = False
    if isinstance(node.get("items"), dict):
        node["items"] = _strictify(node["items"], f"{path}[]")
    if isinstance(node.get("anyOf"), list):
        node["anyOf"] = _strictify(node["anyOf"], path)
    return node


def drop_nulls(obj: Any) -> Any:
    """Remove null-valued object keys recursively (list items are kept)."""
    if isinstance(obj, dict):
        return {k: drop_nulls(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [drop_nulls(v) for v in obj]
    return obj


def nullable_required_violations(schema: dict[str, Any]) -> list[str]:
    """Paths of required properties that also admit null (breaks drop_nulls)."""
    defs = schema.get("$defs", {})
    found: list[str] = []

    def walk(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        props = node.get("properties")
        if isinstance(props, dict):
            for name in node.get("required", []):
                if admits_null(props.get(name), defs):
                    found.append(f"{path}.{name}")
            for name, prop in props.items():
                walk(prop, f"{path}.{name}")
        for key in ("items", "additionalProperties"):
            walk(node.get(key), f"{path}[]")
        for i, v in enumerate(node.get("anyOf", []) + node.get("oneOf", []) + node.get("prefixItems", [])):
            walk(v, f"{path}|{i}")

    walk(schema, "$")
    for name, d in defs.items():
        walk(d, f"$defs.{name}")
    return found


def schema_stats(schema: dict[str, Any]) -> dict[str, int]:
    """Size figures used in call records and tests (chars, object properties)."""
    props = 0

    def walk(node: Any) -> None:
        nonlocal props
        if isinstance(node, dict):
            if isinstance(node.get("properties"), dict):
                props += len(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return {"chars": len(json.dumps(schema, separators=(",", ":"))), "properties": props}
