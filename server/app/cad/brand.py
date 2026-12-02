"""The product brand written into new outputs (AC21, task 11-26 AI assembly P0, part E).

Used by the part drawing's title-block cell and fallback name (:mod:`app.cad.drawing`), the assembly GA and BOM titles
(:mod:`app.cad.assembly_drawing`) and every new STEP header, part and assembly: originating system, AP203 person and
organization (:mod:`app.cad.assembly_step`). Identifiers keep their names: the DXF text / dimension style ``PARTROUTE``,
the API title, environment variables and schema ids. Stored files and cached derived exports keep their bytes.

Pure: no database, no storage (backend directory rule).
"""

from __future__ import annotations

BRAND = "Nexurgy"
