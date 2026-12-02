"""Typed design answers sent with a new request (task 11-27-ux-first-minutes, design §6.2; contract
``.trellis/spec/backend/design-answers.md``).

A person who changes a value of the conversation's current adopted design (the adopted-mode form, the parameter panel)
sends a NEW request carrying ``design_answers {design_ref, question_set_id, answers}``. :func:`check` validates it
against that exact version before anything is written; ``services/assistant.send`` freezes :func:`frozen` on the
request as ``request["design_answers"]``; ``design_plans._snapshot`` starts the new root's design source from its
``overrides``, so every version that request adopts must hold them (``design_spec.honoured_overrides``, else
``design_constraint_mismatch``) and shows them as ``user_choice`` decisions. Free text never becomes a typed value.

:func:`confirmed` (design §6.4) names, per ``user_choice`` decision of an ended request's design, the check that covers
its value in what that request built: read only, cached per process.

The route of an answered request (R17-12, R17-15; ``.trellis/spec/backend/design-answers.md`` §3.5): its saved geometry
changes only through a revision of the answered version (:func:`require_route`, the main agent's write gate;
``design_plans._begin`` binds each of its ``plan_design`` calls to that version) that differs from it only in the sent
values and what their bindings drive (:func:`exceeded`, checked at adoption). A request that ends without such a
revision fails and says so (:func:`unapplied`).
"""
from __future__ import annotations

import copy
import json
import math
import threading
import uuid
from collections import OrderedDict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.design_contracts import DesignQuestion, DesignRef
from ..errors import AppError, conflict
from ..models import (AiConversation, AiDesignPlanVersion, AiOperation, AssemblyBuildStep, AssemblyMate, AssemblyRevision,
                      ModelRevision, NodeRun, User)
from . import design_plans
from .design_spec import honoured_overrides, semantic_anchor

#: Answers (overrides) one request may pin; the send body's bound (``api/assistant.py`` ``DesignAnswersIn``).
MAX_ANSWERS = 16
#: A confirmed value's states, best first: a parameter's row is the worst of its bound fields'.
STATES = ('checked', 'not_checked', 'pending', 'failed')
#: The covering checks (design §6.4): a compiled definition's own STEP check, an AI-modelled one's requirement check,
#: a relation's mate residual on the assembly revision.
COMPILE_CHECK, CONFORMANCE_CHECK, MATE_CHECK = 'model.compile_check', 'model.conformance', 'assembly.mate_residual'
#: Mate solve statuses: applied, and what ``assembly.mate_residual`` fails on.
_SOLVED, _UNSOLVED = ('solved', 'redundant'), ('conflict', 'broken', 'invalid', 'dropped')
#: The operations that build a design: an assembly, or the one part of a part design.
_BUILDS = ('assembly_create', 'model_create')
#: Rows kept in the per-process cache, keyed by (design version id, root ``updated_at``).
CACHE_SIZE = 256


def _invalid(message: str, reason: str, **details: Any) -> AppError:
    return AppError(422, 'design_answer_invalid', message, {'reason': reason, **details})


def _question(item: DesignQuestion, answer: dict) -> dict:
    """A question's answer as ``design_plans.respond`` takes it: an option of the table, or a custom value where the
    question allows one, inside its type and bounds."""
    if answer['kind'] == 'option':
        option = next((o for o in item.options if o.id == answer['option_id']), None)
        if option is None:
            raise _invalid('the answer names an unknown option', 'unknown_option', question_key=item.key)
        value = option.value
    else:
        if not item.allow_custom:
            raise _invalid('this question only accepts its listed options', 'custom_not_allowed', question_key=item.key)
        value = answer['value']
    try:
        design_plans._check_value(item, value)
    except AppError as exc:
        raise _invalid(exc.message, 'out_of_bounds' if 'minimum' in exc.details else 'wrong_type', **exc.details) from exc
    return {'field_path': list(item.field_path), 'value': value, 'unit': item.unit, 'question_id': item.id,
            'key': item.key, 'label': item.label}


def _parameter(data: dict, driven: dict[str, list], answer: dict) -> dict:
    """A parameter's new value, pinned on ``["parameters", i, "value"]`` (the plan's index; the anchor names the key):
    a parameter of the version, a finite number inside its min / max, driving at least one binding."""
    key = answer['parameter_key']
    found = next(((i, p) for i, p in enumerate(data.get('parameters') or []) if p.get('key') == key), None)
    if found is None:
        raise _invalid('the answer names an unknown parameter', 'unknown_parameter', parameter_key=key)
    index, parameter = found
    value = answer['value']
    if type(value) not in (int, float) or not math.isfinite(value):
        raise _invalid('a parameter takes a finite number', 'wrong_type', parameter_key=key)
    low, high = parameter.get('min'), parameter.get('max')
    if (low is not None and value < low) or (high is not None and value > high):
        raise _invalid("the value is outside this parameter's bounds", 'out_of_bounds', parameter_key=key,
                       minimum=low, maximum=high)
    if not driven.get(key):
        raise _invalid('this parameter drives no other dimension; ask for the change in words instead',
                       'parameter_drives_nothing', parameter_key=key)
    return {'field_path': ['parameters', index, 'value'], 'value': value, 'unit': parameter.get('unit'),
            'parameter_key': key, 'key': key, 'label': parameter.get('label') or key}


def check(db: Session, user: User, conv: AiConversation, body: dict, *, request: dict, main_agent: bool) -> list[dict]:
    """The overrides of ``body`` (``DesignAnswersIn`` as JSON) for a send in ``conv`` whose resolved sources are
    ``request`` (``{target, references, materials}``) and that is a main-agent turn (``main_agent``: operation
    ``auto`` with the main agent on), in answer order. Read only; raises before any write:

    - 422 ``design_answer_invalid`` with ``reason``: ``unknown_design`` (not a design of this conversation and person),
      ``path_unsupported`` (not a main-agent turn, a target, a reference the design's scope did not bind exactly, or
      materials: the request would take another path, the answers unpinned), ``unknown_question_set``,
      ``unknown_question``, ``unknown_option``, ``custom_not_allowed``, ``wrong_type``, ``out_of_bounds``,
      ``unknown_parameter``, ``parameter_drives_nothing``, ``duplicate_answer`` (two answers on one field);
    - the revision path's (``design_plans.revisable``): 409 ``design_stale`` (not the conversation's current design, or
      its request cancelled or closed), 409 ``design_not_authorized`` (never adopted), 422 ``context_over_budget``
      (a lineage of 16); and ``design_plans._row``'s 409 ``design_scope_mismatch`` / ``design_hash_mismatch``.

    Each override has ``respond``'s shape: ``field_path``, ``value``, ``unit``, ``question_id`` or ``parameter_key``,
    ``key``, ``label`` and ``semantic_anchor`` (the field's owner in this version: what survives a reorder)."""
    ref = DesignRef.model_validate(body['design_ref'])
    row = db.get(AiDesignPlanVersion, ref.version_id)
    if row is None or row.conversation_id != conv.id or row.user_id != user.id:
        raise _invalid('the answered design is not a design of this conversation', 'unknown_design')
    design_plans._row(db, ref)
    row = design_plans.revisable(db, conv.id, user.id, conv.project_id, row.id)
    origin = db.get(AiOperation, row.root_operation_id)
    scope = ((origin.request if origin else None) or {}).get('scope')
    if not main_agent or not design_plans.plannable({**request, 'scope': scope}):
        raise _invalid('design answers hold only on a request to the assistant (operation auto) without a target, '
                       "materials or references its design's scope did not bind; any other request takes another path",
                       'path_unsupported')
    data = row.content
    answers = body.get('answers') or []
    if any('question_id' in a for a in answers) and str(body.get('question_set_id')) != design_plans.question_set_id(row):
        raise _invalid("the answers do not name this design version's question set", 'unknown_question_set')
    questions = {q['id']: DesignQuestion.model_validate(q) for q in data.get('questions') or []}
    driven = design_plans.driven_fields(data)
    overrides, fields = [], set()
    for answer in answers:
        if 'question_id' in answer:
            item = questions.get(answer['question_id'])
            if item is None:
                raise _invalid('the answer names an unknown question', 'unknown_question', question_id=answer['question_id'])
            override = _question(item, answer)
        else:
            override = _parameter(data, driven, answer)
        field = json.dumps(override['field_path'])
        if field in fields:
            raise _invalid('two answers set the same design field', 'duplicate_answer', field_path=override['field_path'])
        fields.add(field)
        overrides.append({**override, 'semantic_anchor': semantic_anchor(data, override['field_path'])})
    return overrides


def frozen(body: dict, overrides: list[dict]) -> dict:
    """``request["design_answers"]``: the answered version, its overrides and the body's digest (a replay of the
    client_request_id with other answers is 409 ``idempotency_conflict``)."""
    return {'design_ref': body['design_ref'], 'overrides': overrides, 'body_sha256': design_plans.digest(body)}


# --- the route of an answered request (R17-12, R17-15; spec design-answers.md §3.5) ---------------------------------

#: Write tools an answered request may call at any time: its scope, and the design route itself (``design_plans._begin``
#: binds each ``plan_design`` of it to the answered version; ``_adopt`` checks the result with :func:`exceeded`).
ROUTE_TOOLS = frozenset({'declare_scope', 'plan_design'})
#: Write tools that build the adopted revision or work on what it saved: only once the request adopted it.
BUILD_TOOLS = frozenset({'create_part', 'create_model', 'create_assembly', 'generate_drawing', 'create_process_plan',
                         'create_quote'})
#: ``create_assembly`` arguments that would build from another source than the adopted revision.
OTHER_SOURCES = ('source_operation_id', 'source_message_seq', 'spec_version_id', 'base_spec_version_id',
                 'file_version_ids', 'design_from_requirements')
#: Two numbers within this absolute (and the same relative) tolerance are one value (:func:`exceeded`).
ABS_TOL = 1e-9
_CJK_START, _CJK_END = '㐀', '鿿'
_ABSENT = object()


def answered_version(request: dict | None) -> uuid.UUID | None:
    """The version a request's frozen ``design_answers`` answered (``design_ref.version_id``), else None."""
    return _uuid((((request or {}).get('design_answers') or {}).get('design_ref') or {}).get('version_id'))


def _root(db: Session, op: AiOperation) -> AiOperation | None:
    from .orchestrator import root_of
    root_id = root_of(op)
    return op if root_id == op.id else db.get(AiOperation, root_id)


def _answers(root: AiOperation | None) -> dict | None:
    return ((root.request or {}).get('design_answers') or None) if root is not None else None


def _labels(overrides: list[dict], zh: bool = False) -> str:
    """The sent values as "label = value unit", joined as the web's Apply text joins its clauses."""
    def shown(o: dict) -> str:
        value = o.get('value')
        text = ('true' if value else 'false') if isinstance(value, bool) else str(value)
        return f"{o.get('label') or o.get('key')} = {text}" + (f" {o['unit']}" if o.get('unit') else '')
    return ('；' if zh else '; ').join(shown(o) for o in overrides)


def _patch(overrides: list[dict]) -> list[dict]:
    """The exact revision patch of the sent values: one replace per override."""
    return [{'op': 'replace', 'path': list(o['field_path']), 'value': o['value']} for o in overrides]


def require_route(db: Session, turn: AiOperation, name: str, args: dict | None) -> None:
    """The write gate of a request whose root carries ``design_answers`` (none for any other request): 409
    ``design_answers_unapplied`` for a write tool off its route. ``orchestrator_tools.run_tool`` checks it after the scope
    gate, ``orchestrator._scope_refusal`` before a step is put to the person.

    - :data:`ROUTE_TOOLS` always pass;
    - :data:`BUILD_TOOLS` pass once the request adopted its revision (its design state's ``current_ref``), except a
      ``create_assembly`` naming another source (:data:`OTHER_SOURCES`; ``args`` None: not checked);
    - every other write tool (``modify_model``, ``modify_assembly``, ``set_appearance``, the workflow, drawing-intake,
      ``extract_spec`` and drafting tools) is refused: it would change saved work outside the answered design.

    Before adoption the refusal names the exact call: ``details = {revise_version_id, patch, tool: 'plan_design'}``,
    ``patch`` one replace per sent value. After it: ``{version_id, tool}`` (the adopted version, its build tool)."""
    root = _root(db, turn)
    answers = _answers(root)
    if not answers or name in ROUTE_TOOLS:
        return
    overrides = answers.get('overrides') or []
    sent = _labels(overrides)
    adopted = design_plans._state(root).get('current_ref') or {}
    if adopted.get('version_id'):
        version = f"design v{adopted.get('version')} ({adopted['version_id']})"
        if name in BUILD_TOOLS:
            others = [key for key in OTHER_SOURCES if name == 'create_assembly' and args
                      and args.get(key) not in (None, False, [], '')]
            if not others:
                return
            raise conflict('design_answers_unapplied', f"this request's typed values ({sent}) are in its adopted {version}, "
                           f"which create_assembly builds alone: call it again without {', '.join(others)} (the adopted "
                           'design carries its own sources)', version_id=adopted['version_id'], tool='create_assembly',
                           drop=others)
        row = db.get(AiDesignPlanVersion, _uuid(adopted['version_id']))
        content = row.content if row is not None else {}
        kind = next((d.get('kind') for d in content.get('definitions') or [] if d.get('key') == content.get('root')), None)
        tool, build = (('create_part', 'create_part, then create_model') if kind not in (None, 'assembly')
                       else ('create_assembly', 'create_assembly'))
        raise conflict('design_answers_unapplied', f"this request's typed values ({sent}) are in its adopted {version}; "
                       f'{name} would change saved work outside it: build that revision ({build}), then its drawing, '
                       'process plan or quote from what the build saved', version_id=adopted['version_id'], tool=tool)
    ref = answers.get('design_ref') or {}
    patch = _patch(overrides)
    raise conflict('design_answers_unapplied', f"this request carries the person's typed values ({sent}) for design "
                   f"v{ref.get('version')}; they reach the saved geometry only through a revision of that design: call "
                   f"plan_design with revise_version_id={ref.get('version_id')} and patch="
                   f'{json.dumps(patch, ensure_ascii=False)}. Any other value that must follow an answered parameter gets a '
                   f'binding naming it in the same patch; then build the adopted revision. {name} stays refused for this '
                   'request', revise_version_id=str(ref.get('version_id')), patch=patch, tool='plan_design')


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if type(a) in (int, float) and type(b) in (int, float):
        return math.isclose(a, b, rel_tol=ABS_TOL, abs_tol=ABS_TOL)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same, a, b))
    return a == b


def _walk(expected: Any, actual: Any, path: tuple, skip: set[tuple], out: list[tuple]) -> None:
    """Every leaf of ``expected`` and ``actual`` that differs, outside ``skip`` (a list of another length is one)."""
    if path in skip:
        return
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in [*expected, *(k for k in actual if k not in expected)]:
            _walk(expected.get(key, _ABSENT), actual.get(key, _ABSENT), (*path, key), skip, out)
    elif isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        for index, (e, a) in enumerate(zip(expected, actual)):
            _walk(e, a, (*path, index), skip, out)
    elif expected is _ABSENT or actual is _ABSENT or not _same(expected, actual):
        out.append((list(path), None if expected is _ABSENT else expected, None if actual is _ABSENT else actual))


def _shown(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 80 else text[:79] + '…'


def _named(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _entry(items: Any, index: Any) -> dict:
    """``items[index]`` when ``items`` is a list and that entry a record, else ``{}``."""
    ok = isinstance(items, list) and type(index) is int and 0 <= index < len(items) and isinstance(items[index], dict)
    return items[index] if ok else {}


def _owner(contents: tuple[dict, ...], path: list) -> dict[str, str]:
    """Whose value the design field ``path`` is, in the design's own words, for the person (RF-4; never a key or an
    index): ``label``, a parameter's label or the name of the part (definition) or instance the field belongs to;
    ``item``, the part requirement's or interface's label within that part; ``unit``, a parameter's unit. Each name is
    the first of ``contents`` (the answered design, then the revision) that has it; a field without a named owner (the
    title, a relation, a deliverable) gets none."""
    def at(collection: str, index: Any) -> dict:
        return next((found for content in contents if (found := _entry(content.get(collection), index))), {})

    def part(key: Any) -> str | None:
        return next((_named(d.get('name')) for content in contents for d in content.get('definitions') or []
                     if isinstance(d, dict) and d.get('key') == key and _named(d.get('name'))), None)

    def requirement(key: Any, index: Any) -> str | None:
        return next((label for content in contents if isinstance(key, str) and (label := _named(
            _entry((content.get('part_requirements') or {}).get(key), index).get('label')))), None)

    head, index = (path[0] if path else None), (path[1] if len(path) > 1 else None)
    if head == 'parameters':
        parameter = at('parameters', index)
        out = {'label': _named(parameter.get('label')), 'unit': _named(parameter.get('unit'))}
    elif head in ('part_requirements', 'quantities'):
        item = requirement(index, path[2]) if head == 'part_requirements' and len(path) > 2 else None
        out = {'label': part(index), 'item': item}
    elif head == 'definitions':
        out = {'label': _named(at('definitions', index).get('name'))}
    elif head == 'instances':
        instance = at('instances', index)
        out = {'label': _named(instance.get('name')) or part(instance.get('definition'))}
    elif head == 'interfaces':
        interface = at('interfaces', index)
        out = {'label': part(interface.get('owner')), 'item': _named(interface.get('name'))}
    else:
        out = {}
    return {key: value for key, value in out.items() if value}


def _stated(constraint: dict) -> dict[str, str]:
    """A hard constraint's owner for the person: its own label (the person's requirement), else nothing."""
    label = _named(constraint.get('label'))
    return {'label': label} if label else {}


def exceeded(base: dict, data: dict, overrides: list[dict], *, version: int | None = None) -> list[dict]:
    """What a revision ``data`` of the answered version's canonical content ``base`` changes beyond this request's
    ``overrides`` (the sent values): issues ``{code: design_change_not_sent, message, details: {field_path, label?,
    item?, unit?, value (expected), actual}}``, none when it is exact; ``label`` / ``item`` / ``unit`` name the field's
    owner for the person (:func:`_owner`; a binding's: its bound field's; a hard constraint's: its own label). ``data``
    is the content ``design_plans._adopt`` saves.

    - The answered keys are the parameters the overrides set (``["parameters", i, "value"]`` → ``base.parameters[i]``).
    - Every base binding (by ``field_path``) stays with its ``expr``. An added binding names at least one answered key
      (``design_params.names``) and only parameters of ``base``.
    - ``expected`` is ``base`` with each override's field set to its value, its bindings and the accepted added ones,
      normalized as authoring normalizes (bindings evaluated, mirrors derived) and dumped as ``_adopt`` dumps.
    - ``allowed``: the override fields and every field a binding of an answered key drives in ``expected``. A hard
      constraint on any other field is kept as it was (a multiset without ids); one on an allowed field may be re-quoted.
    - Every other leaf is equal (numbers within :data:`ABS_TOL`), except ``decisions`` and ``questions[].id``, which the
      server writes."""
    from pydantic import ValidationError

    from ..ai.design_contracts import DesignPlanContent
    from .design_params import ExpressionError, names
    from .design_spec import normalize_plan_content

    parameters = base.get('parameters') or []
    known = {p.get('key') for p in parameters}
    keys = {parameters[path[1]]['key'] for path in (list(o.get('field_path') or []) for o in overrides)
            if len(path) == 3 and path[0] == 'parameters' and path[2] == 'value' and type(path[1]) is int
            and 0 <= path[1] < len(parameters)}
    sent, where = _labels(overrides), f'design v{version}' if version is not None else 'the answered design'
    keep = '(this request did not ask for it, even if an earlier message did)'
    follow = 'a value that must follow an answered parameter gets a binding naming it'
    leaves: list[dict] = []
    bound: list[dict] = []
    constrained: list[dict] = []
    flagged: set[tuple] = set()

    def issue(into: list[dict], field_path: list, expected: Any, actual: Any, said: str, *, of: list | None = None,
              named: dict | None = None) -> None:
        owner = named if named is not None else _owner((base, data), field_path if of is None else of)
        into.append({'code': 'design_change_not_sent', 'message': f'this request sends only {sent}; {said}',
                     'details': {'field_path': field_path, **owner, 'value': expected, 'actual': actual}})

    old = {json.dumps(b['field_path']): (i, b) for i, b in enumerate(base.get('bindings') or [])}
    kept: set[str] = set()
    added: list[tuple[int, dict]] = []
    for index, binding in enumerate(data.get('bindings') or []):
        field = json.dumps(binding.get('field_path'))
        if field in old:
            kept.add(field)
            if old[field][1]['expr'] != binding.get('expr'):
                flagged.add(tuple(binding['field_path']))
                issue(bound, ['bindings', index], old[field][1]['expr'], binding.get('expr'),
                      f"the binding of {field} is {binding.get('expr')!r} here and {old[field][1]['expr']!r} in {where}: "
                      f'keep it {keep}; {follow}', of=binding['field_path'])
            continue
        try:
            named = names(str(binding.get('expr')))
        except ExpressionError:
            named = set()
        if named & keys and named <= known:
            added.append((index, copy.deepcopy(binding)))
            continue
        flagged.add(tuple(binding.get('field_path') or ()))
        issue(bound, ['bindings', index], None, binding.get('expr'),
              f"the binding added on {field} ({binding.get('expr')}) names "
              + ('a parameter ' + where + ' does not have' if named & keys else
                 f"no parameter this request sends ({', '.join(sorted(keys)) or 'none'})")
              + f': remove it and keep that field as in {where} {keep}', of=list(binding.get('field_path') or []))
    for field, (index, binding) in old.items():
        if field not in kept:
            flagged.add(tuple(binding['field_path']))
            issue(bound, ['bindings', index], binding['expr'], None,
                  f"the binding of {field} ({binding['expr']}) in {where} is missing here: keep it {keep}; {follow}",
                  of=binding['field_path'])

    def normalized(bindings: list[dict]) -> dict:
        out = copy.deepcopy(base)
        for o in overrides:
            design_plans._apply(out, 'replace', list(o['field_path']), copy.deepcopy(o['value']), True)
        out['bindings'] = [*copy.deepcopy(base.get('bindings') or []), *bindings]
        return DesignPlanContent.model_validate(normalize_plan_content(out)).model_dump(mode='json')

    try:
        expected = normalized([binding for _, binding in added])
    except (AppError, ValidationError, ValueError, TypeError, KeyError):  # an added binding the answered design cannot take
        for index, binding in added:
            flagged.add(tuple(binding['field_path']))
            issue(bound, ['bindings', index], None, binding['expr'],
                  f"the binding added on {json.dumps(binding['field_path'])} ({binding['expr']}) does not apply to "
                  f'{where}: remove it and keep that field as in {where} {keep}', of=binding['field_path'])
        expected = normalized([])
    driven = design_plans.driven_fields(expected)
    allowed = {tuple(o['field_path']) for o in overrides} | {tuple(p) for key in keys for p in driven.get(key) or []}

    def fixed(content: dict) -> list[tuple[int, dict]]:
        return [(i, {k: v for k, v in c.items() if k != 'id'}) for i, c in enumerate(content.get('hard_constraints') or [])
                if tuple(c.get('field_path') or ()) not in allowed]
    left = fixed(data)
    for index, constraint in fixed(expected):
        match = next((n for n, (_, other) in enumerate(left) if _same(constraint, other)), None)
        if match is not None:
            left.pop(match)
            continue
        issue(constrained, ['hard_constraints', index], constraint, None,
              f"the hard constraint {constraint.get('label')!r} on {json.dumps(constraint.get('field_path'))} "
              f"({_shown(constraint.get('value'))}) of {where} is changed or missing here: keep it {keep}",
              named=_stated(constraint))
    for index, constraint in left:
        issue(constrained, ['hard_constraints', index], None, constraint,
              f"the hard constraint {constraint.get('label')!r} on {json.dumps(constraint.get('field_path'))} is new or "
              f'changed here; this request may state a constraint only on a sent value or a field its bindings drive',
              named=_stated(constraint))

    count = max(len(expected.get('questions') or []), len(data.get('questions') or []))
    skip = {('decisions',), ('hard_constraints',), ('bindings',), *allowed, *flagged,
            *(('questions', i, 'id') for i in range(count))}
    diffs: list[tuple] = []
    _walk(expected, data, (), skip, diffs)
    for path, want, got in diffs:
        issue(leaves, path, want, got, f'{json.dumps(path, ensure_ascii=False)} is {_shown(got)} here and {_shown(want)} '
              f'in {where}: keep it {keep}; {follow}')
    return [*leaves, *bound, *constrained]


def refuse_exceeded(base: dict, data: dict, overrides: list[dict], *, version: int | None = None,
                    version_id: Any = None) -> None:
    """422 ``invalid_design_plan`` with :func:`exceeded`'s issues (the shape ``orchestrator._finished`` and the panel's
    ``DesignValidationFailure`` read: ``problems``, bounded ``issues``, ``issues_truncated`` / ``issues_omitted`` past
    12); nothing when the revision is exact."""
    from ..ai.design_agent import bounded_validation_issues

    issues = exceeded(base, data, overrides, version=version)
    if not issues:
        return
    details: dict[str, Any] = {'problems': '\n'.join(f"{i['code']}: {i['message']}" for i in issues[:12]),
                               'issues': bounded_validation_issues(issues)}
    if len(issues) > 12:
        details.update(issues_truncated=True, issues_omitted=len(issues) - 12)
    where = f'design v{version}' if version is not None else 'the answered design'
    raise AppError(422, 'invalid_design_plan', f'the revision changes {len(issues)} value(s) this request did not send; '
                   f'keep each as in {where} and patch revise_version_id={version_id} with only the sent values and '
                   'bindings that name an answered parameter; nothing was saved', details)


def unapplied(db: Session, op: AiOperation) -> dict | None:
    """``{error, lead}`` when ``op``'s request carries ``design_answers`` and its design state adopted no version
    (``current_ref`` unset), else None: ``error`` = ``{code: design_answers_not_applied, message, details: {design_ref}}``
    and ``lead`` the answer's first line in the request's language ("未应用：… / Not applied: …").
    ``orchestrator._finish`` ends such a turn failed with both."""
    root = _root(db, op)
    answers = _answers(root)
    if not answers or design_plans._state(root).get('current_ref'):
        return None
    zh = any(_CJK_START <= ch <= _CJK_END for ch in str((root.request or {}).get('text') or ''))
    overrides = answers.get('overrides') or []
    ref = answers.get('design_ref') or {}
    sent = _labels(overrides, zh)
    lead = (f'未应用：{sent} 没有写入设计（没有保存新的设计版本）。' if zh else
            f'Not applied: {sent} did not reach the design (no new design version was saved).')
    return {'error': {'code': 'design_answers_not_applied', 'message': f'the typed values ({_labels(overrides)}) were not '
                      f"applied: this request saved no revision of design v{ref.get('version')}",
                      'details': {'design_ref': copy.deepcopy(ref)}}, 'lead': lead}


_lock = threading.Lock()
_cache: OrderedDict[tuple[str, str], list[dict]] = OrderedDict()


def clear_cache() -> None:
    """Empty :func:`confirmed`'s cache (tests: module state shared within a pytest process)."""
    with _lock:
        _cache.clear()


def confirmed(db: Session, root: AiOperation, projection: dict) -> list[dict]:
    """The confirmed rows of an ended request's design (``projection``: the design summary on its root ``root``), one
    per ``user_choice`` decision in plan order: ``{decision_key, label, value, unit, check: {name, status, subject} |
    None, state, reason?}``, ``state`` one of :data:`STATES`, by one rule for every field (design §6.4):

    - ``part_requirements.<D>``: the requirement check of D's revision saved by this request's latest build of the
      version (:data:`COMPILE_CHECK` when compiled, else :data:`CONFORMANCE_CHECK`): passed → ``checked``, failed →
      ``failed``, anything else → ``pending`` (``not_run``); no revision → ``pending`` (``not_built``);
    - a relation's own value (``relations[i].params.*``): that relation's mate on the assembly revision, under
      :data:`MATE_CHECK`: unsolved → ``failed``, solved with the check recorded → ``checked``, else ``pending``;
    - a parameter (``["parameters", i, "value"]``): each field a binding of it sets, by these rules; the worst wins;
    - an explicit placement, or anything else: ``not_checked``, ``reason: no_product_check`` (a product check is L2's).

    Read only: it changes no result state (a failed check is also what keeps that state from "verified"). Called only
    for a request root whose request ended (``services/assistant.operations_out``) and cached per process by (version
    id, root ``updated_at``), so a conversation poll with a warm cache runs no query of it."""
    version_id = str((projection.get('ref') or {}).get('version_id') or '')
    key = (version_id, root.updated_at.isoformat() if root.updated_at else '')
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return copy.deepcopy(_cache[key])
    rows = _confirmed(db, root, version_id)
    with _lock:
        _cache[key] = rows
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return copy.deepcopy(rows)


#: A value no product check covers.
_NO_CHECK = {'check': None, 'state': 'not_checked', 'reason': 'no_product_check'}


def _confirmed(db: Session, root: AiOperation, version_id: str) -> list[dict]:
    row = db.get(AiDesignPlanVersion, _uuid(version_id)) if _uuid(version_id) else None
    if row is None or row.conversation_id != root.conversation_id:
        return []
    data = row.content
    decisions = [d for d in data.get('decisions') or [] if d.get('origin') == 'user_choice']
    if not decisions:
        return []
    overrides: dict[str, dict] = {}
    for override in honoured_overrides(data, row.source_snapshot or {}):
        overrides.setdefault(override['key'], override)
    built = _Built(db, root, row)
    driven = design_plans.driven_fields(data)
    out = []
    for decision in decisions:
        path = list((overrides.get(decision['key']) or {}).get('field_path') or [])
        states = [_covered(data, field, built) for field in _fields(data, driven, path)]
        worst = max(states, key=lambda s: STATES.index(s['state'])) if states else dict(_NO_CHECK)
        out.append({'decision_key': decision['key'], 'label': decision.get('label'), 'value': decision.get('value'),
                    'unit': decision.get('unit'), **worst})
    return out


def _fields(data: dict, driven: dict[str, list], path: list) -> list[list]:
    """The fields that carry a confirmed value: a parameter's bound fields (none when it drives nothing), else its own."""
    if len(path) == 3 and path[0] == 'parameters':
        try:
            return driven.get(data['parameters'][path[1]]['key']) or []
        except (IndexError, KeyError, TypeError):
            return []
    return [path] if path else []


def _covered(data: dict, path: list, built: _Built) -> dict:
    """One field's covering check and its state (:func:`confirmed`'s rule)."""
    if path[0] == 'part_requirements' and len(path) > 1:
        definition = str(path[1])
        rev = built.revision(definition)
        if rev is None:
            return {'check': None, 'state': 'pending', 'reason': 'not_built'}
        status = ((rev.checks or {}).get('conformance') or {}).get('status')
        name = COMPILE_CHECK if (rev.ai_summary or {}).get('engine') == 'requirements_compiler' else CONFORMANCE_CHECK
        names = {d.get('key'): d.get('name') for d in data.get('definitions') or []}
        check = {'name': name, 'status': status, 'subject': f'{names.get(definition) or definition} R{rev.rev_no}'}
        if status in ('passed', 'failed'):
            return {'check': check, 'state': 'checked' if status == 'passed' else 'failed'}
        return {'check': check, 'state': 'pending', 'reason': 'not_run'}
    if path[0] == 'relations' and len(path) > 2 and path[2] == 'params':
        try:
            relation = str(data['relations'][path[1]]['key'])
        except (IndexError, KeyError, TypeError):
            return dict(_NO_CHECK)
        found = built.mate(relation)
        if found is None:
            return {'check': None, 'state': 'pending', 'reason': 'not_built'}
        mate, asm = found
        check = {'name': MATE_CHECK, 'status': mate.status, 'subject': f'A{asm.rev_no} {relation}'}
        if mate.status in _UNSOLVED:
            return {'check': check, 'state': 'failed'}
        if mate.status in _SOLVED and (((asm.checks or {}).get(MATE_CHECK) or {}).get('latest') or {}).get('status'):
            return {'check': check, 'state': 'checked'}
        return {'check': check, 'state': 'pending', 'reason': 'not_run'}
    return dict(_NO_CHECK)


class _Built:
    """What the request's latest build of the version saved, read once on first use: each definition's model revision
    (that build's progress rows, or a part design's one revision) and each relation's mate on the assembly revision and
    its sub-assembly revisions."""

    def __init__(self, db: Session, root: AiOperation, row: AiDesignPlanVersion) -> None:
        self.db, self.root, self.row = db, root, row
        self._revisions: dict[str, ModelRevision] | None = None
        self._mates: dict[str, tuple[AssemblyMate, AssemblyRevision]] = {}

    def revision(self, definition: str) -> ModelRevision | None:
        return self._load().get(definition)

    def mate(self, relation: str) -> tuple[AssemblyMate, AssemblyRevision] | None:
        self._load()
        return self._mates.get(relation)

    def _load(self) -> dict[str, ModelRevision]:
        if self._revisions is not None:
            return self._revisions
        from .assemblies import subassembly_revisions
        from .orchestration import build_scope
        db, root, version = self.db, self.root, str(self.row.id)
        self._revisions = {}
        ops = db.scalars(select(AiOperation).where(
            AiOperation.project_id == root.project_id, AiOperation.request['root_op_id'].astext == str(root.id),
            AiOperation.kind.in_(_BUILDS)).order_by(AiOperation.created_at.desc(), AiOperation.id.desc())).all()
        op = next((o for o in ops if str((((o.request or {}).get('tool_input') or {}).get('design_ref') or {})
                                          .get('version_id')) == version), None)
        if op is None:
            return self._revisions
        card = (op.result or {}).get('cad_result') or {}
        saved = _uuid(card.get('version_id'))
        if op.kind == 'model_create':
            rev = db.get(ModelRevision, saved) if saved and card.get('object_type') == 'part_model' else None
            if rev is not None:
                key = ((rev.checks or {}).get('design') or {}).get('definition_key') or self.row.content['root']
                self._revisions[str(key)] = rev
            return self._revisions
        nodes = db.scalars(select(NodeRun.id).where(NodeRun.run_id == op.run_id,
                                                    NodeRun.node_type == 'assembly_from_spec')).all() if op.run_id else []
        steps = db.scalars(select(AssemblyBuildStep).where(
            AssemblyBuildStep.scope.in_([build_scope(n) for n in nodes]), AssemblyBuildStep.project_id == root.project_id)
            .order_by(AssemblyBuildStep.updated_at)).all() if nodes else []
        ids = {s.revision_id for s in steps if s.revision_id}
        revs = {r.id: r for r in db.scalars(select(ModelRevision).where(ModelRevision.id.in_(ids)))} if ids else {}
        for step in steps:  # a definition's latest row last
            if step.revision_id in revs:
                self._revisions[step.definition_key] = revs[step.revision_id]
        asm = db.get(AssemblyRevision, saved) if saved and card.get('object_type') == 'assembly' else None
        if asm is not None:
            try:
                subs = {_uuid(s['assembly_revision_id']) for s in subassembly_revisions(db, asm.id)} - {None}
            except AppError:  # a tree over its bounds: the top level's relations only
                subs = set()
            tree = {asm.id: asm, **({r.id: r for r in db.scalars(select(AssemblyRevision).where(
                AssemblyRevision.id.in_(subs)))} if subs else {})}
            for mate in db.scalars(select(AssemblyMate).where(AssemblyMate.revision_id.in_(list(tree)))
                                   .order_by(AssemblyMate.position)).all():
                relation = (mate.meta or {}).get('spec_key')
                if relation and not mate.suppressed:
                    self._mates.setdefault(str(relation), (mate, tree[mate.revision_id]))
        return self._revisions


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None
