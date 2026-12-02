"""Write an OCP shape to an mm AP214 STEP file (used for the AI11 frozen base and the oracle self-test controls)."""

from __future__ import annotations

from pathlib import Path

from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer


def write_step(shape, path: Path, schema: str = "AP214IS") -> None:
    Interface_Static.SetCVal_s("write.step.schema", schema)
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w = STEPControl_Writer()
    if w.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone or w.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"cannot write {path}")
