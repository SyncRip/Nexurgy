"""The answer of a main-agent turn that stopped at its step limit (task 11-27-ux-first-minutes R17-7).

A request turn that ends ``max_steps_exhausted`` has no reply and, unlike a wake turn, no completions for a receipt
(``orchestrator._receipt``), so it used to end ``failed`` with no assistant message at all: the person saw only the
turn card's error and Retry, never what the refused steps were about. :func:`stop_answer` writes that answer from the
turn's recorded steps alone: how many steps ran, how many the checks refused and on which tool, the person's own words
the refusals concerned (``issues[].details.source_quote``), and whether any work had started. It is deterministic (no
database, no model call), in the request's language, never asks the person to reword, names no internal identifier and
offers no Continue; Retry stays the person's own action. Contract: ``.trellis/spec/backend/error-handling.md``.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ..ai.orchestrator_agent import MAX_MESSAGE_CHARS
from ..ai.providers.base import clip

#: The stop codes that get this answer. Other limits (tool calls, tokens, time) and provider failures do not (yet).
STOP_CODES = frozenset({"max_steps_exhausted"})
MAX_QUOTES = 4
QUOTE_CHARS = 40

#: The person-facing name of the tool the checks refused most often (en, zh); any other tool drops the clause, so no
#: internal tool name is ever printed.
_TOOL: dict[str, tuple[str, str]] = {
    "plan_design": ("saving the design", "保存设计方案"),
    "declare_scope": ("declaring the scope", "声明范围"),
    "create_part": ("creating the part", "创建零件"),
    "create_assembly": ("building the assembly", "生成总装"),
}

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "head": "I stopped before replying: this request reached its step limit after {n} steps.",
        "head_one": "I stopped before replying: this request reached its step limit after 1 step.",
        "refused": " {k} of them were refused by the checks{where}.",
        "refused_one": " 1 of them was refused by the checks{where}.",
        "where": ", most often when {label}",
        "quotes": " The refusals concerned {quotes}.",
        "started": " The work already started above keeps its own status.",
        "none": " No modelling was started.",
    },
    "zh": {
        "head": "我在回复前停止了：本次请求在 {n} 步后达到步数上限。",
        "head_one": "我在回复前停止了：本次请求在 1 步后达到步数上限。",
        "refused": "其中 {k} 步被检查拒绝{where}。",
        "refused_one": "其中 1 步被检查拒绝{where}。",
        "where": "，多数发生在“{label}”",
        "quotes": "被拒涉及{quotes}。",
        "started": "上方已开始的工作保持各自的状态。",
        "none": "没有开始任何建模。",
    },
}


def _issues(step: dict) -> list[dict]:
    """A refused step's validation issues: ``error.details`` is the JSON string ``orchestrator._finished`` stores (a
    dict is read as is); anything unreadable has none."""
    details = (step.get("error") or {}).get("details")
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except ValueError:
            return []
    issues = details.get("issues") if isinstance(details, dict) else None
    return [i for i in issues if isinstance(i, dict)] if isinstance(issues, list) else []


def _quotes(refused: list[dict]) -> list[str]:
    """The person's own words the refusals concerned: each issue's ``details.source_quote``, newest step first, unique,
    at most MAX_QUOTES, each cut to QUOTE_CHARS."""
    out: list[str] = []
    for step in sorted(refused, key=lambda s: int(s.get("index") or 0), reverse=True):
        for issue in _issues(step):
            details = issue.get("details")
            quote = details.get("source_quote") if isinstance(details, dict) else None
            text = clip(" ".join(str(quote).split()), QUOTE_CHARS) if isinstance(quote, str) else ""
            if text and text not in out:
                out.append(text)
            if len(out) == MAX_QUOTES:
                return out
    return out


def stop_answer(steps: list[dict], error: dict | None, *, zh: bool) -> dict | None:
    """The answer of a turn that ended with ``error`` after ``steps`` (``op.result.steps``): ``{text, stopped: {v, code,
    steps, refused, tool, quotes, started}}``, or None unless ``error.code`` is a STOP_CODES code. ``steps`` counts the
    recorded tool steps (the turn card's), ``refused`` those that failed, ``tool`` the most refused one (the first
    refused on a tie), ``started`` whether an ok step started a sub-agent (``refs.operation_id``)."""
    code = (error or {}).get("code")
    if code not in STOP_CODES:
        return None
    words = _TEXT["zh" if zh else "en"]
    n = len(steps)
    refused = [s for s in steps if s.get("status") == "failed"]
    k = len(refused)
    tool = Counter(str(s.get("tool") or "") for s in refused).most_common(1)[0][0] if refused else None
    label = _TOOL.get(tool or "")
    quotes = _quotes(refused)
    started = any(s.get("status") == "ok" and (s.get("refs") or {}).get("operation_id") for s in steps)
    text = words["head_one"] if n == 1 else words["head"].format(n=n)
    if k:
        where = words["where"].format(label=label[1 if zh else 0]) if label else ""
        text += (words["refused_one"] if k == 1 else words["refused"]).format(k=k, where=where)
    if quotes:
        text += words["quotes"].format(quotes="".join(f"“{q}”" for q in quotes) if zh else ", ".join(f'"{q}"' for q in quotes))
    text += words["started"] if started else words["none"]
    return {"text": clip(text, MAX_MESSAGE_CHARS),
            "stopped": {"v": 1, "code": code, "steps": n, "refused": k, "tool": tool, "quotes": quotes, "started": started}}
