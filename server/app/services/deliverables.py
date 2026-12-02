"""The one deliverables resolver of a request (task 11-05-intent-scope-delivery, parent design §3; IS-R04, RD-A05).

What a request delivers besides its model — ``drawings``, a ``process`` plan, a ``quote`` — is decided once, for parts
and assemblies alike, in this order:

1. a structured choice (a composer chip or an enhanced prompt: ``choices[item] = "included" | "excluded"``) wins;
2. else the person's own words, parsed deterministically in Chinese and English. A statement is the item's noun
   (图纸 / 工程图, 工艺路线 / 工艺卡, 报价, drawing, process plan, quote …) governed by a production verb right before it
   (出 / 生成 / 做 / 给 / 提供 / 编制, produce / make / create / include …; a list such as "给出工艺和报价" shares the verb)
   — an inclusion — unless a negator governs it: one ending at most :data:`WINDOW` characters before the verb in the
   same clause ("这次不要帮我出图纸"), right before the noun or its list ("不考虑工艺", "明确排除图纸、工艺、报价" — the
   排除 / 去掉 family only so, never a verb further on: "排除干涉后出图" asks for drawings —, "no need for a drawing"), or
   after the noun or the list it ends ("图纸以后再说", "图纸、工艺、报价都不要", "图纸除外", "drawings later"). "只要模型" /
   "model only" excludes drawings, also with a 装配 / 零件 / 整体 qualifier ("只需要装配STEP"). A bare mention is no statement: "孔位和图纸一致",
   "consistent with the drawing I attached", "with drawings", "以及图纸" neither include nor exclude, and neither do
   "只要模型能3D打印就行" (a condition), "图纸不出错" or "the only model". Across the texts (oldest first) the latest
   statement of an item decides (D4). An exclusion whose own words name some but not all of the request's
   ``components`` ("垫圈不要图纸", "不要垫圈的图纸", "no drawings for the washers" in an assembly of a shaft and washers;
   not "装配轴和两个垫圈不要图纸"; "轴承" names the bearing only, not also a shaft "轴") does not decide
   the item for the whole request: it is a note (:func:`parse`) the scope shows with its quote. Where these rules read
   no statement, the AI may point at the person's own words of the request that ask for or rule out an item (``read``:
   its ``named`` entry with a ``state``, scope.declare): each quote literally in a text is a statement there, never one
   over words the rules read a statement of the same item in;
3. else the project default (:data:`PROJECT_DEFAULT`) for a NEW object, recorded as ``default`` so it is shown as "added
   by default — remove". A change of an existing object gets no default deliverable.

AI-written text (a spec's ``deliverables``, a tool description) is never read here: only the person's text and their
choices decide (an AI reading only points at the person's words, verified literally). Pure: no database. :func:`clause`
and :func:`negation` are shared with ``services/scope.py``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any

#: The deliverables a request may add or exclude (the model itself — STEP, the BOM of an assembly — is always delivered).
ITEMS = ("drawings", "process", "quote")
#: What a new part or assembly is delivered with when the person says nothing: its engineering drawings (the shipped
#: behaviour: a single-part delivery includes its drawing, the assembly chain draws every level).
PROJECT_DEFAULT = frozenset({"drawings"})
STATES = ("included", "excluded", "default")
QUOTE_CHARS = 200
#: How far (characters, an English word counting as one) a Chinese negator may stand before the verb it governs.
WINDOW = 6

# --- the vocabulary -------------------------------------------------------------------------------------------------

_NOUNS = {
    "drawings": r"(?:(?:二维|2D|2d|平面|装配|零件|总装|部件)\s*)?(?:工程图纸?|图纸|图样|二维图|装配图|零件图|总装图)(?![标表形片像层])|"
                r"\b(?:(?:2d|engineering|technical|detail(?:ed)?|shop|assembly|part|fabrication)\s+)*drawings?\b",
    "process": r"(?:加工)?工艺(?:路线|规划|方案|流程|卡片?|文件|计划|安排|单)?(?!品|性|美|上|要求|水平)|加工(?:方案|流程|路线)|"
               r"\b(?:process|machining|manufacturing)\s+(?:plan|route|routing|sheet)s?\b",
    "quote": r"报价单?|估价单?|\b(?:quotes?|quotations?|price\s+quotes?|pricing|cost\s+estimates?)\b",
}
#: The item nouns, shared with the named review's split check (``scope.SPLIT_NOUNS``).
NOUN_PATTERNS = _NOUNS
#: A production verb and its noun written as one word ("出图", "报个价").
_FUSED = {"drawings": r"(?:出|画|绘)(?:一下|一张|一套|一份|个|张|套|份)?图(?![纸样片像标形层表])", "quote": r"(?:报|估)(?:一下|个)价"}
_VERB_ZH = (r"(?<!已)(?:生成|出具|出|画|绘制|制作|做|给出|给|提供|输出|交付|附上|附|带上|带|包含|包括|含|配上|配|加上|补上|补|编制|"
            r"制定|编写|写|列出|发|(?<![不主重])需要|(?<![不主重需])要)")
_VERB_EN = (r"produce|generate|make|create|provide|deliver|output|include|add|prepare|export|send|give|draft|draw\s+up|supply|"
            r"need|want")
_INFIX = (r"给?我们?|给?您|一下|一份|一套|一张|一个|个|份|套|张|全套|整套|所有的?|全部的?|完整的?|详细的?|正式的?|相应的?|对应的?|配套的?|最新的?|"
          r"新的?|任何|相关的?|额外的?|另外|再|也|都|"
          r"\b(?:a|an|the|its|their|full|complete|all|any|me|us|some|updated|new|matching|corresponding|also|proper|formal)\b")
#: Objects a production verb may list before the item ("出模型和图纸", "produce the model and drawings").
#: A 装配 / 零件 / 整体 qualifier of the model ("装配三维模型", "零件STEP").
_QUALIFIER = r"(?:(?:装配|零件|整体|总装)体?\s*的?\s*)?"
_OBJECT = (rf"{_QUALIFIER}(?:(?:三维|3D|3d)?\s*模型|STEP\s*文件|STEP|step)|BOM表?|物料清单|\b(?:3d\s+)?models?\b|\bstep(?:\s+files?)?\b|\bbom\b|"
           + "|".join(_NOUNS.values()))
_AND = r"和|及|以及|与|跟|、|还有|外加|加上|/|\+|,|&|\b(?:and|or|plus|as\s+well\s+as|along\s+with|together\s+with|with|including)\b"
#: The words governing a noun at the end of its clause: an optional production verb, quantity / pronoun words and
#: earlier objects of the same verb.
_HEAD = re.compile(rf"(?P<verb>{_VERB_ZH}|\b(?:{_VERB_EN})\b)?\s*(?:(?:{_INFIX})\s*)*(?:(?:{_OBJECT})\s*(?:{_AND})\s*(?:(?:{_INFIX})\s*)*)*$",
                   re.IGNORECASE)

#: The negators (shared with services/scope.py): "不要 / 不用 / 不使用 / 不采用 / 不含 / 无需 / 避免 / 禁止 / 没有 …", "no / not /
#: without / avoid …" — the English one followed only by filler words ("do not use any").
_NEG_ZH = re.compile(r"(?:暂|先|也|都|就|再|还)?(?:不需要|不考虑|不打算|不需|不要|不用|不使用|不采用|不允许|不必|不想|不再|不包含|不包括|不含|不是|"
                     r"不能|不可以?|不得)|无需|无须|并非|而非|避免|禁止|严禁|没有|(?<![特区分级类辨识告])别(?![的人处])|勿|省略|省去|跳过|取消|"
                     r"暂不|先不")
#: Negators that govern only the noun (or noun list) right after them ("排除图纸", "去掉工艺和报价"), never a production
#: verb further on ("排除干涉后出图", "去掉毛刺再出图" ask for drawings).
_NEG_NOUN_ZH = re.compile(r"(?:明确)?(?:排除|剔除|去掉|去除|除去|删掉|删除)掉?\s*$")
_NEG_EN = re.compile(r"\b(?:do\s+not|does\s+not|don['’]?t|dont|doesn['’]?t|never|no\s+need\s+(?:to|for|of)|not|no|without|skip|omit|"
                     r"exclude|excluding|minus|defer|postpone|instead\s+of|rather\s+than|avoid)"
                     r"(?:\s+(?:need|want|require|to|bother|please|any|the|a|an|me|us|you|also|yet|for|have|be|it|this|use|using)\b)"
                     r"{0,4}\s*$", re.IGNORECASE)
#: Clause breaks: punctuation, a new predicate ("并出图", "and produce …") or a turn ("但", "but").
_BREAK = re.compile(rf"[。！？!?；;，,\n]|\.(?!\d)|并(?![非不没])且?|然后|但是?|不过|而且|而是|\b(?:but|however|then)\b|"
                    rf"\b(?:and|or)\b(?=\s+(?:also\s+)?(?:{_VERB_EN})\b)", re.IGNORECASE)
#: After the noun: the person's own drawing as an input ("图纸上的孔", "the drawing I attached"), never a deliverable.
_SOURCE = re.compile(r"\s*(?:上|中|里|内|所示|标注|一致|相同|保持)|['’]s\b|"
                     r"\s+(?:I|we|you)\s+(?:have\s+|had\s+)?(?:attached|provided|uploaded|sent|gave|shared)\b|"
                     r"\s+(?:attached|provided|uploaded|above|below|shown)\b", re.IGNORECASE)
_END = r"(?=\s*(?:吧|啦|哈)?\s*(?:[。！？!?；;，,.\n]|$))"
#: After the noun: deferred or declined ("图纸以后再说", "图纸就不要了", "drawings later").
_LATER = re.compile(rf"\s*(?:就|也|都|先|暂时|暂|可以)?\s*(?:(?:不要|不需要|不用|不必|不做|不出|不画|不生成|去掉|排除|删掉)了?{_END}|免了|省了|除外|"
                    r"以后再?(?:说|做|出|弄|画|生成)?|稍后|之后再?|下次|暂缓|先不|暂不|晚点|回头再)|"
                    r"\s+(?:are\s+|is\s+)?(?:not\s+(?:needed|required|wanted|necessary)|unnecessary|later|afterwards|can\s+wait)\b",
                    re.IGNORECASE)
#: After the noun: asked as well ("图纸也要", "图纸一并提供").
_ALSO = re.compile(r"\s*(?:也|都|一起|一并)\s*(?:要|需要|出|给|提供|发|交付|生成)(?!求)")
#: After a statement: the components it is for ("no drawings for the washers", "skip the drawing of the washer").
_FOR = re.compile(r"\s+(?:for|of|on)\b", re.IGNORECASE)
#: The rest of a noun list a noun starts ("、工艺、报价", ", process plans and quotes"): an after-noun statement
#: (:data:`_LATER`, :data:`_ALSO`) at its end covers every noun of the list (D4).
_TAIL = re.compile(rf"(?:\s*(?:{_AND})\s*(?:(?:{_INFIX})\s*)*(?:{_OBJECT}))*", re.IGNORECASE)
_DRAWING_WORDS = rf"(?:(?:the\s+|a\s+)?(?:{_NOUNS['drawings']}))"
#: "只要模型" / "model only" (not "一只模型飞机", "不仅要模型", "the only model", nor a list going on to drawings).
_MODEL_ONLY = re.compile(
    rf"(?:(?<![不一二两三四五六七八九十几每\d])(?:只|仅)\s*(?:要|需要|需|做|生成|建|出|交付|提供)?\s*{_QUALIFIER}(?:3D|3d|三维)?\s*(?:模型|建模|STEP|step)|"
    rf"(?<!the\s)\b(?:model[-\s]only|only\s+(?:the\s+)?(?:(?:assembly|part|whole)\s+)?(?:3d\s+)?(?:model|step)(?:\s+files?)?)\b)"
    rf"(?!\s*(?:和|及|与|、|以及|跟|加|还有|\+|/|,|&|\band\b|\bplus\b|\bwith\b)\s*{_DRAWING_WORDS})", re.IGNORECASE)
#: "只要模型能3D打印就行": "只要 … 就" with a predicate between is a condition, not "model only".
_CONDITION = re.compile(r"[^。！？!?；;，,\n]*?(?:能|可以|会|能够|是|有|没|不|满足|符合|达到|对|正确|合格|通过)[^。！？!?；;，,\n]*?(?:就|便|即可)")
_COMPILED = {item: re.compile(rf"{_FUSED[item]}|{noun}" if item in _FUSED else noun, re.IGNORECASE) for item, noun in _NOUNS.items()}
_FUSED_COMPILED = {item: re.compile(p) for item, p in _FUSED.items()}


# --- clause and negation (shared with services/scope.py) ---------------------------------------------------------------


def clause(text: str, start: int) -> int:
    """Where the clause holding ``text[start]`` begins."""
    begin = 0
    for m in _BREAK.finditer(text, 0, start):
        begin = m.end()
    return begin


def negation(prefix: str, window: int = WINDOW) -> int | None:
    """Where a negator governing the words right after ``prefix`` (their clause up to them) starts, else None: an
    English negator followed only by filler words ("do not produce", "no need for a"); a Chinese one ending at most
    ``window`` characters before them ("这次不要帮我|出图纸"; 0: right before, "不考虑|工艺"), or "不" right before ("不|出图")."""
    if m := _NEG_EN.search(prefix):
        return m.start()
    if window == 0 and (m := _NEG_NOUN_ZH.search(prefix)):  # "不排除图纸" / "不需要去掉工艺": a double negation states nothing
        return None if negation(prefix[:m.start()]) is not None else m.start()
    last = None
    for found in _NEG_ZH.finditer(prefix):
        a = found.start()
        if not (prefix[a] == "不" and 0 < a < len(prefix) - 1 and prefix[a - 1] == prefix[a + 1]):  # 要不要 / 是不是: a question
            last = found
    tail = prefix.rstrip()
    if last is not None and len(tail) - last.end() <= window:
        return last.start()
    return len(tail) - 1 if tail.endswith("不") else None


# --- statements ---------------------------------------------------------------------------------------------------


def _statement(text: str, item: str, a: int, b: int, about: re.Pattern[str] | None = None) -> tuple[int, str, str] | None:
    """(where it starts, ``included`` | ``excluded``, its words) of the item's noun at ``text[a:b]``, else None.
    ``about``: the request's component names right before the noun ("不要垫圈的图纸", "skip the washer drawing")."""
    if _SOURCE.match(text, b):
        return None
    if later := _LATER.match(text, b):
        return a, "excluded", text[a:later.end()]
    begin = clause(text, a)
    fused = _FUSED_COMPILED.get(item)
    if fused is not None and fused.fullmatch(text, a, b):
        verb, head = a, a
    else:
        at = named.start() if about is not None and (named := about.search(text, begin, a)) else a
        m = _HEAD.search(text, begin, at)
        verb, head = (m.start("verb") if m and m.group("verb") else None), (m.start() if m else at)
    neg = negation(text[begin:head if verb is None else verb], 0 if verb is None else WINDOW)
    if neg is not None:
        return begin + neg, "excluded", text[begin + neg:b]
    if verb is not None:
        return verb, "included", text[verb:b]
    end = _TAIL.match(text, b).end()  # an after-noun statement at the end of the list this noun starts
    if later := _LATER.match(text, end) if end > b else None:
        return a, "excluded", text[a:later.end()]
    if also := _ALSO.match(text, end):
        return a, "included", text[a:also.end()]
    return None


def _statements(text: str, about: re.Pattern[str] | None = None) -> list[tuple[int, str, str, str]]:
    """(start, item, state, words) of every statement of one text."""
    out = [(s[0], item, s[1], s[2]) for item, noun in _COMPILED.items() for m in noun.finditer(text)
           if (s := _statement(text, item, m.start(), m.end(), about)) is not None]
    for m in _MODEL_ONLY.finditer(text):
        rest = text[m.end():]
        if not (m.group(0).startswith("只要") and _CONDITION.match(rest)):
            out.append((m.start(), "drawings", "excluded", m.group(0)))
    return out


def _read(text: str, read: Iterable[tuple[str, str, str]], found: list[tuple[int, str, str, str]]) -> list[tuple[int, str, str, str]]:
    """The AI's readings ``(item, state, quote)`` of the person's words that are literally in ``text``, as statements
    there (start, item, state, words) — never over words the rules read a statement of the item in (``found``): the
    rules' reading of those words stands, the AI only fills words they read as no statement."""
    out = []
    for item, state, quote in read:
        at = text.find(quote) if quote else -1
        if at < 0 or item not in ITEMS or any(i == item and at < s + len(w) and s < at + len(quote) for s, i, _, w in found):
            continue
        out.append((at, item, state, quote))
    return out


def parse(texts: Iterable[str], components: Collection[str] = (),
          read: Iterable[tuple[str, str, str]] = ()) -> tuple[dict[str, tuple[str, str]], list[dict[str, Any]]]:
    """(stated, notes) of the person's own ``texts`` (oldest first): ``stated`` item → (``included`` | ``excluded``,
    the quoted words), the latest statement of an item deciding; ``notes`` ``[{item, quote, components}]``: each
    exclusion whose own words name some but not all of ``components`` (D4: shown as a scope note with its quote, it
    decides nothing for the whole request). ``read``: the AI's readings of these texts (:func:`_read`)."""
    found: dict[str, tuple[tuple[int, int], str, str]] = {}
    notes: list[dict[str, Any]] = []
    names = [c for c in dict.fromkeys(" ".join(str(c).split()) for c in components) if c]
    alts = "|".join(re.escape(c) for c in sorted(names, key=len, reverse=True))
    about = re.compile(rf"(?:(?:{alts})(?:e?s)?\s*(?:的|['’]s)?\s*(?:(?:{_AND})\s*)?)+$", re.IGNORECASE) if names else None
    read = list(read)
    for n, text in enumerate(t for t in texts if t):
        statements = _statements(text, about)
        statements += _read(text, read, statements)
        for start, item, state, words in statements:
            quote = " ".join(words.split())[:QUOTE_CHARS]
            end = start + len(words)
            # its own words: from its clause or the end of an earlier statement there ("轴要图纸|垫圈不要图纸"), with a
            # for / of phrase after it up to its clause's end or a later statement ("no drawings for the washers")
            first = max([clause(text, start), *(s + len(w) for s, *_, w in statements if s + len(w) <= start)])
            last = end
            if _FOR.match(text, end):
                brk = _BREAK.search(text, end)
                last = min([brk.start() if brk else len(text), *(s for s, *_ in statements if s >= end)])
            # the components it is about: those its words name ("不要垫圈的图纸"), else its for / of phrase, else those before it
            # ("垫圈不要图纸"; "装配轴和两个垫圈不要图纸" names every one)
            named = _named(text[start:end], names) or _named(text[end:last], names) or _named(text[first:start], names)
            if state == "excluded" and 0 < len(named) < len(names):
                # D4: not for the whole request (naming every component, or none, is); the note quotes its words
                notes.append({"item": item, "quote": " ".join(text[first:last].split())[:QUOTE_CHARS], "components": named})
            elif item not in found or (n, start) >= found[item][0]:
                found[item] = ((n, start), state, quote)
    return {item: (state, quote) for item, (_, state, quote) in found.items()}, notes


def _named(words: str, names: list[str]) -> list[str]:
    """The components ``words`` name, each by its own name: "轴承" names the bearing, not also the shaft "轴"."""
    rest, named = words.casefold(), set()
    for c in sorted(names, key=len, reverse=True):
        if c.casefold() in rest:
            named.add(c)
            rest = rest.replace(c.casefold(), "\0")
    return [c for c in names if c in named]


def resolve(texts: Iterable[str], *, choices: Mapping[str, Any] | None = None, new_object: bool = True,
            components: Collection[str] = (), read: Iterable[tuple[str, str, str]] = ()) -> dict[str, dict[str, str]]:
    """``{item: {state, source, quote}}`` for every item the request decides (an item that is neither stated nor a
    default is left out: it is not delivered). ``source``: ``choice`` | ``user_text`` | ``project_default``.
    ``components``: the request's separate components; ``read``: the AI's readings of the texts (:func:`parse`)."""
    stated = parse(texts, components, read)[0]
    out: dict[str, dict[str, str]] = {}
    for item in ITEMS:
        choice = (choices or {}).get(item)
        if choice in ("included", "excluded"):
            out[item] = {"state": choice, "source": "choice", "quote": ""}
        elif item in stated:
            out[item] = {"state": stated[item][0], "source": "user_text", "quote": stated[item][1]}
        elif new_object and item in PROJECT_DEFAULT:
            out[item] = {"state": "default", "source": "project_default", "quote": ""}
    return out


def wanted(deliverables: Mapping[str, Any] | None, item: str) -> bool:
    """Whether ``item`` is delivered: included by the person or added by the project default."""
    return ((deliverables or {}).get(item) or {}).get("state") in ("included", "default")


def excluded(deliverables: Mapping[str, Any] | None, item: str) -> bool:
    return ((deliverables or {}).get(item) or {}).get("state") == "excluded"
