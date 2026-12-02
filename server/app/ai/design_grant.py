"""The person's grant to design the missing parameters: one grammar for the pinned human source
(``services/engineering_design``), the design model's exact quote of it (``engineering_design_agent``) and the follow-ups a
model writes for the person (task 11-26-ai-assembly-p0, design §4.2, §5.6). In the ``ai`` layer so that the replies of
both runtimes can drop a grant without an upward import; ``services.engineering_design`` re-exports it.

The grant check's contract (``design-grant.md`` §4.2.0, 2026-11-28): a message (or amendment) grants only when a grant
form stands in it and no cue of a refusal, denial, question, condition, report or quotation, or asking first appears
anywhere in it, across sentences and lines (clause 1). The guidance sentences sent as a message of their own always grant
(clause 2). A natural grant next to such a cue is no grant (clause 3, fail closed): a false grant lets the AI design
parameters the person withheld, a missed one only asks them to send the sentence on its own."""
from __future__ import annotations

from collections.abc import Iterable
import re

#: Sentences the person may send, each as a message of its own, to delegate the missing parameters (both pass
#: :func:`explicit_authorization`). The refusals name them; no model and no button ever sends one for the person (§4.3).
GRANT_EXAMPLES = {"zh": "其余未给出的参数由你自行设计", "en": "Choose the missing dimensions yourself"}

_DESIGN = r"(?:完成|进行)?(?:概念|工程)?设计"
# A negation or hedge inside the 由 form's gaps makes it no grant (其余参数不由你决定, 并非由你, 能否由你, 无需由你).
_GAP = r"(?:(?!不|非|勿|别|否|无需|无须)[^，,。；;])"


def _forms(gap: str) -> str:
    """The grant forms (88408ca1's and AC9's), with ``gap`` between the 由 form's words."""
    return (
        rf"(?:自行|自主){_DESIGN}|由你.{{0,12}}(?:设计|选定)"
        r"|(?:缺少|缺失|未知).{0,18}(?:合理选定|自行确定)"
        r"|design\s+(?:it\s+)?yourself|choose\s+(?:the\s+)?missing\s+(?:design\s+)?(?:parameters|dimensions)|autonomously\s+design"
        # A grant names the actor/action, optionally with a bounded basis such as standard dimensions.
        rf"|(?:^|[，,:：])\s*(?:我(?:明确)?|请)?(?:授权|允许)(?:由)?(?:你|ai|系统)?"
        rf"(?:(?:按|根据|依据)[^，,:：]{{1,40}})?(?:自行|自主|自动)?{_DESIGN}"
        # AC9 (task 11-26-ai-assembly-p0, design §4.2): the person lets the actor fill in the missing parameters.
        r"|(?:^|[，,:：])\s*(?:我(?:明确)?)?(?:授权|允许)(?:由)?(?:你|ai|系统)?(?:自行|自主|自动)?"
        r"(?:补全|补齐|补充|确定|选定|决定)[^，,。；;!?！？]{0,16}?(?:参数|尺寸)"
        # 请 needs a missing-qualifier and has no 确定 / 补充 (请确定 / 请补充 confirm or annotate).
        r"|(?:^|[，,:：])\s*请(?:你|ai|系统)?(?:自行|自主)?(?:补全|补齐|选定|决定)[^，,。；;!?！？]{0,4}?(?:所有|全部)?"
        r"(?:未给出|未给定|未注明|缺少|缺失|其余|剩余|其他)的?[^，,。；;!?！？]{0,8}?(?:参数|尺寸)"
        rf"|(?:其余|其他|剩余|未给出的|缺少的|参数|尺寸|细节){gap}{{0,12}}由\s*(?:你|ai|系统){gap}{{0,8}}(?:决定|确定)"
        r"|(?:i\s+)?(?:authori[sz]e|allow)\s+you\s+to\s+(?:fill\s+in|complete|choose|decide|determine)\s+(?:all\s+)?(?:the\s+)?"
        r"(?:(?:missing|remaining|unspecified|other)\s+(?:design\s+|engineering\s+)?(?:parameters|dimensions|details)"
        r"|(?:design\s+|engineering\s+)?(?:parameters|dimensions|details)\s+(?:that\s+(?:are|were)\s+)?not\s+(?:given|specified|stated))"
    )


_PERMIT = _forms(_GAP)
#: The same forms with anything in the 由 form's gaps: what a refusal refuses (其余参数不由你决定).
_DELEGATION = _forms(r"[^，,。；;]")

# Clause 1's cues, each searched in the whole message. Denials: 别 is "don't" only outside 分别 / 特别 / 区别 … and 别的
# (other); English "not" counts everywhere ("I'm not letting you …", "Permission not given") except in the grant form
# "… the parameters that are not given / specified / stated" (:func:`_unnegated`); "no" (with no interference) and 无
# (无干涉) state constraints, like 不变 / 不超过.
_DENY = (r"不要|禁止|不得|不允许|不能|不授权|未授权|没有授权|不由|不必|无需|无须|不用|勿|并非|不应|不可(?!或缺)|不想|不会"
         r"|不同意|不接受|拒绝|严禁|不需要你|(?<![分特区类级识告离辨鉴性派个差])别(?![的人处名称])"
         r"|do\s+not|don't|never|(?:does|did|will|would|shall|should|can|could|may|must)\s+not|n['’]t\b|cannot|refus")
_REFUSE = (rf"{_DENY}|没同意|没有同意|未必|没必要|还没"
           r"|not\s+going\s+to|rather\s+not|\bnot\b")
# The grant form whose "not" is no denial (I authorize you to fill in the parameters that are not given).
_NOT_GIVEN = (r"(?:authori[sz]e|allow)\s+you\s+to\s+(?:fill\s+in|complete|choose|decide|determine)\s+(?:all\s+)?(?:the\s+)?"
              r"(?:design\s+|engineering\s+)?(?:parameters|dimensions|details)\s+(?:that\s+(?:are|were)\s+)?not"
              r"(?=\s+(?:given|specified|stated)\b)")
# Refusing or retracting the permission itself: a cue, and anywhere in a later message it ends an earlier grant
# (:func:`withheld`) unless its clause asks about or mentions it (是否收回授权？); a generic constraint with a negation
# (不要用铝, Don't use aluminium) does not. "Don't" and "No" count standing alone; 不同意见 (other opinions), 计算了
# (calculated) and 行不行 (a question) are none.
_RETRACT = (r"拒绝|不同意(?!见)|没有?同意|收回|撤回|作废|(?<![计核估换验推测结预])算了(?!一下)|(?<!行)不行|不准|不许|开玩笑"
            r"|由\s*我\s*(?:来|自己)?\s*(?:决定|确定|定|给|提供|选)"
            r"|(?:尺寸|参数|数值)\s*我\s*(?:来|自己|稍后|之后|会)\s*(?:给|定|提供|补|决定|确定|选)"
            r"|\brefus|\brevok|\bdon['’]?t\b(?!\s*[a-z0-9])|(?:^|[.!?。！？;；\n])\s*no\s*(?=[.!。！,，;；]|$)|\bnope\b"
            r"|never\s+mind|take\s+(?:that|it)\s+back|cancel\s+that|forget\s+(?:it|that)\b|scratch\s+that|just\s+kidding"
            r"|\bi(?:['’]ll|\s+will)\s+(?:choose|give|provide|decide|set|specify|supply|pick|determine|send)\b.{0,30}?"
            r"\b(?:dimensions|parameters|sizes|values|myself)\b")
_REVOKE = (
    r"(?:不授权|撤销授权|取消授权)"
    rf"|(?:{_DENY}).{{0,24}}(?:设计|猜测|假设|补充|自行|自主|选定)"
    r"|(?:缺尺寸|缺少参数).{0,12}(?:先问|确认)|(?:do not|don't|never).{0,16}(?:guess|assume|invent|choose|design)"
)
# Questions, also without a question mark (…由你决定好不好); 么 only at a sentence end (_QUESTION_END: 什么 / 那么 are not);
# 行不 / 合适不 only at a clause end (进行不锈钢 is none).
_QUESTION = (r"[?？]|吗|是否|如何|怎么|怎样|为什么|能否|可否|是不是|行不行|可不可以|好不好|对不对|可以不|你觉得呢|什么意思"
             r"|(?:合适不(?:合适)?|行不)(?=\s*(?:[?？。.！!~～，,；;\n]|$|呢|啊|吧))"
             r"|\bwhether\b|\bhow\b|\b(?:can|could|would|will)\s+you\b|\bshould\s+i\b"
             r"|\bis\s+(?:that|this|it)\s+(?:ok|okay|fine|alright)\b|\bdo\s+you\s+agree\b|\bwhat\s+do\s+you\s+think\b")
_QUESTION_END = r"么\s*[。！!]*$"
# Conditions. 假设 is one when it opens a clause (假设…，), follows 如果 / 要是 or is followed by 的话 / 条件 / 前提 / 成立 /
# 的情况; elsewhere it is the noun "assumption" (设计假设, 列出所有假设). 要是 is "is" in 主要是 / 需要是, 若干 is "several",
# 只要求 "only requires".
_CONDITION = (r"如果|假如|若(?!干)|(?<![主需重])要是|万一|除非|需要的话|只要(?!求)|前提是|一旦|必要时|等我确认"
              r"|(?:^|[，,。；;：:\n！!？?])\s*假设|(?:如果|要是)\s*假设|假设(?:的话|条件|前提|成立|的情况)"
              r"|\bif\b|\bwhen\b|\bunless\b|\bin\s+case\b|\bassuming\b|\bsuppos(?:e|ing)\b"
              r"|\bprovided\b|\bas\s+long\s+as\b|\bsubject\s+to\b|\bpending\b|\bonce\s+i\b")
# Reported, quoted or pasted words: an earlier answer, a document, a mail (说明 is "description", 说明： a report label).
_REPORT = (r"提到|了解|解释|引用|说(?!明)|说明了?\s*[：:]|写着|写道|(?:回复|备注|微信)\s*[：:]|邮件|文档"
           r"|\b(?:wrote|said|says|told|mention\w*|explain\w*|quot\w*|e-?mails?|documents?)\b")
# Asking first withholds the grant (其余参数由你决定。但是决定前先问我。); "…之前" right after a grant is checked there.
_ASK_FIRST = (r"先\s*(?:问|询问|征求|征得)|(?:之前|以前|先)[^。；;]{0,8}?(?:问我|确认|商量|告诉我)|跟我确认|和我对一下|先给我过目"
              r"|ask\s+me\s+(?:first|before)|after\s+you(?:'ve|\s+have)?\s+ask|check\s+with\s+me"
              r"|run\s+(?:them|it|this|these|those)\s+by\s+me|confirm\s+with\s+me|get\s+my\s+approval"
              r"|before\s+you\s+(?:decide|choose|fill|design|complete|determine)")
# An either-or between the actor and the person (…由你决定还是我决定, …由你还是我决定) leaves the choice open; 还是 / 或
# elsewhere (零件还是我列的那些) does not.
_EITHER_OR = r"(?:决定|确定|设计|选定)\s*(?:还是|或者?)\s*(?:由\s*)?我|(?:你|ai|系统)\s*(?:还是|或者?)\s*(?:由\s*)?我"
_CUE = "|".join(f"(?:{p})" for p in (_REFUSE, _REVOKE, _RETRACT, _QUESTION, _CONDITION, _REPORT, _ASK_FIRST, _EITHER_OR))
#: What ends an earlier grant inside its own clause (:func:`_revoked`).
_WITHHOLD = rf"(?:{_REVOKE})|(?:{_RETRACT})"
# A revocation's own clause rule: a question or a mention before it makes it an inquiry (是否撤销授权？), no revocation.
_INQUIRY = r"[?？]|(?:吗|么)\s*[。！!]*$|是否|如何|怎么"
_MENTION = r"提到|了解|解释|引用"
_QUOTES = (("「", "」"), ("『", "』"), ("“", "”"), ("‘", "’"), ("【", "】"), ("《", "》"), ("«", "»"),
           ('"', '"'), ("'", "'"), ("`", "`"))
# The ASCII marks that quote nothing: " right after a digit is an inch mark (1"), ' inside a word an apostrophe (I'll).
_MARKS = {'"': r'(?<!\d)"', "'": r"(?<!\w)'|'(?!\w)"}
# A line starting with ">" quotes (a pasted mail or chat).
_QUOTED_LINE = r"[ \t]*>"
_END = r"[。；;\n.!?！？]"


def _sentences(text: str) -> list[str]:
    return re.split(rf"(?<={_END})", text.lower())


def _unnegated(lowered: str) -> str:
    """``lowered`` with the "not" of the grant form "… the parameters that are not given" blanked (same length): a "not"
    anywhere else is a cue (Choose the missing dimensions yourself. Permission not given.)."""
    return re.sub(_NOT_GIVEN, lambda m: m.group(0)[:-3] + "   ", lowered, flags=re.I)


def _cued(lowered: str) -> bool:
    """Whether a cue of clause 1 appears anywhere in the (lowered) message."""
    lowered = _unnegated(lowered)
    return bool(re.search(_CUE, lowered, re.I)) or any(re.search(_QUESTION_END, s) for s in _sentences(lowered))


def _quoted(text: str, start: int) -> bool:
    """Whether ``start`` (an offset of the whole lowered message) lies inside quotation marks with other words anywhere
    around them in the message: a grant quoted to refuse, ask about, report or acknowledge it (「…」是什么意思, 我不想发送
    「…」, 好的。「…」), and so is a grant on a line starting with ">" among other words. A message that is only the
    quoted grant (the guidance copied with its marks) sends it."""
    line = text.rfind("\n", 0, start) + 1
    if re.match(_QUOTED_LINE, text[line:]):
        end = text.find("\n", start)
        if re.sub(r"[\W_]+", "", text[:line] + (text[end:] if end >= 0 else "")):
            return True
    for opening, closing in _QUOTES:
        if opening == closing:
            marks = [m.start() for m in re.finditer(_MARKS.get(opening, re.escape(opening)), text)]
            before = [i for i in marks if i < start]
            if len(before) % 2 == 0:
                continue
            left, right = before[-1], next((i for i in marks if i >= start), -1)
        else:
            left = text.rfind(opening, 0, start)
            if left < 0 or text.find(closing, left + 1, start) >= 0:
                continue
            right = text.find(closing, start)
        if re.sub(r"[\W_]+", "", text[:left] + (text[right + 1:] if right >= 0 else "")):
            return True
    return False


def _revoked(sentence: str) -> bool:
    # A revocation or a refusal of the permission, unless its own clause asks about or mentions it; a confirmation
    # question after a comma does not erase an operative one.
    for clause in re.split(r"[，,]", sentence):
        match = re.search(_WITHHOLD, clause, re.I)
        if match and not re.search(_INQUIRY, clause) and not re.search(_MENTION, clause[:match.start()]):
            return True
    return False


def explicit_authorization(text: str) -> bool:
    """Whether one message of the person (a request, an amendment, a follow-up) delegates the missing parameters: a grant
    form stands in it, unquoted among other words, and no cue of clause 1 appears anywhere in it (design-grant.md
    §4.2.0). Conservative permission from original human text only; a tool flag alone grants nothing."""
    lowered = text.lower()
    if _cued(lowered):
        return False
    result, offset = False, 0
    for sentence in _sentences(lowered):
        for match in re.finditer(_PERMIT, sentence, re.I):
            begin = match.start() + (sentence[match.start():match.start() + 1] in "，,:：")
            if _quoted(lowered, offset + begin) or re.match(r"\s*(?:之前|以前)", sentence[match.end():]):
                return False  # a quoted grant among other words is a mention; "…由你决定之前" asks first
            result = True
        offset += len(sentence)
    return result


def withheld(text: str) -> bool:
    """Whether the person's text revokes or refuses delegating the missing parameters (缺尺寸先问我, 不要自行设计, 其余参数
    不由你决定, 其余参数由你决定之前先问我, I'm not going to allow you to …, 我拒绝, 先问我, Don't., I'll choose the
    dimensions myself): a text-only concept then asks with ``plan_design(wait_for_user=true)``, and a later message that
    withholds ends an earlier grant (:func:`granted`). It withholds with a revocation or a refusal / retraction of the
    permission anywhere (``_RETRACT``), asking first anywhere, or a denial in the clause of a delegation, each unless its
    clause or sentence asks about it (是否撤销授权？); a question, a condition or a generic constraint with a negation
    (不要用铝, 底板厚度不可小于5mm，其余由你自行设计) withholds nothing."""
    sentences = _sentences(text)
    if any(_revoked(s) for s in sentences):
        return True
    if any(re.search(_ASK_FIRST, s, re.I) and not re.search(_INQUIRY, s) for s in sentences):
        return True
    clauses = [c for s in sentences for c in re.split(r"[，,]", s)]
    return any(re.search(_DELEGATION, c, re.I) and re.search(_REFUSE, _unnegated(c), re.I) for c in clauses)


def _last_word(messages: Iterable[str]) -> bool | None:
    """The person's last word on the missing parameters, their messages read in order: True a grant
    (:func:`explicit_authorization`), False a withholding (:func:`withheld`), None neither. A later message that
    withholds ends an earlier grant, a later grant clears an earlier withholding; a question, a condition or a generic
    constraint sent later keeps the earlier word."""
    result = None
    for text in messages:
        if explicit_authorization(text):
            result = True
        elif withheld(text):
            result = False
    return result


def granted(messages: Iterable[str]) -> bool:
    """The grant of the person's messages in order (a request and its amendments; a canvas step's human texts): each is
    read whole, the last word counts (:func:`_last_word`). So the guidance sentence sent on its own grants after any
    refused message."""
    return _last_word(messages) is True


def own_words(text: str, suggested: list[str] | None) -> str:
    """``text`` without the prompt enhancer's sentences the person sent unchanged (the request's ``suggested``,
    ``prompt_enhance.send_fields``): those are the model's words (``suggested_accepted``), never the person's grant."""
    for sentence in suggested or []:
        words = str(sentence).split()
        if words:
            text = re.sub(r"\s+".join(map(re.escape, words)), "\n", text)
    return text


def human_grant(segments: list[tuple[str, list[str] | None]]) -> bool:
    """The grant of pinned human messages, each with its request's ``suggested`` sentences: the grant must stand in the
    person's own words, and every sentence they sent, a suggested one too, can still revoke it or stop it."""
    return (granted(text for text, _ in segments)
            and granted(own_words(text, suggested) for text, suggested in segments))


def human_withheld(segments: list[tuple[str, list[str] | None]]) -> bool:
    """Whether the person's last word on the missing parameters, read in order as :func:`human_grant` reads it, withholds
    them: the 409 of a text-only concept then asks with ``wait_for_user=true``. A later grant clears an earlier
    withholding and the reverse; a suggested sentence may withhold, never clear one in the person's own words."""
    return (_last_word(text for text, _ in segments) is False
            or _last_word(own_words(text, suggested) for text, suggested in segments) is False)


def without_grants(follow_ups: list[str]) -> list[str]:
    """The follow-ups a model offers, without any that :func:`explicit_authorization` accepts (F2.2, Q10): a clicked
    follow-up is sent verbatim as the person's message, so keeping one would let the model write the grant. The person
    types a grant in their own words; amendments and other options stay, in order."""
    return [f for f in follow_ups if not explicit_authorization(f)]
