"""Glyph faces of one line of text (OCCT font outlines), the ``ocp`` worker's own construction.

:func:`glyph_faces` loads face ``index`` of the font file at ``path`` with em height ``height`` mm and returns the
glyphs' exact planar faces in the XY plane, the outline's optimal box centred on the origin, in ``TopExp`` order, each
face once (:func:`cad_engines.ocp.text.glyph_faces`; ``StdPrs_BRepFont`` / ``StdPrs_BRepTextBuilder``, the OCP 7.9.3
names of ``Font_BRepFont`` / ``Font_BRepTextBuilder``). A font that does not load or gives no outline raises
``RuntimeError``. Choosing the font file is :func:`app.cad.text_geometry.resolve_font`.
"""

from __future__ import annotations

from typing import Any

from cad_engines.protocol import PlanError


def glyph_faces(path: str, index: int, text: str, height: float) -> list[Any]:
    from cad_engines.ocp.text import glyph_faces as build

    try:
        return build(path, index, text, height, [])
    except PlanError as exc:
        raise RuntimeError(str(exc)) from exc
