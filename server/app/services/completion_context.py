"""Bounded model views of frozen completion payloads; never a replacement event log."""
from __future__ import annotations

import copy
import json
import uuid
from typing import Any

from ..ai.providers.base import clip
from ..errors import AppError

EVENT_CONTEXT_CHARS = 64_000
_COMPACT_FIELDS = {"chain", "spec", "assembly", "application", "recovery"}
_EXACT_LISTS = {"steps", "subassembly_packages", "result_refs", "drawing_ids", "errors", "problems",
                "questions", "open_questions", "incomplete_reasons"}


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _invalid() -> AppError:
    return AppError(422, "completion_context_invalid", "The frozen completion context has invalid identity or data")


def validate_event(event: dict[str, Any]) -> None:
    """Reject ambiguous identities rather than silently discarding required context."""
    for key in ("event_id", "operation_id", "root_operation_id"):
        value = event.get(key)
        if not isinstance(value, str) or len(value) != 36:
            raise _invalid()
        try:
            uuid.UUID(value)
        except ValueError as exc:
            raise _invalid() from exc
    for key, value in event.items():
        if key.endswith("_id") and value is not None and not isinstance(value, str):
            raise _invalid()
    if type(event.get("generation")) is not int or event["generation"] < 1:
        raise _invalid()
    if type(event.get("event_seq")) is not int or event["event_seq"] < 1:
        raise _invalid()
    if any(not isinstance(event.get(key), str) or not event[key] for key in ("kind", "status", "outcome", "phase")):
        raise _invalid()


def _path(parent: str, key: str | int) -> str:
    return parent + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _compact(value: Any, event_id: str, path: str, field: str = "") -> Any:
    if isinstance(value, dict):
        # Physical reports key their bulk shape fingerprints by definition rather than
        # using a list. Their final report fingerprint/status remains in the summary.
        if (field == "shapes" and value and all(isinstance(item, dict) and set(item) == {"revision_id", "step_sha256"}
                                               for item in value.values())):
            table = {"omitted_entries": len(value), "ref": {"event_id": event_id, "event_path": path}}
            if len(json_text(table)) < len(json_text(value)):
                return table
        return {key: _compact(item, event_id, _path(path, key), key) for key, item in value.items()}
    if isinstance(value, list):
        if field in _EXACT_LISTS:
            return [_compact(item, event_id, _path(path, i)) for i, item in enumerate(value)]
        if not value:
            return []
        out: dict[str, Any] = {"omitted_items": len(value), "ref": {"event_id": event_id, "event_path": path}}
        # Small scalar lists carry exact identities/reasons more cheaply than a locator.
        # Notes always use summaries, including when the original note is plain text.
        if field != "notes" and all(not isinstance(item, (dict, list)) for item in value) and len(json_text(value)) <= len(json_text(out)):
            return copy.deepcopy(value)
        # Retain every note's outcome/uncertainty, not only notes containing reports.
        # Bulky attempts/occurrences still carry exact immutable fragment locators.
        if field == "notes":
            out["summaries"] = [
                {**(_compact(note, event_id, _path(path, i)) if isinstance(note, dict) else {"value": note}),
                 "event_path": _path(path, i)} for i, note in enumerate(value)
            ]
        return out
    return value


#: AC02: the members of a bulky field its facts view keeps exactly (a failure is never behind a locator).
_FAILURE_FIELDS = {"error", "failure"}


def _locator(value: dict | list, event_id: str, path: str) -> dict[str, Any]:
    return {"omitted_items" if isinstance(value, list) else "omitted_entries": len(value),
            "ref": {"event_id": event_id, "event_path": path}}


def _facts(value: Any, event_id: str, path: str) -> Any:
    """AC02: the facts view of a bulky field: its scalars, statuses and failures exactly, the items of an exact list as
    facts of their own, every other array / map behind its exact locator (never cut JSON)."""
    if isinstance(value, list):
        return _locator(value, event_id, path)
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for key, item in value.items():
        at = _path(path, key)
        if not isinstance(item, (dict, list)) or key in _FAILURE_FIELDS:
            out[key] = copy.deepcopy(item)
        elif key in _EXACT_LISTS and isinstance(item, list):
            out[key] = [_facts(x, event_id, _path(at, i)) for i, x in enumerate(item)]
        else:
            out[key] = _locator(item, event_id, at)
    return out


_VIEWS = {
    "full": "Array/map bodies marked omitted_items/omitted_entries are not evaluated by this view; counts are not acceptance.",
    "facts": "Bounded facts view (the full view exceeds the bound): identities, statuses, failures, the result state with its "
             "kept candidates and formal results are exact; every other detail is behind its ref and not evaluated here.",
}


def _view(events: list[dict[str, Any]], view: str) -> str:
    def field(event: dict[str, Any], key: str, value: Any) -> Any:
        if key not in _COMPACT_FIELDS:
            return copy.deepcopy(value)
        at = _path("", key)
        return _compact(value, event["event_id"], at, key) if view == "full" else _facts(value, event["event_id"], at)

    projected = [{key: field(event, key, value) for key, value in event.items()} for event in events]
    return json_text({"completion_events": projected, "completion_projection": {
        "version": 3, "view": view, "full_payload": "immutable completion event; use get_operation_status with operation_id, "
        "event_id and event_path from ref; offset paginates exact JSON text", "omissions": _VIEWS[view]}})


def event_text(events: list[dict[str, Any]], *, max_chars: int = EVENT_CONTEXT_CHARS) -> str:
    """The completions as the model reads them: the full view (essential summaries) when it fits ``max_chars``, else
    the bounded facts view (AC02: never cut JSON; details stay exactly readable behind each locator), else refused —
    the turn then ends with the deterministic receipt (:func:`receipt`). The full snapshot remains behind each exact
    event ID."""
    full = None
    try:
        for event in events:
            validate_event(event)
        text = _view(events, "full")
        if len(text) > max_chars:
            full, text = len(text), _view(events, "facts")
    except (TypeError, ValueError, RecursionError) as exc:
        raise _invalid() from exc
    if len(text) > max_chars:
        raise AppError(422, "context_over_budget", "Required completion summaries exceed the model-context bound",
                       {"stage": "completion_projection", "required_chars": len(text), "available_chars": max_chars,
                        "full_chars": full, "event_ids": [e["event_id"] for e in events]})
    return text


# --- AC02: the deterministic terminal receipt ---------------------------------------------------------------------

#: Turn failures raised before any model request (the model was not called).
PREFLIGHT_CODES = ("context_over_budget", "completion_context_invalid")


def retry_repeats(error: dict[str, Any] | None) -> bool:
    """AC02: the turn's frozen completions themselves were refused (invalid, or even their facts view is over the bound):
    a retry gets the same events and is refused the same way, so none is offered. A whole-context token refusal is not
    one (a read-only retry's tool schema is smaller)."""
    err = error if isinstance(error, dict) else {}
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    return err.get("code") == "completion_context_invalid" or details.get("stage") == "completion_projection"


_RECEIPT_TEXT = {
    "en": {"head": "The model did not write this summary ({cause}); this receipt is generated from the records.",
           "chars": "{code}: the completion facts need {required} characters, over the local limit of {available}; "
                    "the model was not called",
           "event": "{kind} {op}: {outcome}; result {status}; {saved}; {candidates}.",
           "formal": "formal revisions {n}", "results": "saved results {n}",
           "candidates": "kept candidates {list}", "no_candidates": "no kept candidate",
           "failure": "Failure: {code}{message}.", "next": "Next: {list}.",
           "none": "No automatic next step is available; send a new request.",
           "retry_summary": "retry the summary only (no CAD, model, assembly or budget change)",
           "download_candidate": "download candidate {g} (STEP {sha})"},
    "zh": {"head": "模型未能写出这份总结（{cause}）；以下回执由记录直接生成。",
           "chars": "{code}：完成事实需要 {required} 字符，超过本地上限 {available}；未调用模型",
           "event": "{kind} {op}：{outcome}；结果 {status}；{saved}；{candidates}。",
           "formal": "正式版本 {n} 个", "results": "保存结果 {n} 个",
           "candidates": "保留候选 {list}", "no_candidates": "没有保留候选",
           "failure": "失败：{code}{message}。", "next": "下一步：{list}。",
           "none": "没有可自动执行的下一步；请发送新的请求。",
           "retry_summary": "仅重试总结（不重跑CAD，不改模型、总装或预算）",
           "download_candidate": "下载候选 {g}（STEP {sha}）"},
}


_LEDGER_TEXT = {
    "en": {"head": "Assets as recorded (generated from the records, not by the model):",
           "assets": "{label}: structure {structure}; STEP {step}; drawing packages of {label}: {drawings}; delivery of {label}: {delivery}.",
           "step": {"exported": "exported ({protocol}sha {sha})", "missing": "missing (not exported)", "gone": "gone (sha {sha}, file not in the store)",
                    "unknown": "unknown (the store did not answer)"},
           "derived": " Derived exports: {list}.", "none": "none",
           "stage": "Stage {node} failed: {code} — {message}.",
           "coverage": "Coverage: installed {installed} of {target}, arranged only {arranged}, without geometry {without}.",
           "checks": "Checks: interference {interference}; placement geometry {placement}.",
           "history": "History (not {label}): {kind} {name} bound to {bound}, attempt {attempt}.",
           "recovered": "Recovered in {label}: {list}.", "bom": " (BOM item {item} ×{qty})", "qty": " (×{qty})",
           "earlier": "History ({name}, bound to {bound}, attempt {attempt}; not {label}): {list}.",
           "questions": "Open spec questions, still unanswered: {list}.", "blocking": "blocking", "affects": "affects"},
    "zh": {"head": "资产清单（由记录直接生成，非模型撰写）：",
           "assets": "{label}：结构 {structure}；STEP {step}；{label} 的图包：{drawings}；{label} 的交付：{delivery}。",
           "step": {"exported": "已导出（{protocol}sha {sha}）", "missing": "缺失（未导出）", "gone": "已丢失（sha {sha}，存储中无文件）",
                    "unknown": "未知（存储未应答）"},
           "derived": " 派生导出：{list}。", "none": "无",
           "stage": "阶段 {node} 失败：{code} — {message}。",
           "coverage": "覆盖：已安装 {installed}/{target}，仅示意 {arranged}，无几何 {without}。",
           "checks": "检查：干涉 {interference}；定位几何 {placement}。",
           "history": "历史（不属于 {label}）：{kind} {name} 绑定 {bound}，第 {attempt} 次尝试。",
           "recovered": "已在 {label} 中补入：{list}。", "bom": "（BOM 第 {item} 项 ×{qty}）", "qty": "（×{qty}）",
           "earlier": "历史（{name}，绑定 {bound}，第 {attempt} 次尝试；不属于 {label}）：{list}。",
           "questions": "规格中仍未回答的问题：{list}。", "blocking": "阻断", "affects": "影响"},
}


def ledger_lines(event: dict[str, Any], *, zh: bool = False) -> list[str]:
    """BHD1 WP01 C05 (AC03): the deterministic receipt of one completion — rendered only from its frozen asset ledger,
    result state and chain, never from a model's words: the revision's structure / STEP (exported only with its file) /
    drawing packages / delivery, each failed stage with its code, the coverage counts (installed, arranged only, without
    geometry), the checks, the result state's headline (its current causes as recorded), what the revision recovered of
    an earlier delivery and that delivery's failures as history (the state's ``history``), the products of earlier
    attempts with the revision they are bound to, and the open spec questions. Empty for a completion without a ledger."""
    w = _LEDGER_TEXT["zh" if zh else "en"]
    state = event.get("result_state") if isinstance(event.get("result_state"), dict) else {}
    ledger = state.get("asset_ledger") if isinstance(state.get("asset_ledger"), dict) else None
    if ledger is None:
        return []
    rev = ledger.get("revision") or {}
    label = rev.get("label") or "—"
    step = ledger.get("step") or {}
    sha = str(step.get("sha256") or "")[:12]
    step_text = w["step"].get(step.get("state"), str(step.get("state"))).format(protocol=f"{step['protocol']}, " if step.get("protocol") else "", sha=sha)
    drawings = ", ".join(f"{d.get('label')} ({d.get('completeness')}, check {d.get('check_status')})" for d in ledger.get("drawings") or []) or w["none"]
    dl = ledger.get("delivery") or {}
    lines = [w["assets"].format(label=label, structure=ledger.get("structure"), step=step_text, drawings=drawings,
                                          delivery=w["none"] if dl.get("state") == "none" else f"{dl.get('label')} ({dl.get('state')})")
             + (w["derived"].format(list=", ".join(f"{d.get('protocol')} sha {str(d.get('sha256'))[:12]} ({d.get('state')})"
                                                   for d in ledger["derived"])) if ledger.get("derived") else "")]
    chain = event.get("chain") if isinstance(event.get("chain"), dict) else {}
    for s in chain.get("steps") or []:
        err = s.get("error") if isinstance(s, dict) and isinstance(s.get("error"), dict) else None
        if s.get("status") == "failed" and err:
            lines.append(w["stage"].format(node=s.get("node_id"), code=err.get("code"), message=clip(str(err.get("message") or ""), 300)))
    if isinstance(cov := rev.get("coverage"), dict):
        lines.append(w["coverage"].format(installed=cov.get("installed"), target=cov.get("target"), arranged=cov.get("arranged_only"),
                                          without=cov.get("without_geometry")))
    checks = rev.get("checks") or {}
    inter = checks.get("assembly.interference")
    lines.append(w["checks"].format(interference=f"{rev['interference_count']} ({inter})" if rev.get("interference_count") is not None else inter,
                                    placement=checks.get("assembly.placement_geometry") or "—"))
    lines += [str(x) for x in (state.get("summary") or [])[:1]]
    was = state.get("history") if isinstance(state.get("history"), dict) else {}
    now = was.get("current_label") or label
    if was.get("recovered"):
        lines.append(w["recovered"].format(label=now, list="; ".join(
            f"{r.get('key')} {r.get('name') or ''}".strip() + (w["bom"].format(item=r["bom_item"], qty=r.get("quantity")) if r.get("bom_item")
                                                               else w["qty"].format(qty=r["quantity"]) if r.get("quantity") else "")
            for r in was["recovered"])))
    if was.get("failures"):
        lines.append(w["earlier"].format(name=was.get("label") or "—", bound=was.get("revision_label") or "?", label=now,
                                         attempt=was.get("attempt") if was.get("attempt") is not None else "?",
                                         list="; ".join(str(f.get("message") or f.get("code")) for f in was["failures"][:6])))
    lines += [w["history"].format(label=label, kind=h.get("kind"), name=h.get("label"), bound=h.get("bound_label") or h.get("bound_revision_id"),
                                  attempt=h.get("attempt") if h.get("attempt") is not None else "?") for h in ledger.get("history") or []]
    open_qs = [q for q in chain.get("questions") or [] if isinstance(q, dict) and (q.get("resolution") or {}).get("state") != "resolved"]
    if open_qs:
        lines.append(w["questions"].format(list="; ".join(
            f"{q.get('id') or q.get('subject')} (" + ", ".join(x for x in (w["blocking"] if q.get("blocking") else "",
                                                                           f"{w['affects']} {', '.join(map(str, q.get('affects') or []))}" if q.get("affects") else "") if x)
            + ")" for q in open_qs[:10])))
    return lines


def ledger_block(events: list[dict[str, Any]], *, zh: bool = False) -> list[str]:
    """The receipt's asset section over ``events``: its heading, then :func:`ledger_lines` of each; empty without a ledger."""
    lines = [line for e in events for line in ledger_lines(e, zh=zh)]
    return [_LEDGER_TEXT["zh" if zh else "en"]["head"], *lines] if lines else []


def receipt(events: list[dict[str, Any]], error: dict[str, Any] | None, *, actions: list[dict[str, Any]],
            zh: bool = False) -> dict[str, Any]:
    """AC02: the terminal receipt of completions the model did not summarize (its context was refused, the model was
    unavailable or gave no answer), built only from the frozen events and ``actions`` (the legal next steps the caller
    read now; none listed: none is offered, never a made-up Continue). ``{"v", "cause", "events", "actions", "text"}``:
    per event its identity, outcome, result status, formal revisions, kept candidates and failure; ``text`` the same in
    the request's language. Bounded by construction: candidate and result lists are counted, never copied whole."""
    words = _RECEIPT_TEXT["zh" if zh else "en"]
    err = error if isinstance(error, dict) else {}
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    code = str(err.get("code") or "unknown")
    cause = {"code": code, "model_called": False if code in PREFLIGHT_CODES else None,
             **{k: details[k] for k in ("stage", "required_chars", "available_chars", "reason") if k in details}}
    facts = []
    for e in events:
        state = e.get("result_state") if isinstance(e.get("result_state"), dict) else {}
        layer = state.get("candidates") if isinstance(state.get("candidates"), dict) else {}
        failure = e.get("error") if isinstance(e.get("error"), dict) else None
        facts.append({"event_id": e.get("event_id"), "operation_id": e.get("operation_id"), "kind": e.get("kind"),
                      "generation": e.get("generation"), "status": e.get("status"), "outcome": e.get("outcome"),
                      "result_status": state.get("status"), "complete": state.get("complete"),
                      "revision_id": e.get("revision_id"), "result_refs": len(e.get("result_refs") or []),
                      "formal_revisions": layer.get("formal_revisions"),
                      "candidates": [{k: c.get(k) for k in ("g", "step_sha256", "blob_sha256", "available", "attempt")}
                                     for c in layer.get("items") or [] if isinstance(c, dict)],
                      "failure": {"code": failure.get("code"), "message": clip(str(failure.get("message") or ""), 300)} if failure else None,
                      "recovery": e.get("recovery")})
    head = words["chars"].format(code=code, required=cause["required_chars"], available=cause["available_chars"]) \
        if "required_chars" in cause and "available_chars" in cause else code
    lines = [words["head"].format(cause=head)]
    for f in facts:
        listed = ", ".join(f"{c['g']} ({c['available']})" for c in f["candidates"])
        saved = (words["formal"].format(n=f["formal_revisions"]) if f["formal_revisions"] is not None  # a modeling record
                 else words["results"].format(n=f["result_refs"]))
        lines.append(words["event"].format(kind=f["kind"], op=str(f["operation_id"])[:8], outcome=f["outcome"],
                                           status=f["result_status"] or "—", saved=saved,
                                           candidates=words["candidates"].format(list=listed) if listed else words["no_candidates"]))
        if f["failure"]:
            lines.append(words["failure"].format(code=f["failure"]["code"], message=f" {f['failure']['message']}" if f["failure"]["message"] else ""))
    lines += ledger_block(events, zh=zh)  # WP01 C05: each completion's assets and state, from its ledger
    said = [words[a["action"]].format(g=a.get("g"), sha=str(a.get("sha256"))[:12]) for a in actions if a.get("action") in words]
    lines.append(words["next"].format(list="; ".join(said)) if said else words["none"])
    return {"v": 1, "cause": cause, "events": facts, "actions": actions, "text": "\n".join(lines)}


def fragment(event: dict[str, Any], path: str, offset: int, chars: int) -> dict[str, Any]:
    """Read exact frozen JSON by RFC 6901 pointer, with lossless character pagination."""
    validate_event(event)
    value: Any = event
    if path and not path.startswith("/"):
        raise AppError(422, "invalid_event_path", "Use a JSON pointer into the frozen event")
    try:
        for raw in path.split("/")[1:] if path else []:
            # RFC 6901 accepts only ~0 and ~1 escape sequences.
            if "~" in raw.replace("~0", "").replace("~1", ""):
                raise ValueError("invalid pointer escape")
            key = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                if not key.isascii() or not key.isdecimal() or (len(key) > 1 and key[0] == "0"):
                    raise ValueError("invalid array index")
                value = value[int(key)]
            else:
                value = value[key]
        text = json_text(value)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise AppError(422, "invalid_event_path", "No such path in the frozen completion event") from exc
    if offset < 0 or offset > len(text) or chars < 1:
        raise AppError(422, "invalid_event_range", "Choose a character range within the frozen JSON")
    end = min(len(text), offset + chars)
    return {"event_id": event["event_id"], "operation_id": event["operation_id"],
            "root_operation_id": event["root_operation_id"], "generation": event["generation"],
            "event_seq": event["event_seq"], "phase": event["phase"], "status": event["status"],
            "outcome": event["outcome"], "event_path": path, "offset": offset, "total_chars": len(text),
            "next_offset": end if end < len(text) else None, "content_json": text[offset:end]}
