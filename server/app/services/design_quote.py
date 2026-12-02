"""What a hard constraint's ``source_quote`` states: the reader of the design-plan quote check (``design_spec``).

The contract (task 11-26-ai-assembly-p0, design §3.0). A false refusal is the worse failure: a refused plan makes the
model delete the person's own constraints.

1. Accept every size the person wrote, in realistic wording (zh / en; a tuple with or without a unit on each member;
   Ø / φ / ⌀ / R / 直径 / 半径 / diameter / radius before or after the number; unitless sizes; thousands separators; a
   thread or fit after a size; a unit written elsewhere in the clause or once for the text) when the constraint's value
   is that size in mm in a field of a compatible role (``for_field``).
2. Refuse a value that is no size of the quote at the right scale: a length unit in the clause applies (cm, m, inch,
   ft, μm, 丝, 分米 …); a non-length unit (kN, bar, °, %, kW, rpm, V, kg, 级, teeth …), a count, an ordinal or a code
   (4×, 第8, No. 8, #8, Q235, IP65) states no length (a thread M6 is a 6 mm size). Refuse a quote that is not the
   person's literal text, normalised (``literal``).
3. Not checked (recorded limits): which part or axis a stated number belongs to, and wording that leaves a number's
   role or unit open (every plausible reading is kept). The build, the conformance check against the constraints, the
   Turbo assumption list and the person's review cover them.
"""
from __future__ import annotations

import re
from array import array
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

from ..cad.requirements import ANGLE, normalize_text, number_tokens

_UNIT_MM = {"mm": 1, "毫米": 1, "公厘": 1, "cm": 10, "厘米": 10, "公分": 10, "dm": 100, "分米": 100, "m": 1000, "米": 1000,
            "公尺": 1000, "km": 1e6, "公里": 1e6, "千米": 1e6, "μm": 0.001, "µm": 0.001, "um": 0.001, "微米": 0.001,
            "micron": 0.001, "microns": 0.001, "μ": 0.001, "µ": 0.001, "丝": 0.01, "丝米": 0.1, "mil": 0.0254,
            "mils": 0.0254, "thou": 0.0254, "inch": 25.4, "inches": 25.4, "in": 25.4, '"': 25.4, "′′": 25.4, "''": 25.4,
            "”": 25.4, "英寸": 25.4, "英吋": 25.4, "吋": 25.4, "寸": 25.4, "ft": 304.8, "feet": 304.8, "foot": 304.8,
            "′": 304.8, "'": 304.8, "’": 304.8, "英尺": 304.8, "英呎": 304.8, "呎": 304.8, "尺": 304.8, "市寸": 100 / 3,
            "市尺": 1000 / 3, "yd": 914.4, "yard": 914.4, "yards": 914.4}
_UNIT_MM.update({f"{prefix}met{end}{plural}": factor for prefix, factor in
                 (("milli", 1), ("centi", 10), ("deci", 100), ("", 1000), ("kilo", 1e6))
                 for end in ("er", "re") for plural in ("", "s")})
_UNIT_ALT = {"寸": (100 / 3,), "尺": (1000 / 3,)}  # 寸 / 尺: an inch / a foot, or the 市制 寸 / 尺 (both read)
_METRES = frozenset({"m", "米", "公尺", "meter", "meters", "metre", "metres"})
_CN_NUMERALS = "一二两三四五六七八九十"
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_PLACES = {"十": 10, "百": 100, "千": 1000}
# A length unit after a number, or after a hyphen ("2-inch", "10-cm"). A Latin unit never before a letter or digit,
# except a tuple's "x" ("100mmx60mm"): M6 / m6 after a size is a thread or a fit, never metres; mm / cm / m never
# before an area's or a volume's 2 / 3 ("10m²", "6mm²", "10㎡" read m2 after NFKC); the inch and foot marks only
# attached ('2"', "2″", "2''", "2”"; "8′", "8'", "8’" not before a letter: "1990's" is no foot), "in" attached or,
# after a space, before only a clause end, punctuation or a tuple's x ("2in", "60x60x10x8 in"; "8 in aluminium" and
# "8 in-line" are words); 丝 (0.01 mm) only attached, not in 丝杆 / 丝杠 / 丝锥 / 丝母 / 丝套 / 丝孔… and not after a
# thread's letter (``_unit``: "T8丝杠", "M6丝孔", "攻M6丝" are threads); 丝米 is 0.1 mm; 尺 not in 尺寸.
_LATIN_END = r"(?![a-wyz0-9]|x(?!\s*[\dø]))"
_AREA_END = r"(?![23](?![\d.个件根套只条台块片支颗层孔]))"
_LENGTH_UNIT = (r"(?:(?:milli|centi|deci|kilo)?met(?:er|re)s?|microns?|inch(?:es)?|feet|foot|yards?|yd|mils?|thou|ft|dm"
                r"|km|um|(?<=\d)in|(?<=\d-)in(?!-)|(?<=\d )in(?=\.?\s*(?:$|[^\w\s-]|x\s*[\dø])))" + _LATIN_END
                + r"|(?:mm|cm|m)" + _AREA_END + _LATIN_END
                + r"|[μµ]m|[μµ](?![a-z])|(?<=\d)(?:\"|′′|''|”|[′'’](?![a-z]))"
                r"|毫米|厘米|公分|公厘|分米|公尺|公里|千米|微米|英寸|英尺|英吋|英呎|市寸|市尺|丝米|吋|呎|尺(?!寸)|寸"
                r"|(?<=[\d一二两三四五六七八九十])丝(?![杆杠锥攻印扣口线母套米网绸带堵头牙座毫孔])|米")
# A counting word after a number, never the first character of a word (支撑, 支架, 台阶, 根部, 条形, 块状, 只需, 套筒…).
_COUNTING = r"个|件|层|套(?![筒管装])|根(?![部据本])|只(?![需要是有能])|条(?![形状纹码])|台(?![阶面架式钻])|块(?!状)|片(?!状)" \
            r"|支(?![撑架座承持柱脚])|颗(?!粒)"
# One stated value: a number (digits, a leading-point decimal ".5", or Chinese numerals) with its length unit or
# counting word, never an ordinal ("第二根") or a distributive ("每一条"), never the decimal part of a number. Chinese
# numerals are read whole or not at all (一百二十, 两千, 一百零五; 千 before 米 is the unit 千米): one followed by 万 / 亿 /
# 〇 / 点 or another numeral character is skipped, never cut short (一万, 一点五).
_CN_MORE = r"[一二两三四五六七八九十百零]|千(?!米)"
VALUE = (r"(?<![\d第每零〇一二两三四五六七八九十百千万亿点])(?<!\d\.)(?P<value>\d+(?:\.\d+)?|(?<![a-wyz])\.\d+"
         r"|[一二两三四五六七八九十](?:" + _CN_MORE + r")*(?![万亿〇点]|" + _CN_MORE + r"))\s*(?:-?\s*(?P<unit>"
         + _LENGTH_UNIT + "|" + _COUNTING + r"))?")
_LABELS = (r"length|width|height|thickness|diameter|radius|depth|长度|总长|长|宽度|宽|高度|高|厚度|厚|孔径|直径|半径|深度"
           r"|深")
DIMENSION = re.compile(r"(?P<label>" + _LABELS + r")\s*(?:is|为|是|=|:|：)?\s*" + VALUE, re.I)
_STATED = re.compile(VALUE, re.I)


def _number(text: str) -> float | None:
    """Digits (".5" too), or 一..九千九百九十九 in Chinese numerals (四, 十二, 二十四, 一百二十, 一百零五, 两千; a last digit
    right after 百 / 千 counts the next lower place: 一百二 is 120); None for any other run of numeral characters."""
    if text[0].isdigit() or text[0] == ".":
        return float(text)
    total, digit, place, zero = 0, None, 10_000, False
    for ch in text:
        if ch in _CN_DIGITS:
            if digit is not None:
                return None
            digit = _CN_DIGITS[ch]
        elif ch == "零":
            if digit is not None or zero:
                return None
            zero = True
        else:  # 十 / 百 / 千, each lower than the last, after a digit (十 alone only first: 十二)
            if _CN_PLACES[ch] >= place or digit is None and (ch != "十" or total):
                return None
            total, digit, place, zero = total + (digit or 1) * _CN_PLACES[ch], None, _CN_PLACES[ch], False
    if digit is None:
        return None if zero else float(total)
    return float(total + digit * (1 if zero or place == 10_000 else place // 10))


def _factors(unit: str) -> tuple[float, ...]:
    """The mm of one ``unit`` in each reading (寸 / 尺 have two)."""
    return (_UNIT_MM[unit], *_UNIT_ALT.get(unit, ()))


def _unit(match: re.Match[str]) -> str:
    """A matched value's unit or counting word, lower case. A mark that closes an open quotation is no inch or foot
    mark: '"' inside an open '"' ('"100x60x10"'), '”' after an open '“', and "'" / "’" / "''" when the last single
    quotation mark before the number opens one ("'100x60x10'", "‘8’"; not "8' x 4'" or "it's 8'"). 丝 after a thread's
    Latin letter is the thread ("M6丝"), no 0.01 mm."""
    unit = (match["unit"] or "").lower()
    s, i = match.string, match.start("value")
    if unit == '"' and s.count('"', 0, i) % 2 or unit == "”" and s.rfind("“", 0, i) > s.rfind("”", 0, i):
        return ""
    if unit in ("'", "’", "''"):
        k = max(s.rfind("'", 0, i), s.rfind("‘", 0, i), s.rfind("’", 0, i))
        if k >= 0 and (s[k] == "‘" or not (k and s[k - 1].isascii() and s[k - 1].isalnum()) and s[k + 1:k + 2].strip()):
            return ""
    if unit == "丝" and s[i - 1:i].isascii() and s[i - 1:i].isalpha():
        return ""
    return unit


def _mm(match: re.Match[str]) -> float | None:
    """The length a matched value states, in mm: a number with a length unit, or digits right after a dimension label
    ("length 200")."""
    unit, number = _unit(match), _number(match["value"])
    if number is not None and unit in _UNIT_MM:
        return number * _UNIT_MM[unit]
    return number if not unit and match.re is DIMENSION and match["value"][0].isdigit() else None


def _ordinal(s: str, start: int, end: int) -> bool:
    """Whether the number at [start, end) of ``s`` is an ordinal or a distributive, never a size or a total: 第 8 / 每 6
    (spaces between), 8th / 1st / 2nd / 3rd, No. 8, #8."""
    return bool(s[:start].rstrip().endswith(("第", "每")) or _ORDINAL_AFTER.match(s, end)
                or _ORDINAL_BEFORE.search(s, max(0, start - 8), start))


def count(match: re.Match[str]) -> int | None:
    """The count a matched value states: digits without a length unit ("4", "3个"), or Chinese numerals with a counting
    word ("四条", "十二个"; "一个" is the indefinite article, not a count)."""
    unit, number = _unit(match), _number(match["value"])
    # Whitespace between an ordinal/distributive marker and its numeral does not turn it into a total (nor does 8th).
    if (number is None or not number.is_integer() or unit in _UNIT_MM
            or _ordinal(match.string, match.start("value"), match.end("value"))):
        return None
    return int(number) if match["value"][0].isdigit() or unit and number > 1 else None


def dimensions(text: str):
    """The labelled lengths a text states ("长200mm", "width 30"), each with its value in mm as written (the coverage
    pass's statements; ``stated`` reads each in its clause)."""
    for match in DIMENSION.finditer(text):
        if (value := _mm(match)) is not None:
            yield match, value


# A non-length unit right after a number (power, speed, voltage, current, mass, force, torque, pressure, time, energy,
# volume, area, sound, angle, ratio, grade, hardness, teeth): that number states no length. 转 / 克 only when no other
# Chinese character follows (转轴, 克服 stay words; 转/分 is a unit), no lone 安 (安装 stays a word; 安培 is the unit), 齿
# not in 齿轮 / 齿条 / 齿宽 / 齿顶 / 齿根 / 齿厚…, 升 not in 升降 / 升高…; square / sq / cubic only before a length unit ("a
# 40 square tube" is a size); a one-letter Latin unit attached to its number ("24v", "5l"; never t: "2T" is a ton or a
# thickness, read as a length), or after a space only v / n / g / h / s / w / a, never before a hyphen, w never before
# "/", a never before a word ("24 V", "10 N", "50 g", "8 h", "100 W", "5 A"; "60 a side", "10 w/ holes", "10 V-groove"
# and "10 L-bracket" read 10), never before a letter or digit (a fit grade h7 / g6 is no unit). After a size (Ø, R, a
# labelled value, a member of a tuple that is a size outright: two members tagged W / H / D / L / T, three members or
# an Ø / R / thread member) L / W / H, bar and min are words ("Ø20×80L", "M8×20L", "200 W x 150 H", "a 20 x 20 x 100
# bar", "wall thickness 3 min"; ``_SIZE_NOUNS``); after a member of a pair of plain numbers they are units ("2 x 100 W",
# "100W x 2", "3 x 10 bar", "2 x 5 min": a count and a value), except one L / W / H on the pair's last member after a
# lead with no unit of its own that is no one-digit whole count ("20×80L", "20×80 H", "100×60 W": a size tag).
# Matched at m.end("value"), never m.end(): VALUE's match includes the spaces after the number.
_V_WORD = r"(?![-\s]*(?:groove|notch|block|slot|belt|型|形|槽|带))"  # V-groove, V型槽, V带: a shape, no volt
_AREA_OF = r"(?:(?:milli|centi|kilo)?met(?:er|re)s?|inch(?:es)?|feet|foot|yards?|mm|cm|km|in|ft|yd|m)(?![a-z])"
_OTHER_UNIT = re.compile(
    r"(?:[\s-]*(?:kwh|kw|kva|kv|kgf|kg|kn|khz|mhz|ghz|gpa|mpa|kpa|pa|psi|bars?|rpm|r/min|rev/min|n·m|n\.m|nm|mins?"
    r"|ms|ma|hz|db|rad|lbs?|teeth|tooth|v(?:dc|ac)|volts?|watts?|kilowatts?|amps?|amperes?|newtons?|kilograms?"
    r"|kilos?|grams?|pounds?|tonnes?|tons?|hp|horsepower|hrc|hrb|hb|hv|shore|percent|seconds?|secs?|minutes?|hours?"
    r"|hrs?|hertz|litres?|liters?|ml|%|(?:mm|cm|m)[23](?![\d.])|(?:sq\.?|square|cubic)(?=\s*" + _AREA_OF + r")|平方|立方"
    r"|°c|℃|度|千瓦|瓦|伏|安培|千牛|牛|公斤|千克|斤|吨|毫秒|秒|分钟|小时|赫兹|兆帕|毫升|升(?![降高起级温程])|倍|年|级"
    r"|齿(?![轮条宽顶根厚高距形面槽数圈侧隙部])|转每分钟?|(?:转|克)(?![\u4e00-\u9fff]))"
    r"|\s+(?:v(?!-)" + _V_WORD + r"|[nghs](?!-)|w(?![/-])|a(?!\s*[a-z]))|v" + _V_WORD + r"|[wangshl])(?![a-z0-9])")
_SIZE_NOUNS = frozenset({"l", "w", "h", "bar", "bars", "min"})
_SIZE_TAG = re.compile(r"\s*[lwhdt]" + _LATIN_END)  # a tuple member's size tag (100L, 200 W, 150D)
_THREAD = re.compile(r"(?<![a-z])(?:m|tr?|g)$")  # a thread's letters glued before its size (M8, Tr20, T8, G1)
# Numbers that name a code, a rating or a ratio, never a size or a count: a standard (GB/T 5783-2016, ISO 4762), a
# protection, hardness or roughness label written apart from its number (IP 65, HRC 45, Ra 1.6), a ratio or a tooth
# count (减速比 20, 齿数 20, z=20, z1 = 20, 1:10). A bare ratio is written tight ("1:10"), its first number glued to no
# word or digit and its second starting no tuple and having no length unit: "Part 1: 100", "零件1：100" are a label and
# a size.
_CODE = re.compile(r"(?:(?<![a-z])(?:gb|jb|hg|qc|iso|din|jis|ansi|astm|asme|ip|hrc|hrb|hb|hv|ra|rz)(?:/[tz])?"
                   r"|减速比|传动比|速比|齿数|比例|ratio)\s*(?:为|是|=|:|of)?\s*\d+(?:\.\d+)?(?:[-:]\d+(?:\.\d+)?)*"
                   r"|(?<![a-z])z\d*\s*[=:]\s*\d+(?:\.\d+)?"
                   r"|(?<![\w.])\d+(?:\.\d+)?:\d+(?:\.\d+)?(?!\d|\.\d|\s*(?:x\s*[\dø]|" + _LENGTH_UNIT + r"))")
# Words glued to a number that still mark a size or a count (SR / dia / radius / OD / ID / PCD / BCD / THK / DP / qty),
# and the size tags of a tuple member (100L×60W×10T, 200 W x 150 H x 100 D).
_SIZE_WORDS = frozenset({"sr", "dia", "diam", "diameter", "radius", "qty", "quantity", "od", "id", "pcd", "bcd", "thk",
                         "dp"})
_TAGS = frozenset("lwhdt")
# A number with thousands separators ("1,000", or "1 000" before a length unit), what makes it one outright (a length
# unit or a tuple's "x" after it, a label, Ø or R before it; else ``_read`` reads it joined and split), and the tuple
# members around it: a join never makes a size of more than three members ("100x60x10,120x80x8" is two).
_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,]|\.\d)")
_SPACED_THOUSANDS = re.compile(r"(?<![\d.,])(?<!\d )\d{1,3}(?: \d{3})+(?![\d.])(?=\s*(?:" + _LENGTH_UNIT + r"))")
_LENGTH_AFTER = re.compile(r"\s*(?:" + _LENGTH_UNIT + r"|x\s*[\dø])", re.I)
_MARKED_BEFORE = re.compile(r"(?:ø|(?<![a-z])s?r|" + _LABELS + r")\s*(?:is|为|是|=|:)?\s*$")
_MEMBERS_BEFORE = re.compile(r"(?:\d+(?:\.\d+)?\s*x\s*)+$")
_MEMBERS_AFTER = re.compile(r"(?:\s*x\s*ø?\d+(?:\.\d+)?)+")
# A fraction of an inch or a foot ("1/2 inch", '3/4"', "1-1/2 in pipe"): one value.
_FRACTION = re.compile(r"(?<![\d./])(?:(?P<whole>\d+)(?:-|\s+))?(?P<num>\d+)/(?P<den>[1-9]\d*)\s*-?\s*"
                       r"(?P<unit>inch(?:es)?|in(?![a-z])|\"|''|”|′′|feet|foot|ft|[′'’](?![a-z]))")
# A metre value's tenths spoken after 米 ("1米2", "一米二": 1.2 m).
_TENTHS = re.compile(r"[\d一二两三四五六七八九](?![\d.一二两三四五六七八九十百千万]|\s*(?:" + _LENGTH_UNIT + "|" + _COUNTING + "))")
# The end of a clause in a normalised text (the sentence ends of ``design_spec._source_revisions``; newlines are spaces
# there, and a "." ends a clause only before a space or the end and never after "no": 6.5, n.m and "No. 8" end none).
_CLAUSE_END = re.compile(r"[。;!?]|(?<!(?<![a-z])no)\.(?!\S)")
_LABEL_ROLE = {"diameter": "dia", "diam": "dia", "dia": "dia", "直径": "dia", "孔径": "dia", "radius": "radius",
               "半径": "radius", "r": "radius"}
# Ordinals: 8th / 1st, No. 8, #8 (第 / 每 too: ``_ordinal``).
_ORDINAL_AFTER = re.compile(r"(?:st|nd|rd|th)(?![a-z])", re.I)
_ORDINAL_BEFORE = re.compile(r"(?:(?<![a-z])no\.?|#)\s*$", re.I)
# A number that is not the value it looks like: a Chinese decimal (6点5) or, after Ø / R, a decimal comma (Ø6,5).
_SPLIT_DECIMAL = re.compile(r"点\d|,\d{1,2}(?![\d,])")
# A diameter or radius word right after a number and its unit (never a label: ":" / "=" after it), and a number right
# after that word: the word names the first number ("hole of 3 mm radius", "3 mm in radius") or, when the second is
# there, either one ("高80mm直径20mm", "100 mm diameter 10 mm thick"; ``_roles``). A trailing R ("10R") may be a radius.
_POSTFIX_ROLE = re.compile(r"\s*-?\s*(?:(?P<unit>" + _LENGTH_UNIT + r")\s*-?\s*)?(?:in\s+)?(?P<word>radius|半径|diameter"
                           r"|diam?\.?|直径|r)(?![a-z])(?!\s*[:=])")
_NEXT_NUMBER = re.compile(r"\s*(?:(?:is|of)(?![a-z])|为|是)?\s*ø?\s*")
# Diameter or radius words before a number that may also be a plain size (OD 20, ID10, PCD 80, 外径 10, rad. 10).
_ROLE_BEFORE = re.compile(r"(?:(?P<dia>(?<![a-z])(?:od|id|pcd|bcd)|外径|内径)|(?<![a-z])rad\.?)"
                          r"\s*(?:is|为|是|=|:|of)?\s*$")
# A degree sign: ° (``ANGLE``), or a ring above written as one ("80˚", a space and U+030A after NFKC).
_RING_DEGREE = re.compile(r"\d+(?:\.\d+)?\s*\u030a")
# A unit after a number or a tuple that is not its own: after a size tag ("150D mm"), in brackets ("100×60×10（cm）",
# "(in cm)") or after "in" ("100 x 60 x 10 in cm"); a number with no unit of its own takes it instead of mm.
_BRACKET_UNIT = re.compile(r"\(\s*(?:in\s+)?(?P<unit>" + _LENGTH_UNIT + r")\s*\)")
_UNIT_AFTER = re.compile(r"\s*(?:[lwhdt]\s*|(?P<open>\()\s*(?:in\s+)?|in\s+)(?P<unit>" + _LENGTH_UNIT
                         + r")(?(open)\s*\))")
# A unit for the whole text ("单位：cm", "单位均为厘米", "以厘米为单位", "尺寸(cm)", "all dimensions in inches", "All dims in
# inches", "Units are inches", "everything is in inches", "(all in inches)", "inch units").
_DOC_UNIT = tuple(re.compile(p.replace("<U>", r"(?P<unit>" + _LENGTH_UNIT + r")")) for p in (
    r"单位\s*(?:均|都|全部?|统一|一律)?\s*(?:为|是)?\s*[:=(]?\s*<U>", r"以\s*<U>\s*(?:为单位|计(?!价|费))",
    r"(?<![a-z])units?\s*(?:are|is|[:=(])?\s*(?:in\s+)?<U>",
    r"(?:dimensions?|dims?|sizes?|measurements?|尺寸|长宽高|规格)\s*(?:are\s+)?(?:\(\s*(?:in\s+)?|in\s+)<U>",
    r"(?<![a-z])(?:all|everything\s+is|everything's)\s+in\s+<U>", r"(?<![\d.])(?<![\d.]\s)<U>\s+units?(?![a-z])"))
# A tuple's gap: a lone "x" or "by", after a member's own unit or size tag ("100mm×60mm", "1.2m×0.8", "100L×60W").
_TUPLE_GAP = re.compile(r"\s*(?:(?:" + _LENGTH_UNIT + r")\s*)?(?:[lwhdt]\s*)?(?:x|by)\s*")
# A lone number before the next number of a range or a list shares its unit ("10 to 20 cm", "60 and 80 cm", "10~20cm"):
# outright across a range, and across a list word onto a plain number; as a further reading (mm kept) across "," or "/"
# and onto an Ø / R / labelled number ("Shaft Ø25, 1.2 m long", "hole spacing 80, 1 m rail").
_SHARED_UNIT = re.compile(r"\s*(?:~|-|to|and|or|、|,|/|至|到|和|或|与|及)\s*")
_RANGE = frozenset({"~", "-", "to", "至", "到"})
_LOOSE = frozenset({",", "/"})
_TRADITIONAL = str.maketrans("長寬徑釐ф", "长宽径厘ø")  # and a Cyrillic Ф as the diameter sign


def _coded(s: str, i: int) -> bool:
    """Whether the number at ``i`` of the normalised ``s`` is glued to Latin letters that make it a code, a grade or a
    rating, not a size: two or more letters (IP65, HRC45, SUS304, Ra1.6, DN50), Q (Q235), or letters right after
    another number (a fit grade: Ø20h7, Ø20m6). One other letter still marks a size (M6, R5, t10, L50x5, H200x100), and
    so do ``_SIZE_WORDS``, a tuple's or a count's x (100x60, 4xm8) and a member's length unit or size tag before its
    tuple's x (100mmx60mm, ø20mmx80mm, 1.2mx0.8m, 100lx60w)."""
    j = i
    while j and "a" <= s[j - 1] <= "z":
        j -= 1
    letters = s[j:i]
    if letters[:1] == "x" and j and (s[j - 1].isdigit() or s[j - 1] == " "):
        letters, j = letters[1:], j + 1
    if not letters or letters[-1] == "x" and (letters[:-1] in _UNIT_MM or letters[:-1] in _TAGS):
        return False
    if j and s[j - 1].isdigit():
        return True
    return letters == "q" or len(letters) > 1 and letters not in _SIZE_WORDS


def _joined(s: str, lo: int, hi: int, every: bool = False) -> tuple[str, int, int]:
    """``s`` without the thousands separators of its lengths ("1,000mm", "1,000x600x100", "600x1,000", "长 1,000",
    "Ø1,200"; with ``every`` each "1,500" and a spaced "1 000 mm" too), with the span [lo, hi) moved along. A join never
    makes a size of more than three members ("100x60x10,120x80x8"). A full-width comma is never a thousands separator
    (``_normal`` keeps it)."""
    cuts: set[int] = set()
    for m in _THOUSANDS.finditer(s):
        before, after = _MEMBERS_BEFORE.search(s, 0, m.start()), _MEMBERS_AFTER.match(s, m.end())
        if (before[0].count("x") if before else 0) + (after[0].count("x") if after else 0) > 2:
            continue
        if every or before or _LENGTH_AFTER.match(s, m.end()) or _MARKED_BEFORE.search(s, max(0, m.start() - 12),
                                                                                         m.start()):
            cuts.update(m.start() + k for k, ch in enumerate(m.group()) if ch == ",")
    if every:
        cuts.update(m.start() + k for m in _SPACED_THOUSANDS.finditer(s) for k, ch in enumerate(m.group()) if ch == " ")
    if not cuts:
        return s, lo, hi
    return ("".join(ch for k, ch in enumerate(s) if k not in cuts),
            lo - sum(c < lo for c in cuts), hi - sum(c < hi for c in cuts))


def _runs(s: str, tokens: tuple) -> list[list]:
    """The tuples of a normalised text: neighbouring numbers joined by a lone "x" or "by" (100x60x10, ø20x80,
    m10x40, 100 by 60 by 10, 100mmx60mm, 200 w x 150 h), none of them a count (4xø6 is a count and a diameter, never a
    tuple)."""
    runs: list[list] = []
    for t in tokens:
        last = runs[-1][-1] if runs else None
        gap = _TUPLE_GAP.match(s, last.end) if last is not None else None
        if gap and gap.end() == t.start and not last.count and not t.count:
            runs[-1].append(t)
        else:
            runs.append([t])
    return runs


def _counted_end(s: str, run: list, values: dict[int, re.Match[str]]) -> Any:
    """The member of a run of four or more that counts the size the others state: the last one when a counting word
    follows it or only a space before its "x" sets it apart ("100x60x10 x8件"), else a whole end without a length unit
    smaller than every other member ("2x100x60x10", "60x60x10x8"); None when there is none: "100x50x3x800" is four
    sizes, and so are "100x60x10x2cm" and "60x60x10x8 in" ("2x100x60x10 cm" still counts 2)."""
    def whole(t: Any) -> bool:
        return t.value.is_integer() and not (t.dia or t.radius)

    def unit(t: Any) -> str:
        return _unit(values[t.start]) if t.start in values else ""

    last = run[-1]
    if whole(last) and unit(last) not in _UNIT_MM and (unit(last) or re.fullmatch(r"\s+x", s[run[-2].end:last.start])):
        return last
    for end in (run[0], last):
        if whole(end) and unit(end) not in _UNIT_MM and all(end.value < t.value for t in run if t is not end):
            return end
    return None


def _roles(s: str, tokens: tuple) -> dict[int, set[str]]:
    """Each number's plausible roles by its start: "dia", "radius", "" (plain: the wording names no role). The shared
    reader's (Ø, R, a word that labels it: "直径 20") and a role label's ("孔径 6") are settled; OD / ID / PCD / BCD / 外径
    / 内径 add a diameter; a diameter or radius word right after a number and its unit is that number's when no number
    follows it ("hole of 3 mm radius"), and when one does the wording leaves it open, so the role joins both numbers'
    readings ("高80mm直径20mm", "100 mm diameter 10 mm thick": each plain or Ø; "长 100 直径 60": 60 Ø, 100 plain or Ø); a
    trailing R adds a radius ("10R": plain or R)."""
    roles = {t.start: {"dia"} if t.dia or s[max(0, t.start - 2):t.start] == "ø." else {"radius"} if t.radius else {""}
             for t in tokens}
    counted = {t.start for t in tokens if t.count}
    for t in tokens:
        if before := _ROLE_BEFORE.search(s, max(0, t.start - 12), t.start):
            roles[t.start].add("dia" if before["dia"] else "radius")
        word = _POSTFIX_ROLE.match(s, t.end)
        if word is None:
            continue
        role = _LABEL_ROLE[word["word"].rstrip(".")]
        after = _NEXT_NUMBER.match(s, word.end()).end()
        if word["word"] == "r":
            roles[t.start].add(role)
        elif after in roles and after not in counted:
            roles[t.start].add(role)
            roles[after].add(role)
        else:
            roles[t.start] = roles[t.start] - {""} | {role}
    for m in DIMENSION.finditer(s):
        if role := _LABEL_ROLE.get(m["label"].lower()):
            found = roles.get(m.start("value"), {""})
            roles[m.start("value")] = {role} if found == {""} else found | {role}
    return roles


def _angle(s: str, i: int) -> bool:
    """Whether the number at ``i`` of the normalised ``s`` is an angle: a degree sign after it (°, deg, ˚)."""
    return bool(ANGLE.match(s, i) or _RING_DEGREE.match(s, i))


def _read(s: str, lo: int, hi: int, default: float | None = 1) -> tuple[list[tuple[float, str]], set[int]]:
    """The lengths (mm, once per plausible role and unit) and counts of the numbers that start in [lo, hi) of the
    normalised clause ``s`` (see ``stated``); a lone "1,500" with no unit, label or tuple reads both joined and
    split."""
    first = _joined(s, lo, hi)
    lengths, counts = _read_joined(*first, default)
    every = _joined(s, lo, hi, every=True)
    if every[0] != first[0]:
        lengths += [length for length in _read_joined(*every, default)[0] if length not in lengths]
    return lengths, counts


def _read_joined(s: str, lo: int, hi: int, default: float | None) -> tuple[list[tuple[float, str]], set[int]]:
    """``_read`` of a clause whose thousands separators are joined; a number with no unit of its own, its tuple's or
    its range's is ``default`` mm each (the text's unit; None: no length), and further in the unit of another member
    of its tuple, of its list (",", "/", or onto an Ø / R / labelled number) and the clause's one length unit."""
    codes = [m.span() for m in _CODE.finditer(s)]
    tokens = number_tokens(s)
    fractions = list(_FRACTION.finditer(s))
    skip = {t.start for f in fractions for t in tokens if f.start() <= t.start < f.end()}  # 1/2 inch: one value
    for t in tokens:  # ordinals (第 8, 8th, No. 8, #8) and both parts of a split decimal (6点5, Ø6,5)
        split = _SPLIT_DECIMAL.match(s, t.end)
        if split and (split[0][0] == "点" or t.dia or t.radius):
            skip.update((t.start, t.end + 1))
        if _ordinal(s, t.start, t.end):
            skip.add(t.start)
    labelled = {m.start("value") for m in DIMENSION.finditer(s)}
    dotted = {t.start for t in tokens if s[max(0, t.start - 2):t.start] == "ø."}  # Ø.25: a diameter, no count

    def quoted(i: int) -> bool:  # a number of the quote that is no code, grade, rating, ratio, ordinal or split decimal
        return lo <= i < hi and i not in skip and not _coded(s, i) and not any(a <= i < b for a, b in codes)

    def other(m: re.Match[str], words: frozenset[str] = frozenset()) -> bool:  # a non-length unit or a degree sign
        unit = _OTHER_UNIT.match(s, m.end("value"))  # after a number without a length unit; ``words`` are words there
        return bool(unit and unit[0].strip(" -") not in words or _angle(s, m.start("value")))

    def threaded(t: Any) -> bool:  # a thread's size: M8, Tr20, T8, G1 (M8×20L)
        return bool(_THREAD.search(s, max(0, t.start - 2), t.start))

    roles = _roles(s, tokens)
    lengths: list[tuple[float, str]] = []

    def add(value: float, start: int, factors: Iterable[float]) -> None:
        lengths.extend((value * f, role) for f in factors for role in sorted(roles.get(start, {""})))

    values = {m.start("value") + (m["value"][0] == "."): m for m in _STATED.finditer(s)}  # by the digits' start

    def own(t: Any) -> str:  # a token's own unit or counting word
        return _unit(values[t.start]) if t.start in values else ""

    for start, m in values.items():  # a number with its own length unit (digits or Chinese numerals)
        if quoted(start) and (unit := _unit(m)) in _UNIT_MM and (number := _number(m["value"])) is not None:
            add(number, start, _factors(unit))
            if unit == "米" and (tenths := _TENTHS.match(s, m.end())):
                add(number + _number(tenths[0]) / 10, start, (1000,))
    for f in fractions:
        if lo <= f.start() < hi:
            add(int(f["whole"] or 0) + int(f["num"]) / int(f["den"]), f.start(), (_UNIT_MM[f["unit"]],))
    near = ({_UNIT_MM[u] for m in values.values() if (u := _unit(m)) in _UNIT_MM}
            | {_UNIT_MM[m["unit"]] for m in _BRACKET_UNIT.finditer(s)})
    near = near if len(near) == 1 else set()  # the clause's one length unit (底板（cm）100×60×10)
    for m in DIMENSION.finditer(s):  # a labelled Chinese numeral (高八十, 长一百二十)
        if (m["value"][0] in _CN_NUMERALS and not _unit(m) and quoted(start := m.start("value"))
                and (number := _number(m["value"])) is not None):
            add(number, start, sorted(({default} if default is not None else set()) | near))
    plans = []  # each run: its members (without the count of a longer run), its unit, further units, no length
    for run in _runs(s, tokens):
        end = _counted_end(s, run, values) if len(run) > 3 else None
        members = [t for t in run if t is not end]
        run_unit = ""  # the length unit written after the run (its last token), else after its last size; a counting
        for t in dict.fromkeys((run[-1], members[-1])):  # word after a tuple is no unit of it; 100x60x10(cm)
            after = _UNIT_AFTER.match(s, t.end)
            run_unit = run_unit or (own(t) if own(t) in _UNIT_MM else after["unit"] if after else "")
        mine = {f for t in members if own(t) in _UNIT_MM for f in _factors(own(t))}
        plans.append([run, members, run_unit, mine, False])
    for k in range(len(plans) - 2, -1, -1):  # a lone number and the next of its range or list
        run, _, run_unit, _, _ = plans[k]
        following, t = plans[k + 1], run[0]
        sep = _SHARED_UNIT.match(s, t.end)
        if len(run) > 1 or run_unit or not sep or sep.end() != following[0][0].start or own(t):
            continue
        word = sep[0].strip()
        if following[2]:
            if word in _RANGE or word not in _LOOSE and not (t.dia or t.radius or t.start in labelled):
                plans[k][2] = following[2]  # 10 to 20 cm, 60 and 80 cm
            else:
                plans[k][3] = set(_factors(following[2]))  # Ø25, 1.2 m: Ø25 mm or m
        elif len(following[0]) == 1 and following[3]:
            plans[k][3] = following[3]
        elif len(following[0]) == 1 and word != "," and not (t.dia or t.radius or t.start in labelled
                                                             or re.match(r"[a-zø]", s[t.start - 1:t.start])):
            n = values.get(following[0][0].start)  # 30~45°, 12-24V, 3、4、5kW: no length (M8-6H, 2-45° keep 2)
            plans[k][4] = following[4] or n is not None and not _unit(n) and other(n) and not (
                word == "-" and _angle(s, n.start("value")))
    sized: set[int] = set()  # sizes, never counts
    unitful: set[int] = set()  # a non-length unit or a degree sign after it: neither a length nor a count (2 x 100W)
    for run, members, run_unit, extra, nolength in plans:
        lead = own(members[0]) in _UNIT_MM
        # a tuple that is a size outright: two tagged members, three members or an Ø / R / thread one (200 W x 150 H, a
        # 20 x 20 x 100 bar, Ø20×80L, M8×20L); after a member of any other (2 x 100 W, 3 x 10 bar) W / bar / min are
        # units, except one L / W / H on the last of a pair whose lead has no unit of its own and is no one-digit whole
        # count: a size tag (20×80L, 20×80 H, 100×60 W; 2 x 100 W, 4 x 500W are a count and a value)
        outright = len(members) > 2 or any(t.dia or t.radius or threaded(t) for t in members) or sum(
            bool(_SIZE_TAG.match(s, t.end)) for t in members) > 1
        first = members[0]
        tagged = (len(members) == 2 and not own(first) and not _OTHER_UNIT.match(s, first.end)
                  and not (first.value.is_integer() and first.value < 10))
        for t in members:
            m = values.get(t.start)
            if m is None or t.count and t.start not in dotted or not quoted(t.start):  # 第2层
                continue
            if _angle(s, t.start):
                unitful.add(t.start)
                continue
            size = len(members) > 1 or t.dia or t.radius or t.start in labelled | dotted
            unit = _unit(m)
            if unit and unit not in _UNIT_MM:  # a counting word: 4条, 3个; after a tuple, an Ø / R size or a label, a
                if not size:  # word (Ø20x80 套筒, 60x60x8 片, Ø20 套筒, 高 80 件)
                    continue
                unit = ""
            if unit:
                factors: Iterable[float] = ()  # read with its own unit above
            elif run_unit:  # the tuple's unit, except a metre one on an Ø / R member it is not written after: Ø20x0.08m
                metre = (t.dia or t.radius) and t is not members[-1] and run_unit in _METRES  # is Ø20 mm (stock
                factors = (1,) if metre else _factors(run_unit)  # wording, Φ25x6m); Ø20x80 cm is Ø200
            elif nolength or other(m, _SIZE_NOUNS if outright or t.dia or t.radius or t.start in labelled | dotted
                                   else _TAGS if tagged and t is members[-1] else frozenset()):  # 3kw, 1500rpm, 50kg,
                unitful.add(t.start)  # 30度, 8.8级, 30~45°; after a size, L / W / H / bar / min are words
                continue
            else:
                factors = sorted(({default} if default is not None else set()) | extra | near)
            add(float(m["value"]), t.start, factors)
            if len(members) > 2 or t.dia or t.radius or (len(members) == 2 and t is not members[0] and not (
                    (lead or first.start in unitful) and not unit)):  # 100mm x 2, 100W x 2: also a count
                sized.add(t.start)
    return lengths, {n for start, m in values.items() if quoted(start) and start not in sized | unitful
                     and (n := count(m)) is not None}


def _normal(text: str) -> str:
    """``requirements.normalize_text`` for reading, with a full-width comma kept ("，", which NFKC makes ","): a
    Chinese list is never a thousands separator ("100×60×10，120×80×8"); traditional 長 / 寬 / 徑 / 釐 read simplified.
    The same length as ``normalize_text``."""
    s = normalize_text((text or "").replace("，", "\ue000"))
    return s.replace("\ue000", "，").translate(_TRADITIONAL)


def _text_unit(s: str) -> float | None:
    """The mm of one unitless size in the normalised text ``s``: 1 (drawing convention), or the unit the text names for
    all its sizes (``_DOC_UNIT``); None when it names two."""
    units = {_UNIT_MM[m["unit"].lower()] for rx in _DOC_UNIT for m in rx.finditer(s)}
    return 1 if not units else units.pop() if len(units) == 1 else None


def _clause(s: str, start: int, end: int) -> tuple[int, int]:
    """The clause of the normalised ``s`` around [start, end): from the last clause end before it to the first after."""
    a = max((m.end() for m in _CLAUSE_END.finditer(s) if m.end() <= start), default=0)
    return a, next((m.start() for m in _CLAUSE_END.finditer(s) if m.start() >= end), len(s))


def stated(quote: str, found: Iterable[tuple[str, int, int]] = ()) -> tuple[list[tuple[float, str]], set[int]]:
    """The lengths (mm) and counts a quote states: "450mm轴距", "1米长", "长200mm"; "四条支腿", "4 legs". Each length
    comes once per plausible role: "dia" (Ø / φ / ⌀, 直径, diameter, OD), "radius" (R, SR, 半径, radius) or "" (plain).

    The quote is read where the person wrote it: at each place ``found`` (``literal``), widened to its clause, only the
    numbers that start inside the quote count, but each takes its unit, counting word, degree sign, marker (Ø, R, 第, 每,
    a count's "4x") and tuple from the clause, so a shortened quote ("100x60x10" of "100×60×10 cm", "30" of "30°", "8"
    of "第8层", "4x" of "4×Ø6") reads as the whole. Without a place (a quote that is not the person's words) the quote
    is read alone. Everything is normalised (``_normal``: full-width, Ø / φ / ⌀, × / * / X).

    Besides the value grammar (a length unit after the number, a word label before it), a number the shared reader of
    ``requirements.py`` also sees is a length unless it is a count (a counting word after it, "4xø6", "4 holes", "孔数
    4"), an angle, an ordinal / distributive (第 8, 每 6, 8th, No. 8, #8), half of a split decimal (6点5, Ø6,5), has a
    non-length unit (``_OTHER_UNIT``; or the next of its range or list has: "30~45°"), or is a code (``_CODE``,
    ``_coded``: Q235, IP65, GB/T 5783, 1:10, 减速比 20, z=20). It takes its own length unit, else its tuple's
    ("100x60x10mm", "100x60x10(cm)", "100 x 60 x 10 in cm"; an Ø / R member not a metre one written after another
    member), else its range's or list's ("10 to 20 cm"), else the text's ("单位：cm") or mm (drawing convention, "底板
    100x60x10", "中心距 60"), and also the unit of another member of its tuple ("1.2m×0.8"), of a loose list ("Ø25, 1.2
    m") and the clause's one length unit ("长1.2宽0.8米"). A member of a tuple of three or more, the second of a pair and
    an Ø / R value are sizes, never counts, even before a counting word ("Ø20x80 套筒"); a pair's leading number
    ("2x6203轴承", "4 x 10mm holes"), a longer run's count (``_counted_end``: "2x100x60x10", "100x60x10 x8件") and a lone
    bare number ("4 legs") are counts, the pair's lead and the bare number lengths too: the constrained field's type
    decides. A number with a non-length unit or an angle is neither ("2 x 100W" counts 2, "100W x 2" 2)."""
    places = list(found)
    if not places:
        text = _normal(quote)
        places = [(text, 0, len(text))]
    lengths: list[tuple[float, str]] = []
    counts: set[int] = set()
    for s, start, end in places:
        a, b = _clause(s, start, end)
        read, numbers = _read(s[a:b], start - a, end - a, _text_unit(s))
        lengths += read
        counts |= numbers
    return lengths, counts


def for_field(lengths: Iterable[tuple[float, str]], role: str) -> list[float]:
    """The stated lengths in the terms of a field of ``role`` ("dia", "radius", or "": a plain size, a position, a
    parameter that names no role). A plain field takes every length as written; a diameter field a diameter or a plain
    length as written and twice a radius (R5 is Ø10, never Ø5); a radius field a radius or a plain length as written and
    half a diameter."""
    out = []
    for value, written in lengths:
        if not role or written in ("", role):
            out.append(value)
        elif written == "radius":
            out.append(2 * value)
        else:
            out.append(value / 2)
    return out


# The spaces a literal test drops: all but one between two digits or a digit and a decimal point ("4 10mm" stays two
# numbers; "100 × 60 × 10" reads "100x60x10").
_SPACE = re.compile(r"(?<![\d.]) | (?![\d.])")


@lru_cache(maxsize=256)
def _squeezed(text: str) -> tuple[str, str, array]:
    """``text`` normalised for reading (``_normal``), the same as ``normalize_text`` without the spaces a literal test
    drops (so "，" quotes ","), and where each kept character stands in the normalised text (an int array: the cache
    holds whole requests)."""
    s = normalize_text(text)
    read = _normal(text)
    dropped = {m.start() for m in _SPACE.finditer(s)}
    keep = array("i", (i for i in range(len(s)) if i not in dropped))
    return read if len(read) == len(s) else s, "".join(s[i] for i in keep), keep


def literal(quote: str, texts: Iterable[str]) -> list[tuple[str, int, int]]:
    """Where ``quote`` is the human's own words in ``texts``: each place as (the normalised text, start, end), empty
    when there is none. The one literal test of a design's quotes (its constraints, deliverables and renewed fields, and
    the coverage fragments a constraint quote must contain); ``stated`` reads a constraint's quote at these places.

    Both sides are normalised as ``stated`` reads them (``requirements.normalize_text``: NFKC, casefold, Ø / φ / ⌀,
    × / * / X) and spaces drop except between two digits or a digit and a decimal point, so "100x60x10" and
    "100 × 60 × 10" quote "100×60×10". A number is never cut or glued: the quote's leading digit follows no digit or "."
    and its trailing digit precedes no digit or decimal part ("6" quotes no "60×60×8", "10" no "100×60", "410mm" no
    "4 10mm holes", "50mm" no "长150mm"; the full stop of "60 x 60 x 8." is no decimal part). A quote ending in a
    digit and "." ends a number too: "ø6." quotes no "Ø6.5"."""
    q = _squeezed(quote)[1]
    if not q:
        return []
    lead = q[0].isdecimal()
    tail = q[-1].isdecimal() or q[-1] == "." and q[-2:-1].isdecimal()
    found = []
    for text in texts:
        s, tight, keep = _squeezed(text)
        at = tight.find(q)
        while at >= 0:
            end = at + len(q)
            cut = lead and at > 0 and (tight[at - 1].isdecimal() or tight[at - 1] == ".")
            glued = tail and (tight[end:end + 1].isdecimal()
                              or tight[end:end + 1] == "." and tight[end + 1:end + 2].isdecimal())
            if not cut and not glued:
                found.append((s, keep[at], keep[end - 1] + 1))
            at = tight.find(q, at + 1)
    return found
