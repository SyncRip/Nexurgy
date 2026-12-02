"""Bounded semantic design diagnostics; an issue is always a refusal, never a correction."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from ..ai.providers.base import clip
from ..errors import AppError

MAX_ISSUES = 12
# The failures whose details say what a design got wrong (the planner's or the main Agent's ``invalid_design_plan``,
# the engineering design's ``design_invalid``): their items reach the main Agent and the next attempt (D §5).
DESIGN_FEEDBACK_CODES = frozenset({'design_invalid', 'invalid_design_plan'})
_ISSUE_KEYS = ('failed', 'stated_mm', 'source_quote')  # what the server read (D §3.4), after the issue's own words
# The count lines that head a problems text (``design_agent._validation_feedback``, a pydantic ValidationError) and
# pydantic's link under each error: no item of their own
_HEADER = re.compile(r'^\d+ (independent validation problems|schema errors in |validation errors? for )')
_LINK = 'For further information visit'


class DesignProblems:
    """Collect only after graph prerequisites pass; preserve the first refusal's public contract."""

    def __init__(self) -> None:
        self.errors: list[AppError] = []
        self.omitted = 0

    def add(self, error: AppError) -> None:
        if len(self.errors) < MAX_ISSUES:
            self.errors.append(error)
        else:
            self.omitted += 1

    def report(self, message: str, *, code: str = 'design_plan_invalid', **details: Any) -> None:
        self.add(AppError(422, code, message, details))

    def check(self, check: Callable[[], Any]) -> None:
        try:
            check()
        except AppError as error:
            self.add(error)

    def refuse(self) -> None:
        if self.errors:
            first = self.errors[0]
            raise AppError(first.status, first.code, first.message, {**first.details,
                **({'issues_truncated': True, 'issues_omitted': self.omitted} if self.omitted else {}), 'issues': [
                {'code': error.code, 'message': error.message, 'details': error.details} for error in self.errors]})


def failure_items(err: Any, n: int = 5, width: int = 200) -> list[str]:
    """What a design failure got wrong, as at most ``n`` items of at most ``width`` characters; [] for any other failure.

    ``details.issues`` give ``"{code}: {message}"`` and what the server read (``failed``, ``stated_mm``,
    ``source_quote``); else ``details.problems``: the engineering design's JSON refusal gives its problems (or its
    message), any other text its lines without the count header. ``details`` may be the JSON string a turn step stores
    (``orchestrator._finished``): decoded first, else read as empty. Pure: the brief, the recovery record and the next
    attempt read the same items."""
    if not isinstance(err, dict) or err.get('code') not in DESIGN_FEEDBACK_CODES:
        return []
    details = err.get('details')
    details = _decoded(details) if isinstance(details, str) else details if isinstance(details, dict) else {}
    issues = details.get('issues') if isinstance(details.get('issues'), list) else []
    problems = details.get('problems')
    if any(isinstance(issue, dict) for issue in issues):
        items = [_issue_item(issue) for issue in issues if isinstance(issue, dict)]
    elif isinstance(problems, list):
        items = [str(problem) for problem in problems]
    elif isinstance(problems, str):
        items = _problem_items(problems)
    else:
        items = []
    return [clip(item, width) for item in items if item.strip()][:n]


def recovery_feedback(request: Any) -> dict:
    """The design failure a recovery request carries (D §5.3): its ``recovery.feedback`` (``checkpoints.recovery_record``:
    ``{code, items, source_operation_id}``); {} for any other request."""
    recovery = request.get('recovery') if isinstance(request, dict) else None
    feedback = recovery.get('feedback') if isinstance(recovery, dict) else None
    return feedback if isinstance(feedback, dict) else {}


def recovery_continues(request: Any) -> dict:
    """The failed request a request continues as a follow-up recovery (D §4.4 trigger (b), §5.4):
    ``{of_operation, source_operation_id}`` — the failed operation and the root of its request (its feedback's). A
    follow-up's own; a retry of such a turn keeps it as ``recovery.continues`` (``checkpoints.recovery_record``): the
    retry is its own root and copies the request snapshot only, not the binding its turn recorded. {} for any other
    request (a retry of anything else, or of a child, whose snapshot already pins its human source)."""
    recovery = request.get('recovery') if isinstance(request, dict) else None
    if not isinstance(recovery, dict):
        return {}
    if recovery.get('kind') == 'follow_up':
        source = recovery_feedback(request).get('source_operation_id')
        return {'of_operation': recovery.get('of_operation'), 'source_operation_id': str(source)} if source else {}
    continues = recovery.get('continues') if recovery.get('kind') == 'retry' else None
    return dict(continues) if isinstance(continues, dict) and continues.get('source_operation_id') else {}


def recovered_source(request: Any) -> str | None:
    """The root operation of the failed request a follow-up recovery (or a retry of one) continues
    (:func:`recovery_continues`). None for any other request."""
    return str(recovery_continues(request).get('source_operation_id') or '') or None


def _decoded(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _issue_item(issue: dict) -> str:
    details = issue.get('details') if isinstance(issue.get('details'), dict) else {}
    read = '; '.join(f'{key}={details[key]}' if key == 'failed' else f'{key}={json.dumps(details[key], ensure_ascii=False, default=str)}'
                     for key in _ISSUE_KEYS if details.get(key) not in (None, '', []))
    return f"{issue.get('code') or 'design_plan_invalid'}: {issue.get('message') or ''}" + (f'; {read}' if read else '')


def _problem_items(text: str) -> list[str]:
    refusal = _decoded(text)  # the engineering design's repair text: {"message", "details"} of its AppError
    if refusal:
        inner = refusal.get('details') if isinstance(refusal.get('details'), dict) else {}
        if isinstance(inner.get('problems'), list) and inner['problems']:
            return [str(problem) for problem in inner['problems']]
        if refusal.get('message'):
            return [str(refusal['message'])]
    items: list[str] = []
    for line in text.splitlines():
        if not line.strip() or _HEADER.match(line) or line.strip().startswith(_LINK):
            continue
        if line[:1].isspace() and items:  # a ValidationError's message under its location: one item
            items[-1] += ': ' + line.strip()
        else:
            items.append(line.strip())
    return items
