"""Semantic roles and their automatic colors, rule table ``roles/2`` (design §6).

A role says what a part is for (tire, rim, glass, …); the automatic layer paints a part by its role, never by a hash of
its key or by its size. Roles come from the design (the planner names one per definition, validated against
:data:`ROLES`) and otherwise from the versioned name table below; with neither, the part keeps the neutral color and
the unknown role is recorded, nothing is invented.

One solid can hold zones of another finish (a grip on a metal rod, a window, the inner wall of a shell). Such a region
is the faces one op of its build made (face map ``op:<id>``, :func:`region_choice`) and its role comes from the design
(per requirement) or from structure alone: a shell's own faces, or the faces a cut named as a cavity left, are its
inner wall. An op's label never colors a zone: it names the feature by what fits it (螺钉柱, 车窗框, 轴座), not by its
finish. ``roles/2`` added those region rules, the ``metal`` name rule and split a family body's own words (车身, 瓶身)
from the generic ones only its family gives a meaning; assignments made by ``roles/1`` keep that version.

Role colors go through finish classes. The class colors are the reference profile of the development scenes (car,
bottle, product shell, hand tool); roles of other products map onto those classes and were not tuned against any
blind-acceptance reference.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..cad.ops import BODY_TYPES
from .contract import srgb_unit

RULE_VERSION = "roles/2"
UNKNOWN_ROLE = "unknown_role"
#: Evidence of a role the design gave (the planner's, validated against :data:`ROLES`): a definition's, a region's.
DESIGN_ROLE = "design.role"
DESIGN_REGION_ROLE = "design.region_role"
#: Evidence of the structural region rules: the faces a shell op made are the wall it hollowed out, and so are those a
#: cut named as a cavity (内腔) left.
SHELL_INNER = f"{RULE_VERSION}#shell_inner"
CAVITY_INNER = f"{RULE_VERSION}#cavity_inner"

CLASS_COLORS: dict[str, str] = {
    "paint_primary": "#C62828",
    "rubber": "#202020",
    "bright_metal": "#B0B4B8",
    "glass": "#9CC9DE",
    "lamp": "#FFF1B5",
    "translucent_light": "#DCECF2",
    "accent_blue": "#1E4D8A",
    "plastic_light": "#E5E7EB",
    "inner_gray": "#8A9099",
    "cover_dark": "#263746",
    "grip_dark": "#263238",
    "paint_secondary": "#455A64",
    "cast_metal": "#78909C",
}

#: role → finish class. The planner vocabulary is exactly these keys.
ROLES: dict[str, str] = {
    "car_body": "paint_primary", "tire": "rubber", "wheel": "rubber", "rim": "bright_metal", "glass": "glass",
    "lamp": "lamp", "bottle_body": "translucent_light", "cap": "accent_blue", "shell": "plastic_light",
    "inner_wall": "inner_gray", "cover": "cover_dark", "grip": "grip_dark", "metal": "bright_metal",
    "spoke": "bright_metal", "shaft": "bright_metal", "bearing": "bright_metal", "fastener": "bright_metal",
    "gear": "bright_metal", "spring": "bright_metal", "housing": "paint_secondary", "frame": "paint_secondary",
    "base": "paint_secondary", "bracket": "paint_secondary", "terminal_cover": "grip_dark", "seal": "rubber",
    "handwheel": "paint_primary", "valve_body": "cast_metal", "panel": "plastic_light",
}

#: Product families: words in the design (root and definition names) that say what kind of product it is. They only
#: decide what a generic word such as "body" / 主体 means.
_FAMILIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("car", re.compile(r"小车|汽车|赛车|车辆|卡车|轿车|车身|车体|轮胎|\bcar\b|vehicle|truck|\btires?\b|\btyres?\b", re.I)),
    ("bottle", re.compile(r"瓶|bottle|flask|jar", re.I)),
    ("shell", re.compile(r"外壳|壳体|机壳|enclosure|casing", re.I)),
)

#: Ordered (role, families or None for any, pattern) over a definition's name and aliases; the first match wins, so
#: specific words come before generic ones ("轮毂" before "车轮", "瓶盖" before "盖").
_RULES: tuple[tuple[str, frozenset[str] | None, re.Pattern[str]], ...] = (
    ("rim", None, re.compile(r"轮毂|轮辋|钢圈|\brims?\b|wheel ?hub", re.I)),
    ("tire", None, re.compile(r"轮胎|胎面|\btires?\b|\btyres?\b", re.I)),
    ("spoke", None, re.compile(r"辐条|\bspokes?\b", re.I)),
    ("glass", None, re.compile(r"玻璃|车窗|挡风|风挡|视窗|glass|window|windshield|windscreen", re.I)),
    ("lamp", None, re.compile(r"车灯|大灯|前灯|尾灯|灯罩|\blamps?\b|head ?lights?|tail ?lights?", re.I)),
    ("cap", None, re.compile(r"瓶盖|\bcaps?\b|\blids?\b", re.I)),
    ("handwheel", None, re.compile(r"手轮|handwheel|hand wheel", re.I)),
    ("terminal_cover", None, re.compile(r"接线盒|端子盖|terminal (box|cover)", re.I)),
    ("inner_wall", None, re.compile(r"内壁|内衬|inner wall|\bliners?\b", re.I)),
    ("cover", None, re.compile(r"盖板|端盖|面盖|上盖|后盖|\bcover\b", re.I)),
    ("grip", None, re.compile(r"握把|手柄|把手|\bgrips?\b|\bhandles?\b", re.I)),
    ("seal", None, re.compile(r"密封|O形圈|O型圈|o-?ring|gasket|\bseals?\b", re.I)),
    ("bearing", None, re.compile(r"轴承|bearing", re.I)),
    ("shaft", None, re.compile(r"轴(?!承)|\bshafts?\b|\baxles?\b", re.I)),
    ("gear", None, re.compile(r"齿轮|\bgears?\b", re.I)),
    ("spring", None, re.compile(r"弹簧|\bsprings?\b", re.I)),
    ("fastener", None, re.compile(r"螺栓|螺钉|螺母|销钉|\bbolts?\b|\bscrews?\b|\bnuts?\b|\bpins?\b", re.I)),
    ("valve_body", None, re.compile(r"阀体|valve body", re.I)),
    ("wheel", None, re.compile(r"车轮|轮子|\bwheels?\b", re.I)),
    # A generic word (主体, body) means a family's body only in that family's product; its own words in any.
    ("car_body", None, re.compile(r"车身|车体|车壳|chassis shell|bodywork", re.I)),
    ("car_body", frozenset({"car"}), re.compile(r"主体|\bbody\b", re.I)),
    ("bottle_body", None, re.compile(r"瓶身|瓶体", re.I)),
    ("bottle_body", frozenset({"bottle"}), re.compile(r"主体|\bbody\b", re.I)),
    ("shell", None, re.compile(r"外壳|壳体|机壳|\bshell\b|enclosure|casing", re.I)),
    ("housing", None, re.compile(r"壳|housing", re.I)),
    ("base", None, re.compile(r"底座|基座|底板|\bbase\b|\bpedestal\b", re.I)),
    ("frame", None, re.compile(r"车架|机架|框架|支架|\bframe\b", re.I)),
    ("bracket", None, re.compile(r"支座|\bbracket\b|\bmount\b", re.I)),
    ("panel", None, re.compile(r"面板|\bpanel\b", re.I)),
    # A material word decides only when no component word does: 金属杆 is metal, 金属支架 a frame.
    ("metal", None, re.compile(r"金属|不锈钢|镀铬|\bmetal(lic)?\b|stainless|chrome", re.I)),
)


@dataclass(frozen=True)
class RoleChoice:
    role: str
    srgb: str | None  # None for the unknown role (the caller writes the neutral color)
    confidence: float
    evidence: str


def color_of(role: str) -> str | None:
    cls = ROLES.get(role)
    return CLASS_COLORS[cls] if cls else None


#: What a cut that leaves an inner wall is called (内腔, cavity); read only on ops that remove material, never as a part
#: name (a 泵腔体 or a mold cavity insert is no inner wall).
_CAVITY = re.compile(r"内腔|型腔|空腔|腔体|\bcavit(?:y|ies)\b", re.I)


def families(texts: Iterable[str]) -> frozenset[str]:
    blob = " ".join(t for t in texts if t)
    return frozenset(name for name, pat in _FAMILIES if pat.search(blob))


def product_families(names: Iterable[str]) -> frozenset[str]:
    """What kind of product these names (a design's title and root) say the whole product is: the family words left
    once every word naming a component role is taken out, so a tire on its own (轮胎) is no car, a toy car (小车) is."""
    blob = " ".join(n for n in names if n)
    # A family whose name is also a role (shell): its words name the product itself (产品外壳), so they count.
    own = [m.group(0) for name, pat in _FAMILIES if name in ROLES for m in pat.finditer(blob)]
    for _, _, pat in _RULES:
        blob = pat.sub(" ", blob)
    return families([blob, *own])


def choose(planner_role: str | None, names: Iterable[str], product: frozenset[str]) -> RoleChoice:
    """The role of one definition: the planner's when it is in the vocabulary, else the first matching name rule."""
    if planner_role:
        role = planner_role.strip().lower()
        if role in ROLES:
            return RoleChoice(role, color_of(role), 0.9, DESIGN_ROLE)
    text = " ".join(n for n in names if n)
    for i, (role, needs, pat) in enumerate(_RULES):
        if (needs is None or needs & product) and pat.search(text):
            return RoleChoice(role, color_of(role), 0.6, f"{RULE_VERSION}#{i}:{role}")
    return RoleChoice(UNKNOWN_ROLE, None, 0.0, f"{RULE_VERSION}:no_match")


def region_choice(op: Mapping[str, Any], design_role: str | None) -> RoleChoice | None:
    """The role of the faces one op of a build made, None for none: the design's role for it when it is in the
    vocabulary; else structure alone: a shell's own faces are the inner wall it hollowed out, and so are those of a cut
    (or subtracting body) named as a cavity. An op's label names its feature by what fits it (螺钉柱, 车窗框, 螺栓孔), not
    by the finish of its faces, so the name table never reads it: only the design gives an added feature a role."""
    if design_role in ROLES:
        return RoleChoice(design_role, color_of(design_role), 0.9, DESIGN_REGION_ROLE)
    if op.get("type") == "shell":
        return RoleChoice("inner_wall", color_of("inner_wall"), 0.7, SHELL_INNER)
    removes = op.get("type") == "cut" or (op.get("type") in BODY_TYPES and op.get("mode") == "subtract")
    if removes and _CAVITY.search(str(op.get("label") or "")):
        return RoleChoice("inner_wall", color_of("inner_wall"), 0.6, CAVITY_INNER)
    return None


#: Profile colors of the color words people use, so a color a person names ("红色车身") is the same value every time
#: instead of whatever hex a model picks. A Chinese color character counts only in a color context: followed by 色 or 漆,
#: after a shade (深/浅/淡/亮/暗/纯), or in a compound color word; so 明白, 黑板, 蓝图, 白钢, 金属, 黄铜, 红外 or 蓝牙
#: state no color. English words count as whole words only.
_ZH_COMPOUNDS: dict[str, str] = {"粉红": "#EC407A", "浅蓝": "#9CC9DE", "天蓝": "#9CC9DE", "淡蓝": "#9CC9DE",
                                 "深蓝": "#1E4D8A", "藏青": "#1E4D8A", "海军蓝": "#1E4D8A"}
_ZH_COLORS: dict[str, str] = {"粉": "#EC407A", "红": "#C62828", "黑": "#202020", "蓝": "#1565C0", "白": "#F5F5F5",
                              "银": "#B0B4B8", "灰": "#A0A0A0", "黄": "#FBC02D", "绿": "#2E7D32", "橙": "#EF6C00",
                              "橘": "#EF6C00", "紫": "#6A1B9A", "棕": "#6D4C41", "褐": "#6D4C41", "金": "#C9A227"}
_EN_COLORS: dict[str, str] = {"pink": "#EC407A", "light blue": "#9CC9DE", "sky blue": "#9CC9DE", "navy": "#1E4D8A",
                              "dark blue": "#1E4D8A", "red": "#C62828", "black": "#202020", "blue": "#1565C0",
                              "white": "#F5F5F5", "silver": "#B0B4B8", "grey": "#A0A0A0", "gray": "#A0A0A0",
                              "yellow": "#FBC02D", "green": "#2E7D32", "orange": "#EF6C00", "purple": "#6A1B9A",
                              "brown": "#6D4C41", "golden": "#C9A227", "gold": "#C9A227"}


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_ZH = _alternatives(_ZH_COLORS)
#: One scan over the words: each span is read once, so a hex code never hides a color word and a compound is never
#: also read as its parts. A color followed by 金属 (黑色金属, 白色金属) names a metal class, not a color.
_STATED = re.compile(
    r"(?P<hex>#[0-9A-Fa-f]{6})(?![0-9A-Fa-f])"
    rf"|(?:(?P<compound>{_alternatives(_ZH_COMPOUNDS)})|(?P<shade>深|浅|淡|亮|暗|纯)(?P<shaded>{_ZH})|(?P<plain>{_ZH})(?=色|漆))"
    r"(?!(?:色|漆)?金属)(?:色|漆)?"
    rf"|(?<![A-Za-z])(?P<en>{_alternatives(_EN_COLORS)})(?![A-Za-z])", re.I)


def _stated(m: re.Match[str]) -> tuple[str, str]:
    if m["hex"]:
        return m["hex"].upper(), f"hex:{m['hex'].upper()}"
    if m["en"]:
        return _EN_COLORS[m["en"].lower()], f"word:{m['en']}"
    word = m["compound"] or (m["shade"] + m["shaded"] if m["shade"] else m["plain"])
    return _ZH_COMPOUNDS.get(word) or _ZH_COLORS[word[-1]], f"word:{word}"


def stated_color(quote: str, proposed: str | None) -> tuple[str | None, str]:
    """The color a person's own words state, as ``(canonical hex, evidence)``; ``(None, reason)`` when they state none.

    A hex code in the words is used exactly; a color word gives its profile color. With several in one quote
    ("车身#C62828，轮胎黑色") the one nearest the proposed value is taken, so a model can pick which stated color applies
    to which target but never introduce a color nobody stated."""
    found: dict[str, str] = {}
    for m in _STATED.finditer(quote):
        color, evidence = _stated(m)
        found.setdefault(color, evidence)
    if not found:
        return None, "no_color_stated"
    try:
        unit = srgb_unit(proposed) if proposed is not None else None
    except ValueError:
        unit = None
    if unit is not None:
        best = min(found, key=lambda c: sum((a - b) ** 2 for a, b in zip(srgb_unit(c), unit)))
        return best, found[best]
    color = next(iter(found))
    return (color, found[color]) if len(found) == 1 else (None, "several_colors_stated")
