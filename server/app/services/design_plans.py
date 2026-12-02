"""Immutable design authority and exact-question responses for the main Agent."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..ai import retry as call_retry
from ..ai.design_contracts import (DesignChoiceIn, DesignDecision, DesignPlanContent, DesignQuestion, DesignRef,
                                   PlannerContent)
from ..ai.tool_registry import DESIGN_PAGE_CHARS
from ..errors import AppError, conflict
from ..models import AiDesignChoice, AiDesignPlanVersion, AiMessage, AiOperation, User
from ..policy import is_turbo
from ..security import project_access
from .assistant_tool_inputs import ResolvedDesignPlan
from .feature_flags import guard_surface

STATE = 'design_plan_state'
TOOLS = ('assembly_create', 'spec_extract', 'modeling', 'assembly_from_spec')
PART_TOOLS = ('model_create', 'spec_extract', 'modeling')
MAX_PLAN_BYTES = 400_000
#: Earlier human requests a revised design carries in its source snapshot (their quotes stay valid constraints).
MAX_LINEAGE = 16
#: Ancestors followed through ``parent_version_id`` (choices within a request and revisions across requests).
MAX_ANCESTORS = 256


def digest(value: Any) -> str:
    """Exact canonical JSON, without rounding away any authored numeric value."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def reference(row: AiDesignPlanVersion) -> DesignRef:
    return DesignRef(plan_id=row.plan_id, version_id=row.id, version=row.version, sha256=row.sha256)


def question_set_id(row: AiDesignPlanVersion) -> str:
    return str(uuid.uuid5(row.id, 'design-questions'))


def _state(root: AiOperation) -> dict:
    return (root.result or {}).get(STATE) or {}


def _set_state(root: AiOperation, **values: Any) -> None:
    root.result = {**(root.result or {}), STATE: {**_state(root), **values}}


def _root(db: Session, op: AiOperation) -> AiOperation:
    from .orchestrator import root_of
    root = db.get(AiOperation, root_of(op), populate_existing=True)
    if root is None or root.conversation_id != op.conversation_id or root.user_id != op.user_id:
        raise conflict('design_scope_mismatch', 'the design root does not belong to this operation')
    return root


def _superseded(db: Session, root: AiOperation) -> bool:
    """A newer human root invalidates an unresolved choice even if SKIP LOCKED missed its row."""
    state = _state(root)
    if not (state.get('waiting_operation_id') or state.get('pending_choice_id')):
        return False
    original = db.get(AiMessage, root.message_id)
    if original is None:
        return True
    later = select(AiOperation.id).join(AiMessage, AiOperation.message_id == AiMessage.id).where(
        AiOperation.conversation_id == root.conversation_id,
        AiMessage.role == 'user', AiMessage.kind == 'request', AiMessage.seq > original.seq,
        or_(AiOperation.request['root_op_id'].astext.is_(None),
            AiOperation.request['root_op_id'].astext != str(root.id)),
    ).limit(1)
    return db.scalar(later) is not None


def _live(db: Session, user: User, root: AiOperation) -> None:
    from . import assistant as asst, orchestrator
    from .lifecycle import require_active
    _, conv, _ = asst.load_operation(db, user, root.id)
    project_access(db, user, root.project_id, 'design')
    require_active(db, root.project_id, what='using a design plan')
    asst.require_open(conv)
    orchestrator.require_enabled(root)
    if orchestrator.task_stopped(db, root) or _state(root).get('closed') or _superseded(db, root):
        raise conflict('design_plan_cancelled', 'this design request was cancelled or superseded')
    if (root.request or {}).get('read_only'):
        raise conflict('design_not_authorized', 'a read-only request cannot authorize a design')


def _row(db: Session, ref: DesignRef) -> AiDesignPlanVersion:
    row = db.get(AiDesignPlanVersion, ref.version_id)
    if row is None or row.plan_id != ref.plan_id or row.version != ref.version:
        raise conflict('design_scope_mismatch', 'the exact design version does not exist in this scope')
    if row.sha256 != ref.sha256 or digest(row.content) != ref.sha256 or digest(row.source_snapshot) != row.source_sha256:
        raise conflict('design_hash_mismatch', 'the design or source digest does not match the immutable reference')
    return row


def resolve_authorized_design(db: Session, user: User, design_ref: DesignRef | dict, *, conversation_id: uuid.UUID,
                              root_operation_id: uuid.UUID, tool_kind: str) -> ResolvedDesignPlan:
    from . import assistant as asst
    try:
        ref = design_ref if isinstance(design_ref, DesignRef) else DesignRef.model_validate(design_ref)
    except (ValidationError, TypeError) as exc:
        raise conflict('design_scope_mismatch', 'the design reference is invalid') from exc
    root, _, _ = asst.load_operation(db, user, root_operation_id)
    _live(db, user, root)
    row = _row(db, ref)
    if (root.conversation_id != conversation_id or row.conversation_id != conversation_id or
            row.root_operation_id != root.id or row.project_id != root.project_id or row.user_id != user.id):
        raise conflict('design_scope_mismatch', 'the design belongs to a different owner, project or human root')
    state = _state(root)
    if state.get('current_ref') != ref.model_dump(mode='json'):
        raise conflict('design_stale', 'this design was superseded; an execution cannot rebase to latest implicitly')
    if (state.get('waiting_operation_id') or state.get('pending_choice_id') or
            tool_kind not in row.authorization.get('tools', []) or not row.authorization.get('delegated')):
        raise conflict('design_not_authorized', 'this exact design still requires a bound user choice')
    snapshot = row.source_snapshot
    if (snapshot.get('text') != str((root.request or {}).get('text') or '') or
            snapshot.get('operation_id') != str(root.id) or snapshot.get('message_id') != str(root.message_id)):
        raise conflict('design_hash_mismatch', 'the immutable original human source no longer matches its root')
    return ResolvedDesignPlan(ref=ref, content=DesignPlanContent.model_validate(row.content),
        source_snapshot=copy.deepcopy(snapshot), source_sha256=row.source_sha256,
        authorization=copy.deepcopy(row.authorization))


def selected_ref(db: Session, user: User, turn: AiOperation, *, tool_kind: str) -> DesignRef | None:
    root = _root(db, turn)
    current = _state(root).get('current_ref')
    if not current:
        return None
    return resolve_authorized_design(db, user, current, conversation_id=turn.conversation_id,
                                     root_operation_id=root.id, tool_kind=tool_kind).ref


def current_version(db: Session, conversation_id: uuid.UUID) -> AiDesignPlanVersion | None:
    """The conversation's current design: its newest version (rows are append-only; each supersedes the earlier)."""
    return db.scalar(select(AiDesignPlanVersion).where(AiDesignPlanVersion.conversation_id == conversation_id)
                     .order_by(AiDesignPlanVersion.created_at.desc(), AiDesignPlanVersion.version.desc()).limit(1))


def lineage(db: Session, version_id: uuid.UUID) -> list[AiDesignPlanVersion]:
    """This version and its ancestors, newest first: bound choices of one request, then earlier revised requests."""
    rows: list[AiDesignPlanVersion] = []
    row = db.get(AiDesignPlanVersion, version_id)
    while row is not None and len(rows) < MAX_ANCESTORS and all(row.id != seen.id for seen in rows):
        rows.append(row)
        row = db.get(AiDesignPlanVersion, row.parent_version_id) if row.parent_version_id else None
    return rows


def transport(content: dict) -> dict:
    """Canonical content in the ``plan_design`` argument form: part requirements as rows, nulls left out (authoring
    drops nulls too, so the form round-trips; discriminator defaults stay)."""
    data = DesignPlanContent.model_validate(content).model_dump(mode='json', exclude_none=True)
    data['part_requirements'] = [{'definition': key, 'requirements': requirements}
                                 for key, requirements in data.get('part_requirements', {}).items()]
    return data


def _pages(text: str, size: int) -> list[tuple[int, int]]:
    """Lossless fixed page bounds whose JSON-escaped form fits ``size`` (pages can be read in parallel)."""
    bounds, start = [], 0
    while start < len(text) or not bounds:
        end = min(len(text), start + size)
        while end - start > 1 and len(json.dumps(text[start:end], ensure_ascii=False)) > size:
            end = start + max(1, (end - start) * 9 // 10)
        bounds.append((start, end))
        start = end
    return bounds


def _design_text(row: AiDesignPlanVersion) -> str:
    return json.dumps(transport(row.content), ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def read(db: Session, user: User, turn: AiOperation, *, version_id: uuid.UUID | None, page: int) -> dict:
    """One page of a design of this conversation (default: its current design), exactly as plan_design takes it."""
    row = db.get(AiDesignPlanVersion, version_id) if version_id else current_version(db, turn.conversation_id)
    if (row is None or row.conversation_id != turn.conversation_id or row.user_id != user.id
            or row.project_id != turn.project_id):
        raise AppError(404, 'design_plan_not_found', 'no such design in this conversation')
    row = _row(db, reference(row))
    text = _design_text(row)
    bounds = _pages(text, DESIGN_PAGE_CHARS)
    if page > len(bounds):
        raise AppError(422, 'invalid_design_page', f'the design has {len(bounds)} pages', {'pages': len(bounds)})
    start, end = bounds[page - 1]
    current = current_version(db, turn.conversation_id)
    return {'design_ref': reference(row).model_dump(mode='json'), 'title': row.content['title'],
            'current': current is not None and current.id == row.id, 'page': page, 'pages': len(bounds),
            'total_chars': len(text), 'content_json': text[start:end]}


def brief(row: AiDesignPlanVersion) -> dict:
    """The compact ``<work>`` view of a saved design: identity, structure counts and its named parameters."""
    data = row.content
    root = next(d for d in data['definitions'] if d['key'] == data['root'])
    return {'ref': reference(row).model_dump(mode='json'), 'title': data['title'], 'root_kind': root['kind'],
            'definitions': len(data['definitions']), 'instances': len(data['instances']),
            'relations': len(data.get('relations') or []), 'hard_constraints': len(data.get('hard_constraints') or []),
            'parameters': [{'index': n, **{k: p.get(k) for k in ('key', 'value', 'unit') if p.get(k) is not None}}
                           for n, p in enumerate((data.get('parameters') or [])[:24]) if isinstance(p, dict)],
            'authored_by': (row.provenance or {}).get('authored_by') or 'planner',
            'status': 'adopted' if (row.authorization or {}).get('delegated') else 'awaiting_choice',
            'pages': len(_pages(_design_text(row), DESIGN_PAGE_CHARS))}


def _value(content: dict, path: list[str | int]) -> Any:
    current: Any = content
    try:
        for key in path:
            if isinstance(current, list) and (type(key) is not int or key < 0):
                raise KeyError(key)
            current = current[key]
    except (KeyError, IndexError, TypeError) as exc:
        raise AppError(422, 'design_answer_invalid', 'a design field no longer resolves') from exc
    return current


_MISSING = object()


def _at(container: Any, key: Any) -> Any:
    if isinstance(container, dict) and isinstance(key, str):
        return container.get(key, _MISSING)
    if isinstance(container, list) and type(key) is int and 0 <= key < len(container):
        return container[key]
    return _MISSING


def _apply(data: dict, op: Any, path: Any, value: Any, has_value: bool) -> str | None:
    """One RFC 6902 operation in place; the reason it does not apply, or None."""
    if op not in ('replace', 'add', 'remove') or not isinstance(path, list) or not path:
        return 'op must be replace, add or remove with a non-empty path'
    if op != 'remove' and not has_value:
        return f'{op} needs a value'
    *head, last = path
    parent: Any = data
    for depth, key in enumerate(head):
        parent = _at(parent, key)
        if parent is _MISSING:
            return f'{head[:depth + 1]} does not exist'
    if op == 'add' and isinstance(parent, list) and (last == '-' or type(last) is int and 0 <= last <= len(parent)):
        parent.insert(len(parent) if last == '-' else last, value)
    elif op == 'add' and isinstance(parent, dict) and isinstance(last, str):
        parent[last] = value
    elif op == 'add':
        return 'add needs an object member, an array index up to its length or "-"'
    elif _at(parent, last) is _MISSING:
        return f'{path} does not exist'
    elif op == 'remove':
        del parent[last]
    else:
        parent[last] = value
    return None


def patched(content: dict, patch: list[dict]) -> dict:
    """``patch`` applied in order to a copy of a saved design's exact canonical content: RFC 6902 ``replace`` / ``add``
    / ``remove`` on ``field_path`` addressing (object keys, ``part_requirements`` by definition key, array indexes;
    ``add`` at index ``"-"`` appends). A failing operation refuses the whole patch with its index."""
    data = copy.deepcopy(content)
    for index, item in enumerate(patch):
        item = item if isinstance(item, dict) else {}
        problem = _apply(data, item.get('op'), item.get('path'), copy.deepcopy(item.get('value')), 'value' in item)
        if problem:
            raise AppError(422, 'invalid_design_plan', f'patch[{index}] does not apply: {problem}; nothing was saved',
                           {'op': index, 'path': item.get('path'), 'problem': problem})
    return data


# The latest complete design a main-agent turn submitted that was rejected (validation or scope), per turn: the next
# plan_design of that turn may correct it with a patch instead of sending the whole design again. A whole design is
# 10–40k output tokens (minutes per call on a slow gateway), and models resending it dropped part definitions
# (production 2026-11-17). Process-local: a turn runs its tools in one worker process; a turn resumed elsewhere finds
# nothing and is told to submit the complete design. Bounded; never persisted or shown.
_REJECTED_MAX = 32
_rejected: dict[uuid.UUID, dict] = {}
_rejected_lock = threading.Lock()


def _keyed_parts(design: dict) -> dict:
    """The design with transport ``part_requirements`` rows as the canonical definition-keyed map (which authoring
    accepts as well), so a correction addresses a part like every field_path does: ["part_requirements","D-02",0,…].
    Malformed or duplicate rows are left as they are for validation to refuse."""
    rows = design.get('part_requirements')
    if not isinstance(rows, list):
        return design
    mapped: dict[str, Any] = {}
    for row in rows:
        if not (isinstance(row, dict) and isinstance(row.get('definition'), str)) or row['definition'] in mapped:
            return design
        mapped[row['definition']] = row.get('requirements')
    return {**design, 'part_requirements': mapped}


def remember_rejected(turn_id: uuid.UUID, design: Any) -> None:
    if not isinstance(design, dict):
        return
    with _rejected_lock:
        _rejected.pop(turn_id, None)
        _rejected[turn_id] = copy.deepcopy(_keyed_parts(design))
        while len(_rejected) > _REJECTED_MAX:
            _rejected.pop(next(iter(_rejected)))


def rejected_design(turn_id: uuid.UUID) -> dict | None:
    with _rejected_lock:
        design = _rejected.get(turn_id)
        return copy.deepcopy(design) if design is not None else None


def forget_rejected(turn_id: uuid.UUID) -> None:
    with _rejected_lock:
        _rejected.pop(turn_id, None)


def patched_rejected(turn_id: uuid.UUID, patch: list[dict]) -> dict:
    """``patch`` applied to the design this turn submitted last and the server rejected (same addressing as
    :func:`patched`, on the design as submitted). Refused when the turn has none."""
    base = rejected_design(turn_id)
    if base is None:
        raise AppError(422, 'invalid_design_plan', 'a patch without revise_version_id corrects the design this turn '
                       'submitted and the server rejected, and there is none; submit the complete design')
    return patched(base, patch)


def _questions(content: DesignPlanContent) -> None:
    from .design_params import server_written
    data = content.model_dump(mode='json')
    seen, ids = set(), set()
    forbidden = {'id', 'key', 'kind', 'definition', 'parent', 'ref', 'source', 'evidence', 'origin', 'fact_ids'}
    for q in content.questions:
        details = {'question_key': q.key, 'field_path': q.field_path, 'input_kind': q.input_kind}
        parameter = len(q.field_path) == 3 and q.field_path[0] == 'parameters' and q.field_path[2] == 'value'
        if q.key in seen or q.id in ids or not parameter and q.field_path[0] not in {
                'definitions', 'instances', 'relations', 'facts', 'interfaces', 'part_requirements'}:
            raise AppError(422, 'invalid_design_plan', 'design questions must uniquely address actual design parameters', details)
        seen.add(q.key)
        ids.add(q.id)
        if any(key in forbidden for key in q.field_path if isinstance(key, str)):
            raise AppError(422, 'invalid_design_plan', 'a question cannot edit graph identity or evidence', details)
        value = _value(data, q.field_path)
        reason = server_written(data, q.field_path)
        if reason:
            raise AppError(422, 'invalid_design_plan', f'a question cannot edit a server-derived field: {reason}', details)
        _check_value(q, value)
        for option in q.options:
            _check_value(q, option.value)
        if q.recommended and q.recommended.kind == 'value':
            _check_value(q, q.recommended.value)


def _check_value(question: DesignQuestion, value: Any) -> None:
    valid = {'string': isinstance(value, str), 'number': type(value) in (int, float) and math.isfinite(value),
             'boolean': type(value) is bool}[question.input_kind]
    if not valid or isinstance(value, str) and len(value) > 1000:
        raise AppError(422, 'design_answer_invalid', 'the answer has the wrong scalar type or is too long',
            {'question_key': question.key, 'field_path': question.field_path, 'input_kind': question.input_kind,
             'actual_type': type(value).__name__})
    if question.input_kind == 'number' and ((question.minimum is not None and value < question.minimum) or
                                            (question.maximum is not None and value > question.maximum)):
        raise AppError(422, 'design_answer_invalid', 'the answer is outside this question\'s bounds',
            {'question_key': question.key, 'field_path': question.field_path,
             'minimum': question.minimum, 'maximum': question.maximum})


def validate_planner_content(content: DesignPlanContent, source: dict[str, Any]) -> DesignPlanContent:
    """Validate executable geometry and its editable fields inside the same bounded planner repair loop. The save gate
    of the surface flag runs here first, so an S1 construct written while it is off is a problem to repair, not the
    end of the design (:func:`_adopt` keeps the gate for every other path)."""
    from .design_spec import prepare_plan_content

    guard_surface(None, [req for reqs in content.part_requirements.values() for req in reqs])
    plan = prepare_plan_content(content, source)
    _questions(plan)
    return plan


def receipt(db: Session, choice: AiDesignChoice) -> dict:
    saved = db.scalar(select(AiDesignPlanVersion).where(AiDesignPlanVersion.choice_id == choice.id))
    body = choice.request
    return {'client_request_id': str(choice.client_request_id), 'question_set_id': body['question_set_id'],
            'answered_design_ref': body['design_ref'], 'design_ref': reference(saved).model_dump(mode='json') if saved else None,
            'action': body['action'], 'resume_operation_id': str(choice.resume_operation_id)}


#: Parameter rows a summary lists (task 11-27-ux-first-minutes, design §7.1); the rest are counted as hidden.
SUMMARY_PARAMETERS = 8
#: Summary keys only the person's surfaces read (planned part rows, the adopted-mode form, the parameter panel), kept
#: out of the main agent's ``<work>`` with each question's ``current`` (:func:`work_view`).
_SCREEN_KEYS = ('definitions', 'parameters', 'parameters_hidden', 'question_set_id')
#: A parameter's static covering check, best first: the worst of its bound fields' wins.
_CHECKS = ('requirement', 'mate', 'not_checked')


def _counts(data: dict) -> dict[str, int]:
    """Occurrences of each definition under the root, flat: every pattern copy and mirrored module, a definition inside
    a sub-assembly used twice counted twice (as ``design_spec._checked_plan``'s quantities); the root counts once."""
    from .design_spec import expand_patterns
    try:
        view = expand_patterns(data)
    except (AppError, ArithmeticError, LookupError, TypeError, ValueError):  # a stored plan expands; never fail on it
        view = data
    children: dict[str, list[str]] = {}
    for item in view.get('instances') or []:
        children.setdefault(item['parent'], []).append(item['definition'])
    counts = {data['root']: 1}

    def visit(key: str, depth: int) -> None:
        for child in children.get(key, []) if depth <= 12 else []:
            counts[child] = counts.get(child, 0) + 1
            visit(child, depth + 1)

    visit(data['root'], 0)
    return counts


def _covering(path: list) -> str:
    """The static covering check of one bound field (design §6.4): a part requirement's is its part's requirement
    check, a relation's own value its mate residual; an explicit placement or anything else has none."""
    if path[0] == 'part_requirements':
        return 'requirement'
    return 'mate' if path[0] == 'relations' and len(path) > 2 and path[2] == 'params' else 'not_checked'


def driven_fields(data: dict) -> dict[str, list[list]]:
    """Each parameter key's bound field paths: the bindings whose ``expr`` names it (``design_params.names``, each
    expression parsed once; one that does not parse names nothing). A parameter missing here drives nothing."""
    from .design_params import ExpressionError, names
    out: dict[str, list[list]] = {}
    for binding in data.get('bindings') or []:
        try:
            keys = names(binding['expr'])
        except ExpressionError:
            continue
        for key in keys:
            out.setdefault(key, []).append(binding['field_path'])
    return out


def _parameters(data: dict) -> tuple[list[dict], dict]:
    """The parameters a person may edit: each driving at least one binding, in plan order with the plan's ``index``,
    at most :data:`SUMMARY_PARAMETERS`; and the hidden ones (``count``: those driving nothing and those past the limit;
    ``idle``: the labels of those driving nothing)."""
    driven = driven_fields(data)
    rows, idle = [], []
    for index, parameter in enumerate(data.get('parameters') or []):
        paths = driven.get(parameter['key']) or []
        if not paths:
            idle.append(parameter['label'])
            continue
        rows.append({'index': index, **{k: parameter.get(k) for k in ('key', 'label', 'value', 'unit', 'min', 'max')},
                     'drives': len(paths), 'moves_parts': any(path[0] in ('instances', 'relations') for path in paths),
                     'check': max((_covering(path) for path in paths), key=_CHECKS.index)})
    hidden = len(idle) + max(0, len(rows) - SUMMARY_PARAMETERS)
    return rows[:SUMMARY_PARAMETERS], {'count': hidden, 'idle': idle[:SUMMARY_PARAMETERS]}


def _current(data: dict, path: list) -> Any:
    try:
        return _value(data, path)
    except AppError:
        return None


def summary(db: Session, row: AiDesignPlanVersion, *, waiting: bool = False, closed: bool = False,
            response: AiDesignChoice | None = None) -> dict:
    """The design's projection on its root's and turn's results. ``definitions`` (each with its flat instance
    ``count``), ``parameters`` / ``parameters_hidden``, each question's ``current`` value (read before its
    ``field_path`` is dropped) and ``question_set_id`` (what typed ``design_answers`` to its questions name) serve the
    person's surfaces only (task 11-27-ux-first-minutes, design §4.2, §6.2, §6.3, §7.1)."""
    data = row.content
    root = next(definition for definition in data['definitions'] if definition['key'] == data['root'])
    counts = _counts(data)
    parameters, hidden = _parameters(data)
    return {'ref': reference(row).model_dump(mode='json'), 'title': data['title'], 'summary': data.get('summary') or '',
        'root_kind': root['kind'], 'root_name': root['name'],
        'status': 'superseded' if closed else 'awaiting_choice' if waiting else 'adopted',
        'structure': {'root': data['root'], 'definitions': len(data['definitions']),
            'part_definitions': sum(d['kind'] != 'assembly' for d in data['definitions']),
            'assembly_definitions': sum(d['kind'] == 'assembly' for d in data['definitions']),
            'instances': len(data['instances'])},
        'decisions': data.get('decisions') or [],
        'questions': [{**{k: v for k, v in q.items() if k != 'field_path'}, 'current': _current(data, q['field_path'])}
                      for q in data.get('questions') or []],
        'definitions': [{'key': d['key'], 'name': d.get('name') or '', 'kind': d['kind'], 'count': counts.get(d['key'], 0)}
                        for d in data['definitions']],
        'parameters': parameters, 'parameters_hidden': hidden, 'question_set_id': question_set_id(row),
        'last_response': receipt(db, response) if response else None}


def work_view(projection: Any) -> Any:
    """A design summary as the main agent's ``<work>`` prints it ("Saved design plan"): without the person-only keys
    of :func:`summary` (:data:`_SCREEN_KEYS`, each question's ``current``)."""
    if not isinstance(projection, dict):
        return projection
    out = {k: v for k, v in projection.items() if k not in _SCREEN_KEYS}
    if isinstance(out.get('questions'), list):
        out['questions'] = [{k: v for k, v in q.items() if k != 'current'} if isinstance(q, dict) else q
                            for q in out['questions']]
    return out


def question(row: AiDesignPlanVersion) -> dict:
    return {'kind': 'design_choice', 'design_ref': reference(row).model_dump(mode='json'),
        'question_set_id': question_set_id(row), 'title': row.content['title'],
        'description': row.content.get('summary') or '',
        'questions': [{k: v for k, v in q.items() if k != 'field_path'} for q in row.content.get('questions') or []],
        'can_answer': True, 'allowed_actions': ['customize', 'delegate_remaining', 'accept_recommended'], 'last_response': None}


def project_operation(db: Session, op: AiOperation, result: Any) -> tuple[Any, Any]:
    """Read-only recovery of current permission and async response receipts."""
    q = copy.deepcopy(op.question)
    if not isinstance(result, dict) or not isinstance(result.get('design_plan'), dict):
        return result, q
    result = copy.deepcopy(result)
    root = _root(db, op)
    state = _state(root)
    response_id = (result.get('design_plan') or {}).get('response_id')
    response = db.get(AiDesignChoice, uuid.UUID(response_id)) if response_id else None
    if response:
        result['design_plan']['last_response'] = receipt(db, response)
    result['design_plan'].pop('response_id', None)
    result.pop(STATE, None)
    superseded = state.get('closed') or root.status == 'cancelled' or _superseded(db, root)
    if superseded:
        result['design_plan']['status'] = 'superseded'
    if isinstance(q, dict) and q.get('kind') == 'design_choice':
        can_answer = (op.status == 'waiting_input' and state.get('waiting_operation_id') == str(op.id)
                      and not state.get('pending_choice_id') and not superseded)
        if can_answer:
            try:
                _live(db, db.get(User, op.user_id), root)
            except AppError:
                can_answer = False
        q.update(can_answer=can_answer, allowed_actions=q['allowed_actions'] if can_answer else [])
    return result, q


def _snapshot(root: AiOperation, prior: AiDesignPlanVersion | None, choice: AiDesignChoice | None,
              revised: AiDesignPlanVersion | None = None, continued: list[dict] | None = None) -> dict:
    """The immutable human source of a new version. A revision keeps the revised design's requests as ``lineage``
    (oldest first; their words stay quotable) and its typed records as ``carried``: they hold unless this request
    states the same field again (``design_spec.carried_records``). A request that continues earlier requests
    (:func:`continued_sources`) keeps their words as ``continued``: this request's own older words (quotable and
    covered); a later revision's lineage keeps them too. A new root starts its ``parameter_overrides`` from the typed
    ``design_answers`` its send froze (task 11-27-ux-first-minutes, design §6.2): each version of it must hold them."""
    from .design_spec import carried_records, effective_parameter_overrides

    req = root.request or {}
    data = copy.deepcopy(prior.source_snapshot if prior else {
        'operation_id': str(root.id), 'message_id': str(root.message_id), 'text': str(req.get('text') or ''),
        'materials': req.get('materials') or [], 'constraints': req.get('constraints') or [],
        'parameter_overrides': (req.get('design_answers') or {}).get('overrides') or [], 'user_responses': []})
    if continued and prior is None:
        data['continued'] = copy.deepcopy(continued)
    if revised is not None and prior is None:
        old = revised.source_snapshot
        keys = ('operation_id', 'message_id', 'text', 'constraints', 'user_responses', *(('continued',) if old.get('continued') else ()))
        data['lineage'] = [*copy.deepcopy(old.get('lineage') or []), {key: copy.deepcopy(old.get(key)) for key in keys}]
        data['carried'] = copy.deepcopy(carried_records(revised.content, old))
    if choice:
        overrides = {json.dumps(v['field_path']): v for v in data['parameter_overrides']}
        overrides.update({json.dumps(v['field_path']): v for v in choice.parameter_overrides})
        data['parameter_overrides'] = list(overrides.values())
        data['user_responses'].append({'choice_id': str(choice.id), 'client_request_id': str(choice.client_request_id),
            'action': choice.request['action'], 'text': choice.request.get('free_text') or '',
            'answers': choice.request.get('answers') or []})
        if prior:
            data['parameter_overrides'] = effective_parameter_overrides(prior.content, data)
    return data


def _response_turn(db: Session, turn: AiOperation, choice: AiDesignChoice) -> bool:
    """Only the persisted continuation and its explicit human Retry chain may consume this answer."""
    seen = set()
    current = turn
    while current.id not in seen and len(seen) < 64:
        seen.add(current.id)
        if current.id == choice.resume_operation_id:
            return True
        if current.retry_of is None:
            return False
        previous = db.get(AiOperation, current.retry_of)
        if previous is None or previous.conversation_id != turn.conversation_id or previous.user_id != turn.user_id:
            return False
        current = previous
    return False


@dataclass
class _Draft:
    """What a new version starts from, captured under the live checks before any long work (no locks held)."""

    root_id: uuid.UUID
    turn_id: uuid.UUID
    prior: AiDesignPlanVersion | None  # this request's current version (a bound response revises it)
    choice: AiDesignChoice | None
    revised: AiDesignPlanVersion | None  # the conversation's design a new human request revises
    source: dict

    @property
    def base(self) -> AiDesignPlanVersion | None:
        return self.prior or self.revised


def _revised(db: Session, root: AiOperation, version_id: uuid.UUID) -> AiDesignPlanVersion:
    """A new human request may revise only its conversation's current design: same owner and project, exact digests,
    adopted (not awaiting a choice) by a request that was neither cancelled nor closed."""
    return revisable(db, root.conversation_id, root.user_id, root.project_id, version_id)


def revisable(db: Session, conversation_id: uuid.UUID, user_id: uuid.UUID, project_id: uuid.UUID,
              version_id: uuid.UUID) -> AiDesignPlanVersion:
    """:func:`_revised`'s checks without a root yet: a send's typed ``design_answers`` pass them before any write (task
    11-27-ux-first-minutes, design §6.2; ``services/design_answers.py``)."""
    current = current_version(db, conversation_id)
    if current is None or current.id != version_id:
        raise conflict('design_stale', "only the conversation's current design can be revised",
                       current_version_id=str(current.id) if current else None)
    if current.user_id != user_id or current.project_id != project_id:
        raise conflict('design_scope_mismatch', 'the current design belongs to another owner or project')
    row = _row(db, reference(current))
    if not (row.authorization or {}).get('delegated'):
        raise conflict('design_not_authorized', 'the current design still awaits a bound user choice and was never '
                       'adopted; author a new design instead of revising it')
    origin = db.get(AiOperation, row.root_operation_id, populate_existing=True)
    if origin is None or origin.status == 'cancelled' or _state(origin).get('closed'):
        raise conflict('design_stale', 'the current design belongs to a cancelled or closed request; author a new design '
                       'instead of revising it')
    if len(row.source_snapshot.get('lineage') or []) >= MAX_LINEAGE:
        raise AppError(422, 'context_over_budget', 'this design was revised too often; start a new design request')
    return row


#: Not this tool's path (a targeted or referenced request, a completion wake), never a permission refusal: a person
#: without the right is refused earlier with ``forbidden`` / ``not_found`` (``project_access``).
PATH_UNSUPPORTED = 'design_path_unsupported'
#: The tool that changes each kind of exact saved target in place.
_EDIT_TOOL = {'part_revision': 'modify_model', 'cad_selection': 'modify_model', 'assembly_revision': 'modify_assembly'}


def _unplanned(request: dict) -> AppError:
    """A request that names a saved object or a source is not a new concept: it keeps the path of what it names (the
    edit tool of an exact revision, the extraction path of a referenced source), which the refusal names."""
    target = request.get('target') if isinstance(request.get('target'), dict) else {}
    tool = _EDIT_TOOL.get(str(target.get('kind')))
    if tool:
        label = ' '.join(str(v) for v in (target.get('title'), target.get('version_label')) if v) or 'the selected revision'
        return conflict(PATH_UNSUPPORTED, f'this request changes the exact saved revision {label}: call {tool} with '
                        f"revision_id {target.get('object_id')} and the person's own words as the change; it keeps "
                        'everything the person did not ask to change. plan_design only authors new designs',
                        tool=tool, revision_id=str(target.get('object_id')))
    return conflict(PATH_UNSUPPORTED, 'a request with a target or referenced sources keeps its existing path (the '
                    'targeted part, or the extraction / reconstruction of the referenced sources); plan_design only '
                    'authors new designs from the request alone')


def plannable(request: dict) -> bool:
    """Whether a human request may be the root of a new design (``_begin``; ``create_assembly``'s pre-child refusal
    names ``plan_design`` only then). RC-01 (D1): a reference or target the request's scope bound exactly (scope.bind)
    is a source.existing of this design, not a source of another path; any other reference or target, or materials
    keep their own path."""
    bound = {str(b.get(k)) for b in ((request.get('scope') or {}).get('reuse') or [])
             if isinstance(b, dict) and b.get('binding') == 'exact' for k in ('revision_id', 'part_id')}
    sources = [*([request['target']] if request.get('target') else []), *(request.get('references') or [])]
    return not (request.get('materials') or any(not isinstance(r, dict) or str(r.get('object_id')) not in bound
                                                for r in sources))


def _continued_entry(db: Session, root: AiOperation, operation_id: Any) -> dict:
    """One continued request as a design source records it: its ids and its frozen request's text and constraints."""
    try:
        op = db.get(AiOperation, uuid.UUID(str(operation_id)))
    except ValueError:
        op = None
    if (op is None or op.conversation_id != root.conversation_id or op.user_id != root.user_id
            or op.project_id != root.project_id):
        raise AppError(404, 'source_operation_unavailable', 'a continued request of this design is no longer available')
    req = op.request or {}
    return {'operation_id': str(op.id), 'message_id': str(op.message_id), 'text': str(req.get('text') or ''),
            'constraints': copy.deepcopy(req.get('constraints') or [])}


def request_at(db: Session, user: User, root: AiOperation, seq: int) -> AiOperation:
    """The root operation of request ``#seq`` (a '#n user' line): an earlier request this person sent in ``root``'s
    conversation and project. 404 ``source_operation_unavailable`` or 409 ``source_operation_not_prior`` otherwise
    (nothing written). Shared by ``plan_design`` (:func:`continued_sources`) and ``create_assembly`` (a request with no
    operation of its own to continue, e.g. one refused before any child: task 11-26-ai-assembly-p0)."""
    from .orchestrator import root_of

    message = db.scalar(select(AiMessage).where(AiMessage.conversation_id == root.conversation_id, AiMessage.seq == seq))
    origin = db.get(AiOperation, message.operation_id) if message is not None and message.operation_id else None
    if (message is None or message.role != 'user' or message.kind != 'request' or origin is None
            or origin.message_id != message.id or root_of(origin) != origin.id or origin.conversation_id != root.conversation_id
            or origin.user_id != user.id or origin.project_id != root.project_id):
        raise AppError(404, 'source_operation_unavailable', f'#{seq} is not a request the person sent in this conversation: '
                       "source_message_seq names the #n of the person's own earlier request (a '#n user' line)")
    current = db.get(AiMessage, root.message_id)
    if origin.id == root.id or current is None or message.seq >= current.seq:
        raise conflict('source_operation_not_prior', f'#{seq} is not earlier than this request: source_message_seq names '
                       'the earlier request this message answers')
    return origin


def _request_seq(db: Session, root: AiOperation, operation_id: Any) -> int:
    """The #n of the request whose root operation is ``operation_id`` (404 ``source_operation_unavailable`` without one
    in ``root``'s conversation); :func:`request_at` then checks it as any #n."""
    try:
        op = db.get(AiOperation, uuid.UUID(str(operation_id)))
    except ValueError:
        op = None
    message = db.get(AiMessage, op.message_id) if op is not None else None
    if message is None or message.conversation_id != root.conversation_id or message.operation_id != op.id:
        raise AppError(404, 'source_operation_unavailable', 'the failed request this recovery continues is no longer available')
    return message.seq


def continued_sources(db: Session, user: User, root: AiOperation, seq: int | None = None, *,
                      operation_id: Any = None) -> list[dict]:
    """The earlier human requests whose words this request continues (task 11-26-ai-assembly-p0 design §4.4): request
    ``#seq`` of the conversation, which this message answers, after the requests that one continued itself (oldest first,
    once each, at most ``MAX_LINEAGE``). Each entry is ``{operation_id, message_id, text, constraints}``. Refused, with
    nothing written: not an earlier request of this person in this conversation and project (:func:`request_at`), still
    active (409 ``source_operation_active``), or one with materials or a file / spec reference, which keep their own path
    (409 ``design_path_unsupported``). ``operation_id`` instead of ``seq``: the root operation of the failed request a
    follow-up recovery continues (trigger (b), ``design_validation.recovered_source``), under the same rules."""
    from . import assistant as asst

    seq = seq if seq is not None else _request_seq(db, root, operation_id)
    origin = request_at(db, user, root, seq)
    if origin.status not in asst.TERMINAL:
        raise conflict('source_operation_active', f'request #{seq} is still active; continue its own work instead')
    req = origin.request or {}
    if req.get('materials') or any(isinstance(r, dict) and r.get('kind') in ('file_version', 'engineering_spec_version')
                                   for r in [req.get('target'), *(req.get('references') or [])]):
        raise conflict(PATH_UNSUPPORTED, f'request #{seq} has materials or file / spec references, which keep their own '
                       'path (create_assembly or extract_spec with source_operation_id; create_assembly with '
                       'source_message_seq when no operation of it exists); plan_design continues text-only requests',
                       tool='create_assembly')
    chain = [*(_state(origin).get('continued') or []), {'operation_id': str(origin.id)}]
    ids = list(dict.fromkeys(str(e.get('operation_id')) for e in chain if isinstance(e, dict)))
    if len(ids) > MAX_LINEAGE:
        raise AppError(422, 'context_over_budget', 'this request continues too many earlier requests; start a new design request')
    return [_continued_entry(db, root, i) for i in ids]


def _binding(continued: list[dict]) -> list[dict]:
    """What the design state records of a request's continued sources (``_set_state(root, continued=…)``)."""
    return [{'operation_id': e['operation_id'], 'message_id': e['message_id']} for e in continued]


def _begin(db: Session, user: User, turn: AiOperation, revise_version_id: uuid.UUID | None,
           source_message_seq: int | None = None) -> _Draft | tuple[dict, dict | None]:
    """Authority before any long work. An already adopted version of this request is returned as it is. With
    ``source_message_seq`` the request continues that earlier request (:func:`continued_sources`), bound once. A
    follow-up recovery of a failed design request (or a retry of that follow-up) continues that request the same way
    without it (trigger (b), design §5.4; not for a revision, which carries its design's requests as lineage); both
    naming another request is 409 ``continued_source_mismatch``. A request with typed ``design_answers`` revises exactly
    the version it answered (R17-12, R17-15): ``revise_version_id`` defaults to it, another version or
    ``source_message_seq`` is 409 ``design_stale``."""
    from . import design_answers
    from .design_validation import recovered_source

    root = _root(db, turn)
    _live(db, user, root)
    if turn.status != 'running':
        raise conflict('turn_stopped', 'the main-agent turn is no longer running')
    root_req = root.request or {}
    if not plannable(root_req):
        raise _unplanned(root_req)
    state = _state(root)
    prior = _row(db, DesignRef.model_validate(state['current_ref'])) if state.get('current_ref') else None
    bound = state.get('continued') or None
    if prior is None and (answered := design_answers.answered_version(root_req)) is not None:
        version = ((root_req.get('design_answers') or {}).get('design_ref') or {}).get('version')
        if source_message_seq is not None:
            raise conflict('design_stale', f'this request answers design v{version} and revises it, carrying its earlier '
                           'requests as lineage: omit source_message_seq', revise_version_id=str(answered))
        if revise_version_id not in (None, answered):
            raise conflict('design_stale', f'this request answers design v{version} ({answered}): revise exactly that '
                           'version', revise_version_id=str(answered))
        revise_version_id = answered
    if revise_version_id is not None and (source_message_seq is not None or bound and prior is None):
        raise conflict('design_stale', 'a revision of the current design carries its earlier requests as lineage; '
                       'source_message_seq binds the earlier request a new design continues, never a revision')
    recovered = recovered_source(root_req) if revise_version_id is None else None
    continued = None
    if source_message_seq is not None:
        continued = continued_sources(db, user, root, source_message_seq)
        if recovered is not None and continued[-1]['operation_id'] != recovered:
            raise conflict('continued_source_mismatch', f'request #{source_message_seq} is not the failed request this '
                           'follow-up recovers, whose words it already continues: omit source_message_seq',
                           source_operation_id=recovered)
        if (bound is not None or prior is not None) and _binding(continued) != bound:
            raise conflict('design_stale', "this request's design already has its source; a later call cannot bind "
                           'another earlier request', continued=bound or [])
    elif recovered is not None and bound is None and prior is None:
        continued = continued_sources(db, user, root, operation_id=recovered)
    trigger = (turn.request or {}).get('trigger') or {}
    choice = None
    if state.get('pending_choice_id'):
        if trigger.get('type') != 'design_choice' or trigger.get('choice_id') != state['pending_choice_id']:
            raise conflict('design_stale', 'a bound design response is being processed by its own turn')
        choice = db.get(AiDesignChoice, uuid.UUID(state['pending_choice_id']))
        if choice is None or not _response_turn(db, turn, choice) or choice.root_operation_id != root.id:
            raise conflict('design_scope_mismatch', 'the response is not bound to this continuation')
    if prior and not choice:
        waiting = bool(state.get('waiting_operation_id'))
        return {**summary(db, prior, waiting=waiting), 'existing': True}, question(prior) if waiting else None
    # No prior version: only the human request turn may start a design, never a completion wake.
    if prior is None and trigger.get('type') != 'request':
        raise conflict(PATH_UNSUPPORTED, 'completion events cannot create a new design plan; continue the work already '
                       'started for this request')
    if prior is not None and revise_version_id not in (None, prior.id):
        raise conflict('design_stale', 'a bound response revises its own pending design only')
    revised = _revised(db, root, revise_version_id) if prior is None and revise_version_id else None
    if prior is None and continued is None and bound:  # a later call of a bound request keeps its binding
        continued = [_continued_entry(db, root, entry.get('operation_id')) for entry in bound]
    if continued is not None and bound is None:
        _bind(db, root, continued)
    return _Draft(root_id=root.id, turn_id=turn.id, prior=prior, choice=choice, revised=revised,
                  source=_snapshot(root, prior, choice, revised, continued if prior is None else None))


def _bind(db: Session, root: AiOperation, continued: list[dict]) -> None:
    """Record the request's continued sources once (its design state is part of the root's result; the conversation
    lock serializes the write with adoption), so a later call naming another request is refused."""
    from . import assistant as asst
    asst.lock_conversation(db, root.conversation_id)
    db.refresh(root)
    now = _state(root).get('continued') or None
    if now is not None and now != _binding(continued):
        raise conflict('design_stale', "this request's design already has its source; a later call cannot bind another "
                       'earlier request', continued=now)
    _set_state(root, continued=_binding(continued))
    db.commit()


def _guard(limits: Any) -> Callable[[], None]:
    """Stop adoption after cancellation, lease loss or the enclosing deadline. The five-second reserve blocks NEW
    requests, not an already completed reply/save within its deadline."""
    def stop() -> None:
        reason = limits.stop_reason(calls=False) if limits is not None else None
        remaining = limits.remaining_s() if limits is not None else None
        if reason is not None and (reason.kind in ('cancelled', 'lease_lost') or remaining is not None and remaining <= 0):
            raise reason.error()
    return stop


def _model(model_ref: Any) -> dict | None:
    return {k: model_ref.get(k) for k in ('config_id', 'config_version', 'provider', 'model_id')} if isinstance(model_ref, dict) else None


def _require_scope_structure(db: Session, root: AiOperation, root_kind: str) -> None:
    """CAP-01 (A01-09): every design path (planner, authored, patch, answered question) saves a root kind equal to the
    structure its request's ``scope/1`` declared (``scope.structure_problem``); 409 ``scope_mismatch`` before anything
    is saved or built. A request without a scope is not checked."""
    from . import scope as scope_svc
    if problem := scope_svc.structure_problem(scope_svc.of(db, root), root_kind):
        raise conflict('scope_mismatch', "the design breaks the request's scope; nothing was saved or built: " + problem,
                       problems=[problem])


def _root_mode(db: Session, root: AiOperation) -> str:
    """The fallback planner's server root mode from the request's declared structure (no scope: it infers)."""
    from . import scope as scope_svc
    return {'assembly': 'assembly', 'single_part': 'part'}.get((scope_svc.of(db, root) or {}).get('structure'), 'part_or_assembly')


def _adopt(db: Session, user: User, draft: _Draft, content: DesignPlanContent | None, *, waiting: bool, provenance: dict,
           stop: Callable[[], None], error: dict | None = None) -> tuple[dict, dict | None]:
    """Recheck authority under the operation/conversation locks, normalize decisions and questions, append once."""
    from . import assistant as asst, design_spec
    stop()
    turn = asst._lock_op(db, draft.turn_id)
    conv = asst.lock_conversation(db, turn.conversation_id)
    asst.require_open(conv)
    root = db.get(AiOperation, draft.root_id, populate_existing=True)
    _live(db, user, root)
    if turn.status != 'running':
        raise conflict('turn_stopped', 'the design turn was stopped before saving')
    state = _state(root)
    prior, choice, source = draft.prior, draft.choice, draft.source
    current_id = (state.get('current_ref') or {}).get('version_id')
    if current_id != (str(prior.id) if prior else None) or state.get('pending_choice_id') != (str(choice.id) if choice else None):
        # A concurrent duplicate tool call can adopt the exact first result, never mint another version.
        if current_id and not state.get('pending_choice_id'):
            saved = _row(db, DesignRef.model_validate(state['current_ref']))
            waiting = bool(state.get('waiting_operation_id'))
            return {**summary(db, saved, waiting=waiting), 'existing': True}, question(saved) if waiting else None
        raise conflict('design_stale', 'the design changed during planning')
    latest = current_version(db, root.conversation_id) if draft.revised is not None else None
    if latest is not None and latest.id != draft.revised.id:
        raise conflict('design_stale', 'the conversation design changed while this revision was prepared')
    if error is not None or content is None:
        error = error or {'code': 'invalid_design_plan', 'message': 'no valid design was returned'}
        raise AppError(422, error['code'], error['message'], error.get('details') or {})
    # Every design's requirement lists are saved here (planner, main Agent, patch, answered question).
    guard_surface(None, [req for reqs in content.part_requirements.values() for req in reqs])
    # The authoring model never gets to label its own choice as human-confirmed.
    for decision in content.decisions:
        decision.origin = 'ai_design'
    # Displayed human-origin decisions come from validated source constraints and immutable actual answers.
    decisions = {decision.key: decision for decision in content.decisions}
    for constraint in content.hard_constraints:
        key = 'user:' + constraint.id
        decisions[key] = DesignDecision(id=str(uuid.uuid5(root.id, 'decision:' + key)), key=key, label=constraint.label, value=constraint.value,
            unit=constraint.unit, reason=constraint.source_quote, origin='user_input')
    honoured = design_spec.honoured_overrides(content.model_dump(mode='json'), source)
    for override in honoured:
        key = override['key']
        old = decisions.get(key)
        decisions[key] = DesignDecision(id=old.id if old else str(uuid.uuid5(root.id, 'decision:' + key)), key=key,
            label=override.get('label') or (old.label if old else key), value=override['value'], unit=override.get('unit'),
            reason='Explicit user choice', origin='user_choice')
    content.decisions = list(decisions.values())
    if choice and choice.request['action'] == 'customize' and prior:
        # A partial edit cannot erase an unanswered required choice. Actual prior answers remain frozen overrides.
        answered = {v['key'] for v in honoured}
        old_plan = DesignPlanContent.model_validate(prior.content)
        current = content.model_dump(mode='json')
        constrained_paths = {tuple(c.field_path) for c in content.hard_constraints}
        answered.update(q.key for q in old_plan.questions if tuple(q.field_path) in constrained_paths
            and design_spec.semantic_anchor(current, q.field_path) == design_spec.semantic_anchor(prior.content, q.field_path))
        remaining = [q for q in old_plan.questions if q.required and q.key not in answered]
        if remaining:
            for q in remaining:
                if design_spec.semantic_anchor(current, q.field_path) != design_spec.semantic_anchor(prior.content, q.field_path):
                    raise AppError(422, 'design_answer_invalid', 'an unanswered required choice changed its semantic target')
            by_key = {q.key: q for q in content.questions}
            for q in remaining:
                by_key[q.key] = q.model_copy(deep=True)
            content.questions = list(by_key.values())
            waiting = True
    # Turbo never waits for a person, whoever asked to (planner reply or author): the design's own values are adopted
    # as AI decisions and its questions stay informational.
    waiting = waiting and not is_turbo(root.execution_policy)
    base = draft.base
    # A revision continues the revised plan's identity and numbering; each version still belongs to its own root.
    version = (base.version if base else 0) + 1
    plan_id = base.plan_id if base else uuid.uuid5(root.id, 'design-plan')
    for q in content.questions:
        q.id = str(uuid.uuid5(plan_id, f'{version}:{q.key}'))
    _questions(content)
    if waiting and not content.questions:
        raise AppError(422, 'invalid_design_plan', 'a customization wait needs actual design questions')
    normalized = design_spec.prepare_plan_content(content, source)
    data = normalized.model_dump(mode='json')
    if draft.revised is not None and (answers := (root.request or {}).get('design_answers')):
        # R17-15 (spec design-answers.md §3.5): a revision of the answered version changes only the sent values and what
        # their bindings drive; a carried-over value (an earlier message's) is refused, naming it. A bound choice's later
        # versions (``prior`` set, so ``draft.revised`` None) are not checked.
        from . import design_answers
        if draft.revised.id != design_answers.answered_version(root.request):
            raise conflict('design_stale', 'this request revises only the design version it answered')
        design_answers.refuse_exceeded(draft.revised.content, data, answers.get('overrides') or [],
                                       version=draft.revised.version, version_id=draft.revised.id)
    root_definition = next(definition for definition in normalized.definitions if definition.key == normalized.root)
    _require_scope_structure(db, root, root_definition.kind)
    tools = TOOLS if root_definition.kind == 'assembly' else PART_TOOLS
    if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_PLAN_BYTES:
        raise AppError(422, 'context_over_budget', 'the design plan is too large to persist or execute')
    stop()  # Final validation/normalization cannot adopt a plan after cancellation or the same enclosing deadline.
    kind = 'user_response' if choice else 'design_revision' if draft.revised is not None else 'new_design_request'
    row = AiDesignPlanVersion(id=uuid.uuid4(), plan_id=plan_id, version=version, parent_version_id=base.id if base else None,
        project_id=root.project_id, conversation_id=root.conversation_id, user_id=user.id,
        root_operation_id=root.id, authoring_operation_id=turn.id, choice_id=choice.id if choice else None,
        content=data, sha256=digest(data), source_snapshot=source, source_sha256=digest(source), provenance=provenance,
        authorization={'kind': kind, 'root_operation_id': str(root.id), 'user_id': str(user.id), 'tools': list(tools),
            'delegated': not waiting, 'choice_id': str(choice.id) if choice else None,
            **({'revises': str(draft.revised.id)} if draft.revised is not None else {})})
    db.add(row)
    db.flush()
    projection = summary(db, row, waiting=waiting, response=choice)
    if choice:
        projection['response_id'] = str(choice.id)
    _set_state(root, current_ref=reference(row).model_dump(mode='json'),
               waiting_operation_id=str(turn.id) if waiting else None, pending_choice_id=None)
    root.result = {**(root.result or {}), 'design_plan': projection}
    turn.result = {**(turn.result or {}), 'design_plan': projection}
    db.commit()
    return projection, question(row) if waiting else None


def plan(db: Session, user: User, turn: AiOperation, *, revise_version_id: uuid.UUID | None = None,
         source_message_seq: int | None = None) -> tuple[dict, dict | None]:
    """Explicit fallback: the separate planner proposes the design (bounded repairs), then the shared adoption."""
    from ..ai import design_agent
    from ..ai.providers.base import ProviderError
    from . import ai as ai_svc, assemblies, scope as scope_svc
    from .assistant_cad_tools import stop_guard
    from .design_validation import recovery_feedback
    draft = _begin(db, user, turn, revise_version_id, source_message_seq)
    if not isinstance(draft, _Draft):
        return draft
    root = db.get(AiOperation, draft.root_id)
    # Routing R2 (design §4.3, AC9): the planner is one unit ``plan:<uuid4>`` of the ROOT's frozen (``design_planning``,
    # ``planning``) chain inside the shared 300 s deadline; with the flag or takeover off, or a version-1 bundle, the
    # chain is today's one step (``bundle_model_ref(..., 'planning')``).
    from . import routing_takeover as takeover
    call_limits = None  # the planning deadline's limits, once they exist

    def alive() -> bool:
        return call_limits is None or call_limits.interrupt_reason(fresh=True) is None

    unit = takeover.Unit(takeover.chain_of((root.request or {}).get('model_snapshots'), 'design_planning', 'planning'),
                         f'plan:{uuid.uuid4()}', {'root_op_id': root.id, 'operation_id': draft.turn_id},
                         remaining=lambda: call_limits.remaining_s() if call_limits is not None else None, alive=alive)

    def select_provider():
        while True:
            try:
                return unit.provider(db)[0]
            except ProviderError as exc:  # a build refusal the trigger table names: the next step
                if unit.take_over(takeover.Failure.of_error(exc)) is None:
                    raise

    provider = select_provider()
    base = draft.base
    payload = {'source': draft.source, 'previous_plan': base.content if base else None,
               'response': draft.choice.request if draft.choice else None, 'execution_policy': root.execution_policy}
    if previous := recovery_feedback(root.request).get('items'):  # design §5.5: what the recovered attempt failed
        payload['previous_failure'] = list(previous)
    if reused := assemblies.reused_revisions(db, scope_svc.of(db, root)):
        payload['reused_revisions'] = reused
    root_mode = _root_mode(db, root)  # the declared structure, as a server instruction (never inside the payload)
    local_deadline = time.monotonic() + 300
    live_stop = stop_guard(turn, timeout_s=300)
    db.commit()
    call_ids: list[str] = []

    def record(calls: list) -> None:
        call_rows = ai_svc.record_calls(db, calls, None, ai_operation_id=draft.turn_id)
        db.flush()
        call_ids.extend(str(row.id) for row in call_rows)
        db.commit()  # Failed or cancelled planning retains its call ledger as well.

    with call_retry.deadline_scope(local_deadline, check=live_stop) as call_limits:
        stop = _guard(call_limits)
        while True:
            outcome = design_agent.run_design(provider, payload, stop=stop, root_mode=root_mode,
                                             validate=lambda content: validate_planner_content(content, draft.source))
            if not (outcome.error and outcome.raised is not None
                    and unit.take_over(takeover.Failure.of_error(outcome.raised)) is not None):
                break
            record(outcome.calls)  # the step taken over keeps its calls (chain step stamped) before the next starts
            provider = select_provider()
    record(outcome.calls)
    reply = outcome.reply
    return _adopt(db, user, draft, reply.content if reply else None, waiting=bool(reply and reply.wait_for_user), stop=stop,
                  error=outcome.error, provenance={'prompt_version': design_agent.PROMPT_VERSION, 'simulated': outcome.simulated,
                                                   'call_ids': call_ids, 'model': _model(unit.step.snapshot)})


def author(db: Session, user: User, turn: AiOperation, design: Any, *, wait_for_user: bool = False,
           revise_version_id: uuid.UUID | None = None, patch: list[dict] | None = None,
           source_message_seq: int | None = None) -> tuple[dict, dict | None]:
    """Adopt the design the main Agent wrote itself: planner transport decoding, the shared deterministic authoring
    pipeline and the same adoption as :func:`plan`; no planning call. Problems come back as compact repair feedback
    (``invalid_design_plan``) and nothing is saved, so the Agent fixes and resubmits. Instead of a complete ``design``,
    a ``patch`` revises ``revise_version_id``: :func:`patched` on its exact stored content, whose transport form then
    takes this same path. A rejected complete design is remembered for the turn (:func:`remember_rejected`); the
    tool handler applies a later patch without ``revise_version_id`` to it and passes the result here as ``design``."""
    from ..ai.design_agent import validation_details
    from ..ai.orchestrator_agent import ORCHESTRATOR_PROMPT_VERSION
    from ..ai.providers.base import ProviderError
    from ..ai.providers.schema_dialects import drop_nulls
    from . import assistant as asst
    if (design is None) == (patch is None):
        raise AppError(422, 'invalid_design_plan', 'submit exactly one of design or patch')
    if patch is not None and revise_version_id is None:
        raise AppError(422, 'invalid_design_plan', 'a patch changes a saved design: pass revise_version_id; a new design '
                       'is submitted complete')
    draft = _begin(db, user, turn, revise_version_id, source_message_seq)
    if not isinstance(draft, _Draft):
        return draft
    try:
        model_ref = asst._model_ref(turn.request or {})
    except ProviderError:
        model_ref = None
    stop = _guard(call_retry.current_limits())
    db.commit()  # Deterministic validation, including the geometry preflight, holds no locks.
    revised = patched(draft.base.content, patch) if patch is not None else None
    try:
        submitted = transport(revised) if revised is not None else design
        content = validate_planner_content(PlannerContent.model_validate(drop_nulls(submitted)), draft.source)
    except (ValidationError, ValueError, AppError) as exc:
        if patch is not None:
            again = 'the corrected patch again'
        else:
            remember_rejected(turn.id, design)
            again = ('a patch of only the corrections to this rejected design (plan_design with patch and no '
                     'revise_version_id; field_path addressing, part_requirements by definition key), or the complete '
                     'design again')
        raise AppError(422, 'invalid_design_plan', 'the authored design did not validate; fix every listed problem and '
                       f'submit {again}', validation_details(exc)) from exc
    try:
        adopted = _adopt(db, user, draft, content, waiting=wait_for_user, stop=stop,
                         provenance={'authored_by': 'main_agent', 'operation_id': str(draft.turn_id),
                                     'prompt_version': ORCHESTRATOR_PROMPT_VERSION, 'call_ids': [], 'model': _model(model_ref),
                                     'simulated': bool(isinstance(model_ref, dict) and model_ref.get('simulated'))})
    except AppError as exc:
        if patch is None and exc.code in ('invalid_design_plan', 'context_over_budget'):
            remember_rejected(turn.id, design)  # a design problem found at adoption is corrected the same way
        raise
    forget_rejected(turn.id)
    return adopted


def respond(db: Session, user: User, operation_id: uuid.UUID, body: DesignChoiceIn) -> tuple[AiOperation, AiDesignChoice]:
    from . import assistant as asst, orchestrator
    from .design_spec import semantic_anchor
    op, _, _ = asst.load_operation(db, user, operation_id)
    # Same operation -> conversation lock order as confirm/cancel. SKIP LOCKED supersession never inverts it.
    op = asst._lock_op(db, op.id)
    conv = asst.lock_conversation(db, op.conversation_id)
    root = _root(db, op)
    _live(db, user, root)
    raw = body.model_dump(mode='json')
    fingerprint = digest(raw)
    found = db.scalar(select(AiDesignChoice).where(AiDesignChoice.root_operation_id == root.id,
                                                   AiDesignChoice.client_request_id == body.client_request_id))
    if found:
        if found.request_sha256 != fingerprint or found.operation_id != op.id:
            raise conflict('design_idempotency_conflict', 'this request ID already belongs to a different design response')
        db.commit()
        return op, found
    q = op.question or {}
    if op.status != 'waiting_input' or q.get('kind') != 'design_choice':
        raise conflict('design_not_waiting', 'this operation is not waiting for design choices')
    if not q.get('can_answer') or body.action not in (q.get('allowed_actions') or []):
        raise conflict('design_not_authorized', 'this action is not allowed for the stored design question')
    if q.get('design_ref') != raw['design_ref'] or q.get('question_set_id') != str(body.question_set_id):
        raise conflict('design_stale', 'the response does not identify the displayed immutable question set')
    state = _state(root)
    if state.get('waiting_operation_id') != str(op.id) or state.get('current_ref') != raw['design_ref'] or state.get('pending_choice_id'):
        raise conflict('design_stale', 'this question set was already superseded or answered')
    row = _row(db, body.design_ref)
    if row.root_operation_id != root.id or row.user_id != user.id or row.conversation_id != conv.id:
        raise conflict('design_scope_mismatch', 'this plan is outside the authenticated operation scope')
    questions = {v.id: v for v in DesignPlanContent.model_validate(row.content).questions}
    overrides, lines = [], []
    for answer in body.answers:
        item = questions.get(answer.question_id)
        if item is None:
            raise AppError(422, 'design_answer_invalid', 'the answer names an unknown question')
        if answer.kind == 'option':
            option = next((o for o in item.options if o.id == answer.option_id), None)
            if option is None:
                raise AppError(422, 'design_answer_invalid', 'the answer names an unknown option')
            value = option.value
        else:
            if not item.allow_custom:
                raise AppError(422, 'design_answer_invalid', 'this question only accepts its listed options')
            value = answer.value
        _check_value(item, value)
        overrides.append({'field_path': item.field_path, 'value': value, 'unit': item.unit,
                          'question_id': item.id, 'key': item.key, 'label': item.label,
                          'semantic_anchor': semantic_anchor(row.content, item.field_path)})
        lines.append(f'{item.label}: {value}' + (f' {item.unit}' if item.unit else ''))
    choice_id = uuid.uuid5(root.id, f'design-response:{body.client_request_id}')
    trigger = {'type': 'design_choice', 'operation_id': str(op.id), 'choice_id': str(choice_id),
               'question_set_id': str(body.question_set_id), 'answered_design_ref': raw['design_ref']}
    wake = orchestrator._queue_turn(db, conv, root, trigger, uuid.uuid5(choice_id, 'resume'))
    choice = AiDesignChoice(id=choice_id, root_operation_id=root.id, operation_id=op.id, user_id=user.id,
        plan_version_id=row.id, client_request_id=body.client_request_id, request=raw,
        request_sha256=fingerprint, parameter_overrides=overrides, resume_operation_id=wake.id)
    db.add(choice)
    db.flush()
    projection = summary(db, row, waiting=True, response=choice)
    projection['response_id'] = str(choice.id)
    op.result = {**(op.result or {}), 'design_plan': projection}
    _set_state(root, pending_choice_id=str(choice.id), waiting_operation_id=None)
    orchestrator._close_waiting(op, 'ok')
    op.status, op.question = 'succeeded', None
    action_labels = {'customize': '调整方案', 'delegate_remaining': '其余由 AI 决定', 'accept_recommended': '采用推荐方案'}
    message = '\n'.join([action_labels[body.action], *lines, *([body.free_text] if body.free_text else [])])
    asst._append(db, conv, role='user', kind='request', text=message, operation_id=op.id,
        payload={'event': 'design_choice', 'receipt': receipt(db, choice), 'answers': raw['answers'], 'free_text': body.free_text})
    asst._on_terminal(db, op)
    db.commit()
    return op, choice


def close(op: AiOperation) -> None:
    """Supersession/cancellation closes the durable execution latch, never its history."""
    if _state(op):
        _set_state(op, closed=True, waiting_operation_id=None, pending_choice_id=None)
