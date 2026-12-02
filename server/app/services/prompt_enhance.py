"""Prompt enhancer ``enhancement/1`` (task 11-05-prompt-enhancer, parent design §5, decision D3; PE-R01 … R09).

``POST /ai/conversations/{id}/enhance`` turns a short or vague request into a specific prompt the person reviews, edits
and then sends themselves. It writes only an ``ai_enhancements`` row (provenance and evaluation) and the ``ai_calls``
rows of its model calls (tokens, cost), and never sends::

    enhancement/1 = {schema, id, parent_id, conversation_id, original, prompt,
                     spans: [{start, end, kind: kept|added|assumption, topic, note, choice?}],
                     choices: [<= 3 {id, question, options: [{value, label}], default, affects: [span index]}],
                     scope_preview: scope/1 (draft), warnings, model}

- The model (purpose :data:`PURPOSE`; the labelled simulated model answers deterministically, :func:`_simulated`) copies
  the person's sentences unchanged and adds one sentence per checklist topic, listing each in ``additions``. The reads
  end before it is called: no database connection waits on the model.
- :func:`lost`, a deterministic, structural preservation check (PE-R03): the original survives verbatim — every one of
  its tokens is in a matching run of the token diff, unchanged and in order — and no added text affirms what one of the
  person's negations excludes ("without sails" … "three tall sails"). On a loss the model is asked once more with what
  was lost listed (:func:`facts` words it); then the original is returned unchanged with a warning.
- :func:`spans`: the diff's runs of the original are ``kept``; every other sentence is the model's addition it belongs
  to (kind, topic, note) or ``added``, and an ``assumption`` with a note when it names a value the person did not state
  (a size, count, material or position: the enhancer chose it). A sentence stating a quick-choice topic is that
  topic's, so a choice rewrites it (PE-A02: nothing added is shown as the person's).
- Quick choices: fidelity, structure, topology, scale, deliverables, in that order, at most three, for what the person's
  own words leave open (:func:`stated`); each defaults to the value the prompt states now (:func:`reading`; scale: the
  option an added sentence names by its label or one of its sizes, :func:`_stated_option`; an overall size the text
  states that is none of the options — the model's declared ``scale_mm``, or the L×W×H of its sentence filed under
  scale — becomes the first option, :func:`_scale_options`; no single size: none, "not chosen yet") — an AI suggestion
  until the person picks one, accepted only by sending it (RC-06 D11). :func:`choose` replaces only the sentences of
  that topic (scale: also the one naming the stated option's size, so one size remains; a size in another sentence may
  be a component's and stays) with a fixed sentence per value carrying that size (no model call) and stores a new
  record with ``parent_id`` (PE-R04, PE-A04). The preview's overall size is the stated option's, so text, preview and
  selected chip name one size (the model's declared size, when it differs, is kept beside it as ``declared_mm`` until
  the person chooses a size).
- Send (:func:`send_fields`, :func:`mark_sent`): ``enhancement_id``, the structured ``scope_choices`` (the chosen quick
  choices whose sentence is sent unchanged — an edited one is the person's words — then the send's own, also frozen
  alone as ``scope_choices_own`` for an edit-and-rerun) and ``suggested`` (the added / assumed sentences still in the
  sent text, unchanged, and a picked scale option: the model proposed it) are frozen on the request; the parameter
  ledger marks the values quoted only from those sentences ``suggested_accepted`` (``app/cad/parameter_ledger.py``;
  PE-R06).

- WP10 (BHD1-020 / 021): an enhancement names its references exactly (409 ``refs_not_normalized`` when omitted) and the
  model reads each with its exact file version and ``read_state`` (:func:`_reference`); the capability is the request's
  pipeline needs against ``app/cad/capabilities.PIPELINE`` with the model's doubts as unknown (:func:`_capability`), on
  the same basis as the warnings; an overall size that neither the person's words nor a read drawing's extraction
  state is not in the prompt, only proposed (:func:`_size_source`, ``scale.basis`` / ``adopted``); a send records
  how its references differ from the enhancement's (:func:`reference_drift`).

Everything is behind the ``prompt_enhancer`` feature (409 ``feature_disabled`` after authorization), except a send's own
structured ``scope_choices`` without an enhancement: the scope card's switches (CAP-01) send them whatever the feature.
"""

from __future__ import annotations

import difflib
import json
import re
import time
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai import call_identity
from ..ai.simulated import register_responder
from ..cad.capabilities import PIPELINE_STAGES, PIPELINE_VERSION
from ..errors import AppError, conflict, not_found
from ..models import AiConversation, AiEnhancement, AiMessage, EngineeringSpec, EngineeringSpecVersion, User
from . import deliverables
from . import feature_flags as features
from . import scope

PURPOSE = "prompt_enhance"
SCHEMA = "enhancement/1"
#: Quick-choice topics in order of impact (PE-R04).
TOPICS = ("fidelity", "structure", "topology", "scale", "deliverables")
ADDITION_TOPICS = (*TOPICS, "purpose", "components", "dimensions", "appearance", "material", "constraints", "other")
#: Quick choices whose options the model proposed: the value the person picks stays a suggestion (parameter ledger).
PROPOSED = frozenset({"scale"})
MAX_CHOICES = 3
CONTEXT_MESSAGES = 6
TIMEOUT_S = 60
_CJK = re.compile(r"[㐀-鿿]")

#: The sentence a quick choice writes, in the request's language and in the words the scope / deliverables parsers read
#: (services/scope.py, services/deliverables.py).
SENTENCES: dict[str, dict[str, Any]] = {
    "zh": {
        "fidelity": {"display_concept": "精度：外观展示用的概念模型，重在造型，不需要制造细节。",
                     "functional_concept": "精度：功能概念模型，主要尺寸和结构关系合理，细节可简化。",
                     "engineering": "精度：工程级，尺寸完整，可用于制造。"},
        "structure": {"single_part": "结构：做成一个整体零件。", "assembly": "结构：做成装配体，各部件分别建模再装配。"},
        "topology": {"solid": "形体：有厚度的封闭实体。", "surface": "形体：零厚度的开放曲面。"},
        "deliverables": {"included": "需要出工程图纸。", "excluded": "只要三维模型，不出图纸。"},
        "scale": "整体尺寸：{label}。", "scale_value": "整体尺寸：{label}（{value}）。",
    },
    "en": {
        "fidelity": {"display_concept": "Fidelity: a display concept, shape and look first, no manufacturing detail.",
                     "functional_concept": "Fidelity: a functional concept, main sizes and relations right, details simplified.",
                     "engineering": "Fidelity: engineering-grade, fully dimensioned and manufacturable."},
        "structure": {"single_part": "Structure: one single part.",
                      "assembly": "Structure: model the components as separate parts, then assemble them."},
        "topology": {"solid": "Body: a closed solid with thickness.", "surface": "Body: an open surface (zero thickness)."},
        "deliverables": {"included": "Also produce engineering drawings.", "excluded": "Model only, no drawings."},
        "scale": "Overall size: {label}.", "scale_value": "Overall size: {label} ({value}).",
    },
}
#: Questions and option labels in the interface language.
QUESTIONS = {
    "zh": {"fidelity": "做到什么程度？", "structure": "一个零件还是装配体？", "topology": "实体还是曲面？", "scale": "大概多大？",
           "deliverables": "要出图纸吗？"},
    "en": {"fidelity": "How detailed?", "structure": "One part or an assembly?", "topology": "Solid or surface?",
           "scale": "How big?", "deliverables": "Drawings too?"},
}
LABELS = {
    "zh": {"fidelity": {"display_concept": "展示概念", "functional_concept": "功能概念", "engineering": "工程级"},
           "structure": {"single_part": "一个零件", "assembly": "装配体"},
           "topology": {"solid": "实体", "surface": "开放曲面"},
           "deliverables": {"included": "模型 + 图纸", "excluded": "只要模型"}},
    "en": {"fidelity": {"display_concept": "Display concept", "functional_concept": "Functional concept",
                        "engineering": "Engineering"},
           "structure": {"single_part": "One part", "assembly": "Assembly"},
           "topology": {"solid": "Solid", "surface": "Open surface"},
           "deliverables": {"included": "Model + drawings", "excluded": "Model only"}},
}
CHOSEN_NOTE = {"zh": "你的选择：{label}", "en": "your choice: {label}"}
#: The note of an added sentence naming values the person did not state, in the request's language.
CHOSEN_VALUES_NOTE = {"zh": "AI 选的值：{values}，请确认", "en": "values the AI chose: {values} — check them"}
ASSUMED_NOTE = {"zh": "AI 的假设，请确认", "en": "the AI's assumption — check it"}
FALLBACK_WARNING = {"zh": "完善后的需求改动或漏掉了你写的内容（{facts}），已保留原文。",
                    "en": "The rewrite changed or dropped what you wrote ({facts}); your original text is kept."}
UNUSABLE_WARNING = {"zh": "AI 没有给出可用的改写，已保留原文。", "en": "The AI returned no usable rewrite; your original text is kept."}
UNSUPPORTED_WARNING = {"zh": "当前无法建模：{missing}", "en": "Cannot be built now: {missing}"}
#: A deliverable stage of the pipeline is unavailable (the model can be built, that output cannot).
PARTIAL_WARNING = {"zh": "当前无法完成：{missing}", "en": "Cannot be delivered now: {missing}"}
#: A needed pipeline stage whose state is unknown, or that the model doubts (with its reason).
UNKNOWN_WARNING = {"zh": "能力未确认：{unknown}", "en": "Capability not confirmed: {unknown}"}
#: The prompt's words state both a solid and an open surface and the person has not chosen: nothing is picked for them.
TOPOLOGY_CONFLICT_WARNING = {"zh": "形体说法不一致（{said}），未替你决定：请选择实体或开放曲面，或修改文字。",
                             "en": "The text states both a solid and an open surface ({said}); nothing was picked for you: "
                                   "choose Solid or Open surface, or edit the text."}

# --- the person's facts (the words of a loss) -------------------------------------------------------------------------

_UNIT = (r"(?:mm|cm|dm|km|μm|um|m|in(?:ch(?:es)?)?|ft|°|deg(?:rees?)?|kg|g|kn|n|mpa|gpa|bar|psi|rpm|kw|w|v|ml|l|%|"
         r"毫米|厘米|分米|公里|米|英寸|英尺|度|千克|公斤|克|吨|牛|兆帕|转|个|件|只|根|颗|片|块|条|套|张|层|级|齿|孔|pcs?)")
_NUMBER = re.compile(rf"(?:[Øø⌀φΦ#]\s*|(?<![A-Za-z])[RMrm](?=\d))?\d+(?:\.\d+)?(?:\s*[x×X*]\s*\d+(?:\.\d+)?)*"
                     rf"(?:\s*{_UNIT}(?![A-Za-z0-9]))?", re.IGNORECASE)
_QUOTED = re.compile(r"\"([^\"\n]{1,80})\"|“([^”\n]{1,80})”|「([^」\n]{1,80})」|『([^』\n]{1,80})』|《([^》\n]{1,80})》")
_NAMED = re.compile(r"(?<![A-Za-z])(?:named|called)\s+([A-Za-z0-9][A-Za-z0-9_.-]{0,40})|"
                    r"(?:叫做?|名为|命名为|名称为|名字叫)\s*([^\s，。,.;；、！!？?]{1,20})", re.IGNORECASE)
_ID = re.compile(r"(?<![A-Za-z0-9])(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|"
                 r"(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+)(?![A-Za-z0-9])",
                 re.IGNORECASE)
_MATERIAL = re.compile(r"不锈钢|铝合金|钛合金|碳纤维|黄铜|紫铜|铸铁|尼龙|亚克力|橡胶|塑料|铝|钢|铜|钛|"
                       r"(?<![A-Za-z0-9])(?:ABS|PLA|PETG|PEEK|POM|TPU|PVC|Q\d{3}|6061|7075|304|316L?|"
                       r"alumin(?:i)?um|stainless(?:\s+steel)?|steel|brass|copper|titanium|nylon|acrylic|rubber|plastic|"
                       r"carbon\s+fib(?:er|re)|cast\s+iron)(?![A-Za-z0-9])", re.IGNORECASE)
_NEGATED = re.compile(r"(?:不要|不需要|不用|不使用|不采用|无需|不必|不能|不得|不含|不包括|不出|不做|不画|不生成|不考虑|禁止|避免|没有|"
                      r"(?<![特区分级类辨识告])别(?![的人处])|勿|除了|除去)[^，,。；;！!？?\n]{1,30}|"
                      r"(?<![A-Za-z])(?:no|not|without|never|don['’]?t|do\s+not|avoid|exclude|excluding|except)(?![A-Za-z])"
                      r"[^,.;!?\n]{1,60}", re.IGNORECASE)
_SQUASH = str.maketrans({"×": "x", "*": "x", "⌀": "ø", "φ": "ø", "’": "'"})


def _norm(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().translate(_SQUASH).split())


def facts(text: str) -> list[str]:
    """What the person stated, as written — quoted strings, names, ids, numbers with their unit or count, materials and
    negated clauses ("不要图纸", "no drawings") — to word a loss (:func:`lost` decides it)."""
    out: list[str] = []
    masked = text
    for pattern in (_QUOTED, _NAMED, _ID):
        for m in pattern.finditer(text):
            value = m.group(0) if pattern is _ID else next((g for g in m.groups() if g), "")
            out.append(value)
            masked = masked[:m.start()] + " " * (m.end() - m.start()) + masked[m.end():]
    out += [m.group(0) for p in (_NUMBER, _MATERIAL) for m in p.finditer(masked)]
    out += [m.group(0).strip() for m in _NEGATED.finditer(text)]
    return list({_norm(f): f.strip() for f in out if _norm(f)}.values())


def _contains(hay: str, needle: str) -> bool:
    """``needle`` in ``hay`` (both normalized), not as a piece of a longer number ("2个" is not in "12个")."""
    def digit(i: int) -> bool:
        return 0 <= i < len(hay) and (hay[i].isdigit() or (hay[i] == "." and 0 <= i - 1 and i + 1 < len(hay)
                                                             and hay[i - 1].isdigit() and hay[i + 1].isdigit()))

    start = 0
    while (i := hay.find(needle, start)) >= 0:
        if not (needle[0].isdigit() and digit(i - 1)) and not (needle[-1].isdigit() and digit(i + len(needle))):
            return True
        start = i + 1
    return False


def missing_facts(original: str, prompt: str) -> list[str]:
    """The person's facts (:func:`facts`) that are not in ``prompt``."""
    hay = _norm(prompt)
    return [f for f in facts(original) if not _contains(hay, _norm(f))]


# --- preservation check (PE-R03) ------------------------------------------------------------------------------------

_TOKEN = re.compile(r"[A-Za-z]+|[0-9]+|[^\sA-Za-z0-9]")
_CLAUSE = re.compile(r"[^，,。；;！!？?\n]*[，,。；;！!？?]+|[^，,。；;！!？?\n]+")
#: A negation of the person's and what it excludes ("不要帆和桅杆", "without sails"): added text must not affirm it.
_EXCLUDED = re.compile(r"(?:不需要|不要|不用|不使用|不采用|不含|不包含|不包括|不带|无需|禁止|没有|避免)(?P<zh>[^，,。；;！!？?\n]{1,30})|"
                       r"(?<![A-Za-z])(?:no|without|avoid|don['’]?t|do\s+not|not\s+(?:an?|any))\s+(?P<en>[^,.;:!?\n]{1,60})",
                       re.IGNORECASE)
_EXCLUDED_END = re.compile(r"\s+(?:with|but|so|because|while|then)\b|但|并且?|然后|而是", re.IGNORECASE)
_EXCLUDED_LEAD = re.compile(r"^(?:(?:做成|做出|做|使用|采用|用|出|加上|加|带有|带|有|设计|生成|画|任何|额外的?|多余的?|其他的?)\s*)+|"
                            r"^(?:(?:use|using|add|adding|make|making|include|including|have|having|put|any|the|a|an|some|"
                            r"extra|additional|other)\s+)+", re.IGNORECASE)
_EXCLUDED_SPLIT = re.compile(r"、|和|及|与|或|以及|/|\s+(?:and|or|nor)\s+", re.IGNORECASE)
#: Words a negation governs that name no thing ("颜色没有要求", "no restrictions").
_GENERIC = frozenset({"要求", "限制", "问题", "必要", "需求", "特别要求", "特殊要求", "requirement", "requirements",
                      "restriction", "restrictions", "limit", "limits", "problem", "need", "preference"})
#: A negator earlier in a clause ("不出图纸", "no manufacturing detail", "has no sails").
_NEG_BEFORE = re.compile(r"不(?!锈)|没|无需|无须|并非|而非|勿|(?<![特区分级类辨识告])别(?![的人处])|禁止|避免|"
                         r"(?<![A-Za-z])(?:no|not|without|never|avoid|nor|neither|exclud\w*|except|instead)(?![A-Za-z])|n['’]t\b",
                         re.IGNORECASE)


def _tokens(text: str) -> list[tuple[str, int, int]]:
    """(token, start, end): a run of letters or of digits, or one other character, compared normalized (width, case,
    × / x, Ø / φ)."""
    return [(_norm(m.group(0)), m.start(), m.end()) for m in _TOKEN.finditer(text)]


def _runs(original: str, prompt: str) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int]], list[tuple[int, int, int]]]:
    """The tokens of both texts and the token diff's matching runs (original index, prompt index, length)."""
    a, b = _tokens(original), _tokens(prompt)
    matcher = difflib.SequenceMatcher(None, [t for t, _, _ in a], [t for t, _, _ in b], autojunk=False)
    return a, b, [(i, j, n) for i, j, n in matcher.get_matching_blocks() if n]


def _negated(text: str, at: int) -> bool:
    """A negator stands earlier in the clause of ``text[at]``."""
    return bool(_NEG_BEFORE.search(text, deliverables.clause(text, at), at))


def _excluded_terms(m: re.Match[str]) -> list[str]:
    """The things a negation of the person's excludes ("不包含内部机械、可动机构" → 内部机械, 可动机构)."""
    what = _EXCLUDED_END.split(m.group("zh") or m.group("en"), maxsplit=1)[0]
    terms = [_EXCLUDED_LEAD.sub("", t.strip()).strip() for t in _EXCLUDED_SPLIT.split(what)]
    return [t for t in terms if t.casefold() not in _GENERIC and len(t) >= (1 if _CJK.match(t) else 3)]


def _affirmed(term: str, prompt: str, theirs: list[bool]) -> bool:
    """``term`` stands in the prompt's added text (not the person's words, ``theirs``) outside a negation; an English
    term in either number."""
    if term.isascii():
        *head, last = term.split()
        last = last[:-1] if len(last) > 3 and last.lower().endswith("s") else last
        pattern = r"(?<![A-Za-z])" + r"\s+".join(map(re.escape, [*head, last])) + r"(?:e?s)?(?![A-Za-z])"
    else:
        pattern = re.escape(term)
    return any(not theirs[f.start()] and not _negated(prompt, f.start()) for f in re.finditer(pattern, prompt, re.IGNORECASE))


def lost(original: str, prompt: str) -> list[str]:
    """What ``prompt`` loses of the person's ``original``, worded for them (empty: nothing). The original survives
    verbatim: every one of its tokens is in a matching run of the token diff (the runs' lengths sum to its token count).
    When one is not, the loss is the facts the prompt drops or changes (:func:`facts`), else the clauses holding the
    changed words. Added text affirming what one of the person's negations excludes is a loss of that negation."""
    a, b, runs = _runs(original, prompt)
    covered = {i + k for i, _j, n in runs for k in range(n)}
    if len(covered) < len(a):
        changed = [a[k][1] for k in range(len(a)) if k not in covered]
        clauses = [c.group(0).strip() for c in _CLAUSE.finditer(original) if any(c.start() <= at < c.end() for at in changed)]
        return missing_facts(original, prompt) or [c for c in clauses if c] or [original.strip()]
    theirs = [False] * len(prompt)
    for _i, j, n in runs:
        theirs[b[j][1]:b[j + n - 1][2]] = [True] * (b[j + n - 1][2] - b[j][1])
    return list(dict.fromkeys(m.group(0).strip() for m in _EXCLUDED.finditer(original)
                              if any(_affirmed(t, prompt, theirs) for t in _excluded_terms(m))))


# --- what words state ---------------------------------------------------------------------------------------------------

_FIDELITY = {
    "display_concept": re.compile(r"展示|摆件|手办|装饰|(?<![A-Za-z])(?:display|decorative|showpiece)(?![A-Za-z])", re.IGNORECASE),
    "functional_concept": re.compile(r"功能|原理|原型|样机|(?<![A-Za-z])(?:functional|prototype)(?![A-Za-z])", re.IGNORECASE),
    "engineering": re.compile(r"工程(?!图)|制造|加工|量产|公差|开模|(?<![A-Za-z])(?:engineering(?!\s+drawings?)|manufactur\w*|"
                              r"machin(?:ed|ing|able)|production|tolerances?)(?![A-Za-z])", re.IGNORECASE),
}
_LENGTH = re.compile(r"\d+(?:\.\d+)?\s*(?:mm|cm|m|毫米|厘米|米|in(?:ch(?:es)?)?|英寸|ft|feet|英尺)(?![A-Za-z])|\d+\s*[x×X*]\s*\d+",
                     re.IGNORECASE)
_OVERALL = re.compile(r"整体|总体|外形|外廓|总长|总宽|总高|(?<![A-Za-z])(?:overall|total)(?![A-Za-z])", re.IGNORECASE)
_COUNT = re.compile(r"[二两三四五六七八九十百几][一二两三四五六七八九十百几]*\s*(?:个|件|只|根|颗|片|块|条|套|张|层|级|齿|孔|面|处|道|排|列)|"
                    r"(?<![A-Za-z])(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen)(?![A-Za-z])",
                    re.IGNORECASE)
_POSITION = re.compile(r"居中|对称|均布|阵列|(?<![A-Za-z])(?:cent(?:er|re)d|symmetric(?:al(?:ly)?)?|evenly\s+spaced)(?![A-Za-z])",
                       re.IGNORECASE)


def reading(topic: str, text: str) -> str | None:
    """The value of quick-choice ``topic`` that ``text`` states, else None: fidelity from its words (the latest one no
    negator governs), structure and topology as the scope reads them (a negated surface is solid; words stating both a
    solid and a surface state neither, :func:`scope.stated_topology`), scale as a stated length, deliverables as the
    resolver reads the drawings."""
    if topic == "fidelity":
        found = [(m.start(), value) for value, p in _FIDELITY.items() for m in p.finditer(text) if not _negated(text, m.start())]
        return max(found)[1] if found else None
    if topic == "structure":
        return scope.stated_structure([text])
    if topic == "topology":
        return scope.stated_topology([text])
    if topic == "scale":
        m = _LENGTH.search(text)
        return m.group(0) if m else None
    drawings = deliverables.resolve([text]).get("drawings") or {}
    return drawings["state"] if drawings.get("source") == "user_text" else None


def stated(topic: str, texts: list[str]) -> bool:
    """The person's words decide ``topic`` already (no quick choice for it)."""
    return reading(topic, "\n".join(texts)) is not None


def _values(text: str) -> list[str]:
    """The values a sentence names: numbers with their unit or count, counts in words, materials, positions."""
    return [m.group(0).strip() for p in (_NUMBER, _COUNT, _MATERIAL, _POSITION) for m in p.finditer(text)]


def _surface_ok() -> bool:
    return scope.capability("surface", [])["verdict"] != "unsupported"


# --- spans (PE-A02) -------------------------------------------------------------------------------------------------

KEPT = {"kind": "kept", "topic": "", "note": ""}
_OTHER = {"kind": "added", "topic": "other", "note": ""}
_SENTENCE_END = re.compile(r"[。！？!?；;]+|\.(?=\s|$)|\n")


def _sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence of ``text``; they cover it."""
    cuts = [0, *(m.end() for m in _SENTENCE_END.finditer(text)), len(text)]
    return [(s, e) for s, e in zip(cuts, cuts[1:]) if e > s]


def _meta(s: Mapping[str, Any]) -> dict[str, Any]:
    return {"kind": s["kind"], "topic": s.get("topic") or "", "note": s.get("note") or "",
            **({"choice": s["choice"]} if s.get("choice") else {})}


def _join(segments: Iterable[tuple[str, Mapping[str, Any]]]) -> tuple[str, list[dict[str, Any]]]:
    """(text, spans) of consecutive segments; neighbours with the same meaning merge."""
    text, out = "", []
    for piece, meta in segments:
        if not piece:
            continue
        m = _meta(meta)
        if out and _meta(out[-1]) == m:
            out[-1]["end"] += len(piece)
        else:
            out.append({"start": len(text), "end": len(text) + len(piece), **m})
        text += piece
    return text, out


def _added(piece: str, additions: list[Mapping[str, Any]], said: str, lang: str) -> dict[str, Any]:
    """What an added sentence is: the model's addition holding it (kind, topic, note), else ``added``. One stating a
    quick-choice topic is that topic's (a choice rewrites it); one naming a value the person did not state (``said``) is
    an ``assumption``, with a note naming the values when the model gave none."""
    n = _norm(piece)
    add = next((x for x in additions if (t := _norm(x["text"])) and (n in t or t in n)), {})
    topic = add.get("topic")
    if topic not in TOPICS:
        topic = (next((t for t in ("fidelity", "structure", "topology", "deliverables") if reading(t, piece) is not None), None)
                 or ("scale" if _OVERALL.search(piece) and _LENGTH.search(piece) else None)
                 or topic or ("material" if _MATERIAL.search(piece) else "dimensions" if _LENGTH.search(piece) else "other"))
    chosen = list(dict.fromkeys(v for v in _values(piece) if not _contains(said, _norm(v))))
    kind = "assumption" if chosen or add.get("kind") == "assumption" else "added"
    note = add.get("note") or (CHOSEN_VALUES_NOTE[lang].format(values=", ".join(chosen)) if chosen
                               else ASSUMED_NOTE[lang] if kind == "assumption" else "")
    return {"kind": kind, "topic": topic, "note": note}


def spans(original: str, prompt: str, additions: Iterable[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """The prompt split into ``kept`` (a matching run of at least two tokens of the original, or the whole original)
    and, sentence by sentence, what was added (:func:`_added`)."""
    a, b, runs = _runs(original, prompt)
    owner: list[dict[str, Any] | None] = [None] * len(prompt)
    for _i, j, n in runs:
        if n >= 2 or n == len(a):
            owner[b[j][1]:b[j + n - 1][2]] = [KEPT] * (b[j + n - 1][2] - b[j][1])
    adds, said, lang = list(additions), _norm(original), "zh" if _CJK.search(original) else "en"
    for s, e in _sentences(prompt):
        free = [k for k in range(s, e) if owner[k] is None]
        piece = "".join(prompt[k] for k in free)
        if any(ch.isalnum() for ch in piece):
            meta = _added(piece.strip(), adds, said, lang)
            for k in free:
                owner[k] = meta
    meta_: list[dict[str, Any]] = []
    for k, ch in enumerate(prompt):  # white space, and punctuation nobody claims, belong to what they follow
        follows = bool(meta_) and (ch.isspace() or (owner[k] is None and not ch.isalnum()))
        meta_.append(meta_[-1] if follows else owner[k] or _OTHER)
    return _join((ch, m) for ch, m in zip(prompt, meta_))[1]


_LEN_UNIT = r"(?:mm|毫米|cm|厘米|m|米)"
#: One size: a number, or an L×W(×H) chain, with a length unit per number or one after the last (not a thread or a
#: chamfer: "M6×20", "2×45°"); "80mmx40mmx80mm" is one.
_DIM = re.compile(rf"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?:\s*{_LEN_UNIT}(?![A-WYZa-wyz]))?"
                  rf"(?:\s*[x×X*]\s*\d+(?:\.\d+)?(?:\s*{_LEN_UNIT}(?![A-WYZa-wyz]))?)*(?![A-Za-z0-9°])", re.IGNORECASE)
_DIM_PART = re.compile(rf"(\d+(?:\.\d+)?)\s*({_LEN_UNIT})?", re.IGNORECASE)
_PER_MM = {"": 1, "mm": 1, "毫米": 1, "cm": 10, "厘米": 10, "m": 1000, "米": 1000}
_NUM = re.compile(r"\d+(?:\.\d+)?")


def _sizes(text: str) -> list[tuple[float, ...]]:
    """The sizes ``text`` gives, each in mm and in its order: a number with a length unit, or an L×W(×H) (a number
    without its own unit takes the next one, else mm, the project units)."""
    out: list[tuple[float, ...]] = []
    for m in _DIM.finditer(text):
        parts, unit, size = _DIM_PART.findall(m.group(0)), "", []
        for n, u in reversed(parts):
            unit = u.lower() or unit
            size.insert(0, round(float(n) * _PER_MM[unit], 6))
        if unit or len(parts) > 1:
            out.append(tuple(size))
    return out


def _given(text: str) -> set[tuple[float, ...]]:
    """The sizes ``text`` states, each as one size: every group, and every run of its lone lengths in order ("长 80 mm、
    宽 40 mm、高 80 mm，板厚 5 mm" states 80×40×80) — never numbers picked out of the sentence."""
    found = _sizes(text)
    lone = [size[0] for size in found if len(size) == 1]
    return {*found, *(tuple(lone[i:j]) for i in range(len(lone)) for j in range(i + 2, len(lone) + 1))}


def _named(text: str, option: Mapping[str, str], overall: bool = False) -> tuple[bool, int]:
    """How ``text`` names a scale ``option``: (its label as written, the most numbers of a size of its label or of its
    value that ``text`` states, :func:`_given`); (False, 0): not at all. A lone length names it only in a sentence
    marked as the ``overall`` size (filed under scale): elsewhere it may be any part's length."""
    have = _given(text)
    hits = [len(size) for s in (option["label"], option["value"]) for size in _sizes(s) if size in have and (overall or len(size) > 1)]
    return _norm(option["label"]) in _norm(text), max(hits, default=0)


def _added_texts(prompt: str, spans_: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """Each added span's text, and whether it is filed under scale (the model, or its overall-size words, mark it)."""
    return [(prompt[s["start"]:s["end"]], s.get("topic") == "scale") for s in spans_ if s["kind"] != "kept"]


def _stated_option(prompt: str, spans_: list[dict[str, Any]], options: Iterable[Mapping[str, str]]) -> Mapping[str, str] | None:
    """The scale option the prompt states now: the one an added span names most specifically (the person's words state
    no size, else there is no scale choice); none when two tie."""
    opts, added = list(options), _added_texts(prompt, spans_)
    keys = [max((_named(t, o, overall) for t, overall in added), default=(False, 0)) for o in opts]
    best = max(keys, default=(False, 0))
    return opts[keys.index(best)] if any(best) and keys.count(best) == 1 else None


def _option_mm(option: Mapping[str, str] | None) -> list[float]:
    """The lengths (mm) a scale option names: its value's, else its label's; at most three."""
    return [n for size in _sizes(option["value"]) or _sizes(option["label"]) for n in size][:3] if option else []


def _text_size(added: list[tuple[str, bool]], declared: Iterable[float]) -> tuple[float, ...] | None:
    """The one overall size the added sentences state where the model marks it so: its ``declared`` size where they
    state it (a group or its lone lengths in order), else the one L×W×H group (D5) of those filed under scale; None for
    none or several. A size in another sentence may be a component's: it is never read as the overall size."""
    size = tuple(round(float(n), 6) for n in declared)
    if size and any(size in _given(t) for t, _ in added):
        return size
    groups = {g for t, overall in added if overall for g in _sizes(t) if len(g) == 3}
    return groups.pop() if len(groups) == 1 else None


def _scale_options(prompt: str, spans_: list[dict[str, Any]], options: list[dict[str, str]],
                   declared: Iterable[float]) -> list[dict[str, str]]:
    """The scale options, led by the size the text states (:func:`_text_size`) when the added sentences name none of
    them: the model's own suggestion, so text, preview, scope and chip name that size and a choice rewrites its
    sentence (RC-06 D11; the text wins over a declared size it does not state)."""
    added = _added_texts(prompt, spans_)
    size = _text_size(added, declared)
    if size is None or any(any(_named(t, o, overall)) for t, overall in added for o in options):
        return options
    shown = "×".join(f"{n:g}" for n in size) + " mm"
    return [{"value": shown, "label": shown}, *options]


def _affects(prompt: str, spans_: list[dict[str, Any]], topic: str, stated: Mapping[str, str] | None) -> list[int]:
    """The added spans a choice of ``topic`` rewrites: that topic's; for scale also those naming ``stated``, the option
    the prompt states (its own size is one, :func:`_scale_options`; its other sizes stay), so that one size remains."""
    return [i for i, s in enumerate(spans_) if s["kind"] != "kept"
            and (s["topic"] == topic or stated is not None and any(_named(prompt[s["start"]:s["end"]], stated)))]


# --- the model ------------------------------------------------------------------------------------------------------

SYSTEM = """You make a CAD request specific before the person sends it. You never send it and never answer it.
Return one JSON object shaped by the schema.
1. Copy every sentence of "request" into "prompt" unchanged and in its order: every number with its unit, name, id,
   material and every negation ("no …", "without …", "不要 …") exactly as written. Never drop, change or contradict it.
2. Then add short sentences in the request's "language" that make it specific along this checklist: purpose and
   fidelity; one part or an assembly and its parts; solid or open surface; key dimensions and overall size; appearance;
   material (only when it matters); deliverables; exclusions and constraints. One sentence per topic; skip a topic the
   request already settles. Structure: a whole product (a ship, a drone, a lamp) the request does not ask to be one
   piece is an assembly of its minimal physical components (e.g. a ship: hull, deck, cabin / superstructure,
   optionally a propeller); one part of a product (a hull, a boat shell) or one-piece / ornament words stay one part.
3. List every added sentence in "additions" exactly as it appears in "prompt": kind "assumption" when it names a value
   you chose (a size, count, material or position), "added" when the request or the context implies it; its topic;
   note = why, in a few words.
4. Never invent ids, part numbers, names, files or references. Stay inside "capabilities": "operations" are the
   geometry operations, "pipeline" the stages of this system (read, spec, assembly, check, drawings, export, delivery)
   with their state, "needs" the stages this request uses. Something the request needs that cannot be built goes into
   "warnings" instead of the prompt; a doubt whether a stage can do what the request asks goes into "capability_gaps"
   (the stage, missing or unknown, why), never into "warnings".
5. "references" are the files and objects the person attached, each with "read_state": exists (only known to exist),
   metadata (its name and kind are known, its content not read yet) or content ("summary" is what an extraction read
   from it). A listed file is attached: never say no file was provided; say what is not read yet. Its content is only
   what "summary" says.
6. scope_preview: what the prompt now asks; product_intent: whole_product, part or one_piece by the rule in 2;
   scale_mm: the overall size (L, W, H in mm) your prompt states in its own sentence, listed with topic "scale" — only
   a size the request or a reference "summary" states; never write a guessed overall size into the prompt.
   scale_options: two or three plausible overall sizes of this object as short labels in the request's language, the
   one your prompt uses first (a guess belongs here: the person may choose it).
7. When "missing_facts" is given, your previous prompt changed, dropped or contradicted these words of the request:
   copy them exactly and do not contradict them this time."""

_ADDITION = {"type": "object", "additionalProperties": False, "required": ["text", "kind", "topic", "note"],
             "properties": {"text": {"type": "string"}, "kind": {"type": "string", "enum": ["added", "assumption"]},
                            "topic": {"type": "string", "enum": list(ADDITION_TOPICS)}, "note": {"type": "string"}}}
OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["prompt", "additions", "scope_preview", "scale_options", "warnings", "capability_gaps"],
    "properties": {
        "prompt": {"type": "string"},
        "additions": {"type": "array", "items": _ADDITION},
        "scope_preview": {
            "type": "object", "additionalProperties": False,
            "required": ["fidelity", "product_intent", "structure", "components", "topology", "scale_mm", "scale_basis"],
            "properties": {
                "fidelity": {"type": "string", "enum": list(scope.FIDELITIES)},
                "product_intent": {"type": "string", "enum": list(scope.PRODUCT_INTENTS)},
                "structure": {"type": "string", "enum": list(scope.STRUCTURES)},
                "components": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["name", "role", "count"],
                    "properties": {"name": {"type": "string"}, "role": {"type": "string"}, "count": {"type": "integer"}}}},
                "topology": {"type": "string", "enum": list(scope.TOPOLOGIES)},
                "scale_mm": {"type": "array", "items": {"type": "number"}},
                "scale_basis": {"type": "string"}}},
        "scale_options": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["value", "label"],
            "properties": {"value": {"type": "string"}, "label": {"type": "string"}}}},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "capability_gaps": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["capability", "state", "note"],
            "properties": {"capability": {"type": "string", "enum": list(PIPELINE_STAGES)},
                           "state": {"type": "string", "enum": ["missing", "unknown"]}, "note": {"type": "string"}}}},
    },
}


def _reply(data: Any) -> dict[str, Any] | None:
    """The model's reply, cleaned (None when unusable)."""
    if not isinstance(data, dict) or not isinstance(data.get("prompt"), str) or not data["prompt"].strip():
        return None
    adds = [{"text": str(a["text"]).strip(), "kind": a.get("kind") if a.get("kind") in ("added", "assumption") else "added",
             "topic": a.get("topic") if a.get("topic") in ADDITION_TOPICS else "other", "note": str(a.get("note") or "")[:200]}
            for a in data.get("additions") or [] if isinstance(a, dict) and str(a.get("text") or "").strip()]
    options = [{"value": str(o["value"])[:40], "label": str(o.get("label") or o["value"])[:80]}
               for o in data.get("scale_options") or [] if isinstance(o, dict) and str(o.get("value") or "").strip()]
    gaps = [{"capability": g["capability"], "state": g.get("state") if g.get("state") == "missing" else "unknown",
             "note": str(g.get("note") or "")[:200]}
            for g in data.get("capability_gaps") or [] if isinstance(g, dict) and g.get("capability") in PIPELINE_STAGES]
    return {"prompt": data["prompt"].strip(), "additions": adds[:20],
            "scope_preview": data.get("scope_preview") if isinstance(data.get("scope_preview"), dict) else {},
            "scale_options": list({o["value"]: o for o in options}.values())[:3],
            "warnings": [str(w)[:300] for w in data.get("warnings") or [] if str(w).strip()][:5],
            "capability_gaps": list({g["capability"]: g for g in gaps}.values())}


def _rewrite(tracer: Any, provider: Any, original: str, payload: dict[str, Any], lang: str) -> tuple[dict[str, Any] | None, list[str]]:
    """(reply, warnings): at most two model calls (``tracer`` keeps their records); the second lists what the first
    lost. None: keep the original (the warnings say why)."""
    from ..ai.providers.base import Message, ProviderError

    missing: list[str] = []
    for _ in range(2):
        body = {**payload, **({"missing_facts": missing} if missing else {})}
        try:
            res = tracer.model_call(provider, purpose=PURPOSE, system=SYSTEM, system_version=SCHEMA,
                                    messages=[Message(role="user", content=json.dumps(body, ensure_ascii=False))],
                                    json_schema=OUTPUT_SCHEMA, schema_name="prompt_enhancement", timeout_s=TIMEOUT_S)
        except ProviderError as exc:
            from .ai import public_message  # F-P1: the requester reads it: never a key's variable or a server setting

            raise AppError(503, "ai_unavailable", "the AI model could not be reached",
                           {"reason": exc.code, "detail": public_message(exc.code, exc.message)}) from None
        reply = _reply(res.data)
        missing = lost(original, reply["prompt"]) if reply else []
        if reply and not missing:
            return reply, []
    return None, [FALLBACK_WARNING[lang].format(facts=", ".join(missing[:6])) if missing else UNUSABLE_WARNING[lang]]


#: Spec versions whose content is usable, and source read states that mean its content was read (source_reader).
_USABLE_SPEC = ("ready", "needs_answers")
_READ = ("read", "partial")


def _extraction(db: Session, project_id: uuid.UUID, ref: Mapping[str, Any]) -> str | None:
    """What an earlier spec extraction read of a referenced file version (the latest usable spec version whose source
    manifest has it read, or partly read) or what a referenced spec version holds: its summary, labelled; None when
    nothing was read (C41: the enhancer is told what is known, never handed the whole drawing)."""
    try:
        oid = uuid.UUID(str(ref.get("object_id")))
    except ValueError:
        return None
    read: str | None = None
    if ref.get("kind") == "engineering_spec_version":
        v = db.get(EngineeringSpecVersion, oid)
        v = v if v is not None and v.project_id == project_id and v.status in _USABLE_SPEC else None
    elif ref.get("kind") == "file_version":
        rows = db.scalars(select(EngineeringSpecVersion).where(
            EngineeringSpecVersion.project_id == project_id, EngineeringSpecVersion.status.in_(_USABLE_SPEC),
            EngineeringSpecVersion.sources.contains([{"file_version_id": str(oid)}]))
            .order_by(EngineeringSpecVersion.created_at.desc()).limit(20)).all()
        v, read = next(((v, s.get("read_status")) for v in rows for s in v.sources or []
                        if s.get("file_version_id") == str(oid) and s.get("read_status") in _READ), (None, None))
    else:
        return None
    if v is None:
        return None
    spec, content = db.get(EngineeringSpec, v.spec_id), v.content or {}
    label = f"SP-{spec.number if spec else '?'} v{v.version_no} ({v.status}" + (f"; this file {read}" if read else "")
    return (f"{label}; {len(content.get('definitions') or [])} definitions): "
            + " ".join(str(content.get("summary") or "").split())[:1500])


def _reference(db: Session, project_id: uuid.UUID, r: Mapping[str, Any]) -> dict[str, Any]:
    """One reference as the model reads it (C41): what it is, the exact file version, and ``read_state`` — content
    (``summary``: what an extraction read), metadata (``about``: its name and kind) or exists."""
    out = {k: r.get(k) for k in ("kind", "title", "version_label", "object_id", "file_kind") if r.get(k)}
    if r.get("kind") == "file_version":
        out["file_version_id"] = r.get("object_id")
    if summary := _extraction(db, project_id, r):
        return {**out, "read_state": "content", "summary": summary}
    known = r.get("summary") or r.get("file_kind")
    return {**out, "read_state": "metadata" if known else "exists", **({"about": r["summary"]} if r.get("summary") else {})}


def _model_input(db: Session, conv: AiConversation, text: str, target: dict | None, references: list[dict], lang: str,
                 new_object: bool) -> dict[str, Any]:
    """The conversation's recent context, the target and references (what each is and what was read of it), project
    defaults and the capability tables: geometry operations and the pipeline with this request's needs (data, not
    orders)."""
    from ..cad import capabilities

    recent = db.scalars(select(AiMessage).where(AiMessage.conversation_id == conv.id, AiMessage.text != "")
                        .order_by(AiMessage.seq.desc()).limit(CONTEXT_MESSAGES)).all()
    files = _files([target, *references])
    needs = _needs(text, files, reading("structure", text), deliverables.resolve([text], new_object=new_object))
    return {"request": text, "language": lang,
            "conversation": [{"role": m.role, "text": m.text[:400]} for m in reversed(recent)],
            "target": _reference(db, conv.project_id, target) if target else None,
            "references": [_reference(db, conv.project_id, r) for r in references][:10],
            "project_defaults": {"units": "mm", "deliverables": sorted(deliverables.PROJECT_DEFAULT) if new_object else []},
            "capabilities": {"operations": sorted(capabilities._op_types()), "surface_bodies": _surface_ok(),
                             "pipeline": capabilities.pipeline(), "needs": needs}}


# --- scope preview and quick choices ----------------------------------------------------------------------------------

#: Words asking for an exported file or a delivery package (a pipeline need when no negation governs them).
_EXPORT = re.compile(r"(?<![A-Za-z])(?:STEP|STP|IGES)(?![A-Za-z])|(?i:(?<![A-Za-z])(?:export|download)\w*)|导出|下载")
_DELIVERY = re.compile(r"交付|(?i:(?<![A-Za-z])deliver(?:y|ies|ables?)?(?![A-Za-z]))")


def _files(refs: Iterable[Mapping[str, Any] | None]) -> list[str]:
    """The file names of the file versions among ``refs``."""
    from .assistant_refs import file_name_of

    return [file_name_of(dict(r)) or str(r.get("title") or "") for r in refs if r and r.get("kind") == "file_version"]


def _needs(text: str, files: list[str], structure: str | None, delivered: Mapping[str, Any]) -> list[str]:
    """The pipeline stages a request uses (C42): reading its attached files (a DWG: ``read:dwg``) and extracting their
    spec, building and checking an assembly, the drawings it gets (stated or the project default), an export or a
    delivery package its words ask for (not negated)."""
    out = ["read:dwg" if any(f.lower().endswith(".dwg") for f in files) else "read", "spec"] if files else []
    out += ["assembly", "check"] if structure == "assembly" else []
    out += ["drawings"] if deliverables.wanted(delivered, "drawings") else []
    return out + [n for n, p in (("export", _EXPORT), ("delivery", _DELIVERY))
                  if any(not _negated(text, m.start()) for m in p.finditer(text))]


def _size_source(original: str, read: list[str], prompt: str, spans_: list[dict[str, Any]],
                 reply: Mapping[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    """(basis, prompt, spans) of the model's overall size (C43). Its sizes — the one its added sentences state (the
    stated scale option's lengths) and its declared ``scale_mm`` — are ``user`` when the person's words state each
    (:func:`_given`), ``drawing`` when those or the summary of a read attachment do, else ``no_source``: another length
    they state (a plate's thickness) is no source of an overall size. Without a source the added sentences a scale
    choice would rewrite (its topic's, and those naming the stated size) leave the prompt; the size stays a proposal —
    the scale options and the preview's ``declared_mm`` — until the person chooses one."""
    declared = [float(v) for v in (reply.get("scope_preview") or {}).get("scale_mm") or [] if isinstance(v, (int, float))][:3]
    options = _scale_options(prompt, spans_, list(reply.get("scale_options") or []), declared)
    stated_ = _stated_option(prompt, spans_, options)
    sizes = {tuple(_option_mm(stated_)), tuple(round(v, 6) for v in declared)} - {()}
    person = _given(original)
    basis =("no_source" if not sizes else "user" if sizes <= person
             else "drawing" if sizes <= person.union(*map(_given, read)) else "no_source")
    drop = set(_affects(prompt, spans_, "scale", stated_)) if basis == "no_source" else set()
    kept = _join((prompt[s["start"]:s["end"]], s) for i, s in enumerate(spans_) if i not in drop) if drop else (prompt, spans_)
    return basis, *kept


def _capability(prompt: str, topology: str, structure: str, delivered: Mapping[str, Any],
                basis: Mapping[str, Any]) -> dict[str, Any]:
    """The preview's capability (C42): the request's pipeline needs against the pipeline table, the model's doubts about
    a stage it needs (``capability_gaps``) counted as unknown — never ``supported`` beside a capability warning."""
    needs = _needs(prompt, list(basis.get("files") or []), structure, delivered)
    cap = scope.capability(topology, needs, structure)
    missing = {m.partition(":")[0] for m in cap["missing"]}
    doubts = [g for g in basis.get("gaps") or [] if g.get("capability") not in missing]
    unknown = list(dict.fromkeys([*cap["unknown"], *(g["capability"] for g in doubts)]))
    return {**cap, "verdict": "unknown" if cap["verdict"] == "supported" and unknown else cap["verdict"], "unknown": unknown,
            "needs": needs, "doubts": doubts, "source": PIPELINE_VERSION}


def _preview(prompt: str, draft: Mapping[str, Any], made: Mapping[str, str], new_object: bool,
             enhancement_id: str, basis: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A draft ``scope/1`` of the prompt: chosen quick choices, then what the prompt's words state, then the model's
    reading — where the model reads a new whole product, an assembly (Plan A, as ``scope.whole_product_review``).
    Words stating both a solid and an open surface, while the person has not chosen one, leave the topology to the
    model's reading and are listed as ``topology_conflict`` ({kind: [words]}): the chip shows nothing chosen and a
    warning asks (AC34). ``basis`` (the enhancement's: attached file names, the model's capability doubts, where an
    overall size can come from) decides the capability (:func:`_capability`) and the scale's ``basis`` / ``adopted``:
    a size with no source is a proposal (``declared_mm``), never adopted until the person chooses one (C43)."""
    basis = basis or {}
    texts = [prompt]

    def pick(key: str, allowed: tuple[str, ...], fallback: str) -> str:
        return draft[key] if draft.get(key) in allowed else fallback

    fidelity = made.get("fidelity") or reading("fidelity", prompt) or pick("fidelity", scope.FIDELITIES, "functional_concept")
    intent = draft.get("product_intent") if draft.get("product_intent") in scope.PRODUCT_INTENTS else None
    structure = (made.get("structure") or reading("structure", prompt)
                 or ("assembly" if intent == "whole_product" and new_object else pick("structure", scope.STRUCTURES, "single_part")))
    topology = made.get("topology") or reading("topology", prompt) or pick("topology", scope.TOPOLOGIES, "solid")
    conflict: dict[str, list[str]] = {}
    for kind, words in [] if made.get("topology") else scope.topology_words(texts):
        conflict.setdefault(kind, []).append(words)
    size = [float(v) for v in draft.get("scale_mm") or [] if isinstance(v, (int, float)) and v > 0][:3]
    components = [{"name": str(c["name"])[:80], "role": str(c.get("role") or "")[:80], "count": c["count"] if isinstance(c.get("count"), int) and c["count"] > 0 else 1,
                   "separate": structure == "assembly", "basis": ""}
                  for c in draft.get("components") or [] if isinstance(c, dict) and str(c.get("name") or "").strip()][:20]
    source = "user" if made.get("scale") else str(basis.get("size") or "no_source")  # a chosen size is the person's
    adopted = source != "no_source"
    delivered = deliverables.resolve(texts, choices={"drawings": made["deliverables"]} if made.get("deliverables") else None,
                                     new_object=new_object and topology != "surface")  # as scope.declare
    return {"fidelity": fidelity, "fidelity_basis": "", "product_intent": intent, "structure": structure, "structure_basis": "",
            "components": components, "topology": topology,
            "scale": {"overall_mm": size if adopted and not made.get("scale") else [], "basis": source, "adopted": adopted,
                      "note": str(draft.get("scale_basis") or "")[:200], **({"declared_mm": size} if size and not adopted else {})},
            "deliverables": delivered,
            "names": {"assembly": None, "parts": {}}, "reuse": [], "reuse_only": False, "omitted": [], "assumptions": [],
            "capability": _capability(prompt, topology, structure, delivered, basis), "enhancement_id": enhancement_id,
            **({"topology_conflict": {k: list(dict.fromkeys(w)) for k, w in conflict.items()}} if len(conflict) > 1 else {})}


def _options(topic: str, scale_options: list[dict[str, str]], locale: str) -> list[dict[str, str]]:
    if topic == "scale":
        return scale_options
    if topic == "topology" and not _surface_ok():
        return []
    return [{"value": v, "label": label} for v, label in LABELS[locale][topic].items()]


def _current(topic: str, preview: Mapping[str, Any], stated: Mapping[str, str] | None) -> str:
    """The option the prompt states now (the chip shown selected); scale: ``stated`` (:func:`_stated_option`), else ""
    (none yet); topology: "" while its words conflict (:func:`_preview`)."""
    if topic == "topology" and preview.get("topology_conflict"):
        return ""
    if topic == "deliverables":
        return "excluded" if (preview["deliverables"].get("drawings") or {}).get("state") == "excluded" else "included"
    if topic == "scale":
        return (stated or {}).get("value", "")
    return str(preview[topic])


def _with_choices(prompt: str, spans_: list[dict[str, Any]], preview: dict[str, Any],
                  choices: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``choices`` with the value the prompt states and the spans each rewrites (``preview``: the model's draft, its
    declared size, none once the person chose a size; scale options: :func:`_scale_options`); the preview's overall
    size is the stated option's (its lengths, when it gives some), else none yet, with the model's declared size as
    ``declared_mm`` when that differs."""
    declared = preview["scale"].get("declared_mm") or preview["scale"]["overall_mm"]
    out = []
    for c in choices:
        options, stated = c["options"], None
        if c["id"] == "scale":
            options = _scale_options(prompt, spans_, c["options"], declared)
            stated = _stated_option(prompt, spans_, options)
        out.append({**c, "options": options, "default": _current(c["id"], preview, stated),
                    "affects": _affects(prompt, spans_, c["id"], stated)})
    if scale := next((c for c in out if c["id"] == "scale"), None):
        o = next((o for o in scale["options"] if o["value"] == scale["default"]), None)
        shown = _option_mm(o)
        kept = {k: v for k, v in preview["scale"].items() if k != "declared_mm"}  # basis, adopted
        preview["scale"] = {**kept, "overall_mm": shown, "note": o["label"] if o else kept["note"],
                            **({"declared_mm": declared} if declared and declared != shown else {})}
    return out


def _choices(original: str, reply: Mapping[str, Any], prompt: str, preview: dict[str, Any], spans_: list[dict[str, Any]],
             locale: str) -> list[dict[str, Any]]:
    """At most :data:`MAX_CHOICES` quick choices, in :data:`TOPICS` order, for what the person's words leave open (or,
    for the topology, what the prompt's words contradict), each defaulting to the value the prompt states."""
    out: list[dict[str, Any]] = []
    for topic in TOPICS:
        if len(out) >= MAX_CHOICES:
            break
        if stated(topic, [original]) and not (topic == "topology" and preview.get("topology_conflict")):
            continue
        options = _options(topic, list(reply.get("scale_options") or []), locale)
        if len(options) >= 2:
            out.append({"id": topic, "question": QUESTIONS[locale][topic], "options": options})
    return _with_choices(prompt, spans_, preview, out)


def _warnings(preview: Mapping[str, Any], extra: Iterable[str], lang: str) -> list[str]:
    """The model's notes, then what the preview itself says: a topology conflict, and the capability on the same basis
    as its verdict — what is missing (cannot be built / delivered) and what is not confirmed (with the model's reason)."""
    cap = preview["capability"]
    missing = [m for m in cap["missing"] if not str(m).startswith("feature:")]
    quote, sep = ("“{}”", "；") if lang == "zh" else ('"{}"', "; ")
    said = sep.join(f"{', '.join(quote.format(w) for w in words)} → {LABELS[lang]['topology'].get(kind, kind)}"
                    for kind, words in (preview.get("topology_conflict") or {}).items())
    why = {g["capability"]: g.get("note") for g in cap.get("doubts") or []}
    open_ = ", ".join(f"{u} ({why[u]})" if why.get(u) else u for u in cap.get("unknown") or [])
    lack = (UNSUPPORTED_WARNING if cap["verdict"] == "unsupported" else PARTIAL_WARNING)[lang]
    return list(dict.fromkeys([*extra, *([TOPOLOGY_CONFLICT_WARNING[lang].format(said=said)] if said else []),
                               *([lack.format(missing=", ".join(missing))] if missing else []),
                               *([UNKNOWN_WARNING[lang].format(unknown=open_)] if open_ else [])]))


# --- endpoints ------------------------------------------------------------------------------------------------------


def _out(row: AiEnhancement) -> dict[str, Any]:
    r = row.result or {}
    return {"schema": SCHEMA, "id": str(row.id), "parent_id": r.get("parent_id"), "conversation_id": str(row.conversation_id),
            "original": row.original, **{k: r.get(k) for k in ("prompt", "spans", "choices", "scope_preview", "warnings", "model")},
            # C40: the exact references it was made with (a send compares its own with them)
            "target_key": r.get("target_key"), "reference_keys": list(r.get("reference_keys") or [])}


def enhance(db: Session, user: User, conversation_id: uuid.UUID, *, text: str, target_key: Any, reference_keys: Any,
            locale: str | None) -> dict[str, Any]:
    """POST /ai/conversations/{id}/enhance. Writes one enhancement record and its model calls (the caller commits);
    sends nothing. The reads are committed before the model is called, so no database connection waits on it; a failed
    call is recorded (and committed) before the 503. The references are named exactly (C40): omitted keys — "the
    composer's", empty in a conversation the composer has not added its attachments to yet — are 409
    ``refs_not_normalized``; ``target_key`` null and ``reference_keys`` [] say "none"."""
    from ..ai import retry
    from ..ai.providers.base import ProviderError
    from ..ai.trace import Tracer
    from . import ai as ai_svc
    from . import assistant as asst

    conv, _ = asst.load_conversation(db, user, conversation_id)
    asst.require_open(conv)
    features.require_enabled("prompt_enhancer")
    text = (text or "").strip()
    if not text:
        raise AppError(422, "text_required", "write what you need")
    if target_key is asst.UNSET or reference_keys is asst.UNSET:
        raise conflict("refs_not_normalized", "an enhancement names its exact references: add the attachments to the "
                       "conversation, then send target_key and reference_keys (null / [] for none)")
    target, references, _ = asst._request_refs(conv, target_key, reference_keys)
    lang = "zh" if _CJK.search(text) else "en"
    locale = locale if locale in LABELS else lang
    new_object = (target or {}).get("kind") not in ("part_revision", "cad_selection", "assembly_revision")
    payload = _model_input(db, conv, text, target, references, lang, new_object)
    read = [r["summary"] for r in [payload["target"], *payload["references"]] if r and r.get("summary")]
    try:
        provider, cfg = ai_svc.provider_for(db, PURPOSE, None)
    except ProviderError as exc:
        raise AppError(503, "ai_unavailable", "no AI model is usable for the prompt enhancer; configure one under model settings",
                       {"reason": exc.code, "detail": ai_svc.public_message(exc.code, exc.message)}) from None  # F-P1
    db.commit()  # the reads are done: no connection is held while the model runs
    eid = uuid.uuid4()  # the enhancement's id, also the root of its model calls
    tracer = Tracer(limits=retry.CallLimits(deadline=time.monotonic() + 2 * TIMEOUT_S, deadline_kind="tool"))
    try:
        with call_identity.scope(call_identity.CallIdentity(request_kind="prompt_enhancement", root_request_id=eid, execution_policy=None)):
            reply, warnings = _rewrite(tracer, provider, text, payload, lang)
    except AppError as exc:
        ai_svc.record_calls(db, tracer.calls, None)
        from . import outcomes

        # scoring E1: the failed enhancement's end as one outcome row, identified by its first call (guarded; none when no call)
        outcomes.write_enhancement(db, root_request_id=eid, project_id=conv.project_id, requester_id=user.id,
                                   error={"code": exc.code, "details": exc.details})
        db.commit()
        raise
    ai_svc.record_calls(db, tracer.calls, None)  # each call with its tokens: its cost
    model = {"purpose": PURPOSE, "label": cfg.label if cfg else "simulated", "model_id": provider.model_id,
             "simulated": cfg is None, "calls": [{"id": c.id, "status": c.status, "tokens_in": c.tokens_in,
                                                   "tokens_out": c.tokens_out, "latency_ms": c.latency_ms} for c in tracer.calls]}
    prompt = reply["prompt"] if reply else text
    spans_ = spans(text, prompt, reply["additions"] if reply else ())
    size, prompt, spans_ = _size_source(text, read, prompt, spans_, reply) if reply else ("no_source", prompt, spans_)
    basis = {"files": _files([target, *references]), "size": size, "gaps": (reply or {}).get("capability_gaps") or []}
    preview = _preview(prompt, (reply or {}).get("scope_preview") or {}, {}, new_object, str(eid), basis)
    notes = [*warnings, *(reply or {}).get("warnings", [])]  # the fallback's and the model's; capability ones are recomputed
    result = {"prompt": prompt, "spans": spans_, "choices": _choices(text, reply, prompt, preview, spans_, locale) if reply else [],
              "scope_preview": preview, "warnings": _warnings(preview, notes, lang), "notes": notes, "model": model,
              "parent_id": None, "choices_made": {}, "locale": locale, "lang": lang, "new_object": new_object,
              "draft": (reply or {}).get("scope_preview") or {}, "target_key": (target or {}).get("key"),
              "reference_keys": [r.get("key") for r in references], "basis": basis}
    row = AiEnhancement(id=eid, conversation_id=conv.id, user_id=user.id, original=text, result=result)
    db.add(row)
    db.flush()
    from . import outcomes

    outcomes.write_enhancement(db, root_request_id=eid, project_id=conv.project_id, requester_id=user.id, enhancement_id=eid)  # scoring E1
    return _out(row)


def _load(db: Session, user: User, enhancement_id: uuid.UUID) -> AiEnhancement:
    from . import assistant as asst

    row = db.get(AiEnhancement, enhancement_id)
    if row is None or row.user_id != user.id:
        raise not_found("enhancement")
    asst.load_conversation(db, user, row.conversation_id)  # still the owner's and still visible
    return row


def choose(db: Session, user: User, enhancement_id: uuid.UUID, *, choice_id: str, value: str) -> dict[str, Any]:
    """POST /ai/enhancements/{id}/choose: the sentences of that quick choice's topic replaced by the chosen value's
    sentence (appended when the prompt has none), everything else unchanged; a new record with ``parent_id``."""
    from . import assistant as asst

    row = _load(db, user, enhancement_id)
    asst.require_open(db.get(AiConversation, row.conversation_id))
    features.require_enabled("prompt_enhancer")
    r = row.result or {}
    choice = next((c for c in r.get("choices") or [] if c["id"] == choice_id), None)
    option = next((o for o in (choice or {}).get("options") or [] if o["value"] == value), None)
    if choice is None or option is None:
        raise AppError(422, "choice_invalid", "no such quick choice or option on this enhancement",
                       {"choices": {c["id"]: [o["value"] for o in c["options"]] for c in r.get("choices") or []}})
    lang, locale, old = r["lang"], r["locale"], r["prompt"]
    say = SENTENCES[lang]
    if choice_id == "scale":  # the sentence carries the size: the value too when it has numbers the label lacks
        said = _NUM.findall(option["label"])
        sentence = say["scale_value" if any(n not in said for n in _NUM.findall(option["value"])) else "scale"].format(**option)
    else:
        sentence = say[choice_id][value]
    meta = {"kind": "added", "topic": choice_id, "note": CHOSEN_NOTE[locale].format(label=option["label"]), "choice": choice_id}
    affected = set(choice["affects"])  # as the record states them for its prompt
    segments: list[tuple[str, Mapping[str, Any]]] = []
    for i, s in enumerate(r["spans"]):
        piece = old[s["start"]:s["end"]]
        if i not in affected:
            segments.append((piece, s))
        elif i == min(affected):  # the topic's first sentence becomes the chosen one (its trailing space kept), others go
            segments.append((sentence + piece[len(piece.rstrip()):], meta))
    if not affected:
        ends = old.rstrip()[-1:] in tuple("。！？!?；;.\n")
        segments.append(((("" if lang == "zh" else " ") if ends else ("。" if lang == "zh" else ". ")) + sentence, meta))
    prompt, spans_ = _join(segments)
    if gone := lost(row.original, prompt):
        raise conflict("enhancement_fact_lost", "this choice would drop or contradict what you wrote", facts=gone)
    made = {**(r.get("choices_made") or {}), choice_id: value}
    eid = uuid.uuid4()
    preview = _preview(prompt, r.get("draft") or {}, made, bool(r.get("new_object")), str(eid), r.get("basis"))
    choices = _with_choices(prompt, spans_, preview, r["choices"])
    child = AiEnhancement(id=eid, conversation_id=row.conversation_id, user_id=user.id, original=row.original, result={
        **r, "prompt": prompt, "spans": spans_, "choices": choices, "scope_preview": preview,
        "warnings": _warnings(preview, r.get("notes") or [], lang), "choices_made": made, "parent_id": str(row.id),
        "model": {**(r.get("model") or {}), "calls": []},  # no model call: the choice's own sentence
        "derived_by": {"choice_id": choice_id, "value": value}})
    db.add(child)
    db.flush()
    return _out(child)


# --- the send path ----------------------------------------------------------------------------------------------------


def _ws(text: str) -> str:
    return " ".join(text.split())


def send_fields(db: Session, user: User, conv: AiConversation, *, text: str, enhancement_id: uuid.UUID | None,
                scope_choices: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a send freezes on its request (reads only; ``{}`` without either input): ``enhancement_id``, ``suggested``
    (each added / assumed sentence of the enhancement still in the sent ``text``, unchanged — a sentence the person
    edited is theirs, a fixed quick-choice sentence their choice, a picked scale option still the model's proposal),
    ``scope_choices`` (the enhancement's chosen quick choices whose sentence is sent unchanged — edited or deleted, the
    person's words win — then the send's own, which win) and, with an enhancement, ``scope_choices_own`` (the send's own
    alone: an edit-and-rerun sends them again and derives the enhancement's anew from its text). 409
    ``feature_disabled`` for an enhancement while the feature is off (the send's own choices need no feature: scope card
    switches); 404 for another conversation's or person's enhancement."""
    if enhancement_id is None and not scope_choices:
        return {}
    out: dict[str, Any] = {}
    choices: dict[str, Any] = {}
    own = {k: v for k, v in (scope_choices or {}).items() if v}
    if enhancement_id is not None:
        features.require_enabled("prompt_enhancer")
        row = db.get(AiEnhancement, enhancement_id)
        if row is None or row.conversation_id != conv.id or row.user_id != user.id:
            raise not_found("enhancement")
        r = row.result or {}
        prompt, sent, spans_ = r.get("prompt") or "", _ws(text), r.get("spans") or []

        def sentences(s: Mapping[str, Any]) -> list[str]:
            piece = prompt[s["start"]:s["end"]]
            return [x for a, b in _sentences(piece) if len(x := piece[a:b].strip()) >= 2]

        held = {s["choice"] for s in spans_ if s.get("choice") and all(_ws(x) in sent for x in sentences(s))}
        made = {k: v for k, v in (r.get("choices_made") or {}).items() if k in held}
        choices = {k: made[k] for k in scope.CHOSEN if made.get(k)}
        if made.get("deliverables"):
            choices["deliverables"] = {"drawings": made["deliverables"]}
        suggested = [x for s in spans_ if s.get("kind") in ("added", "assumption") and (not s.get("choice") or s["choice"] in PROPOSED)
                     for x in sentences(s) if _ws(x) in sent]
        out = {"enhancement_id": str(row.id), "suggested": list(dict.fromkeys(suggested)), "scope_choices_own": own}
    delivered = {**(choices.get("deliverables") or {}), **(own.get("deliverables") or {})}
    choices.update({k: v for k, v in own.items() if k != "deliverables"})
    if delivered:
        choices["deliverables"] = delivered
    if choices:
        out["scope_choices"] = choices
    return out


def reference_drift(db: Session, fields: Mapping[str, Any], target: Mapping[str, Any] | None,
                    references: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """C40 (AC35-P5): how the send's references (its target among them, after attachment binding) differ from those its
    enhancement was made with — ``{"enhancement_reference_drift": {added, removed}}`` (keys), frozen on the request and
    the enhancement's accepted record; ``{}`` when they are the same or nothing was enhanced."""
    row = db.get(AiEnhancement, uuid.UUID(fields["enhancement_id"])) if fields.get("enhancement_id") else None
    if row is None:
        return {}
    r = row.result or {}
    made = [k for k in [r.get("target_key"), *(r.get("reference_keys") or [])] if k]
    sent = [k for k in [(target or {}).get("key"), *(x.get("key") for x in references)] if k]
    added, removed = [k for k in sent if k not in made], [k for k in made if k not in sent]
    return {"enhancement_reference_drift": {"added": added, "removed": removed}} if added or removed else {}


def mark_sent(db: Session, fields: Mapping[str, Any], *, message_seq: int, text: str) -> None:
    """Record on the enhancement what the send carried (the latest send of it wins)."""
    if fields.get("enhancement_id"):
        row = db.get(AiEnhancement, uuid.UUID(fields["enhancement_id"]))
        if row is not None:
            row.accepted = {"message_seq": message_seq, "prompt_sent": text, "suggested": fields.get("suggested") or [],
                            "scope_choices": fields.get("scope_choices") or {},
                            **({"reference_drift": d} if (d := fields.get("enhancement_reference_drift")) else {})}


# --- simulated model (deterministic) ----------------------------------------------------------------------------------

_SIM_SCALE = {"zh": [{"value": "desk", "label": "约 300 mm 长（桌面模型）"}, {"value": "large", "label": "约 1200 mm 长（大型展示件）"}],
              "en": [{"value": "desk", "label": "about 300 mm long (desk model)"},
                     {"value": "large", "label": "about 1200 mm long (large display piece)"}]}


def _simulated(req: Any) -> dict[str, Any]:
    """The labelled simulated model: the request unchanged, then one assumption sentence per open topic among fidelity,
    structure and scale (the quick choices' own sentences)."""
    body = json.loads(req.last_user_text)
    text, lang = str(body["request"]), body.get("language") if body.get("language") in SENTENCES else "en"
    say, open_ = SENTENCES[lang], [t for t in TOPICS if not stated(t, [text])]
    adds = []
    for topic, value in (("fidelity", "display_concept"), ("structure", "single_part")):
        if topic in open_:
            adds.append({"text": say[topic][value], "kind": "assumption", "topic": topic, "note": "simulated default"})
    if "scale" in open_:
        adds.append({"text": say["scale"].format(label=_SIM_SCALE[lang][0]["label"]), "kind": "assumption", "topic": "scale",
                     "note": "simulated default"})
    prompt = text + ("\n" + ("" if lang == "zh" else " ").join(a["text"] for a in adds) if adds else "")
    return {"prompt": prompt, "additions": adds,
            "scope_preview": {"fidelity": "display_concept", "product_intent": "part",
                              "structure": scope.stated_structure([text]) or "single_part",
                              "components": [], "topology": "surface" if scope.asks_surface([text]) else "solid",
                              "scale_mm": [300.0] if "scale" in open_ else [], "scale_basis": "simulated default"},
            "scale_options": _SIM_SCALE[lang], "warnings": []}


register_responder(PURPOSE, _simulated)
