"""A small named STEP assembly, written by OCCT."""

from __future__ import annotations

from pathlib import Path

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Trsf, gp_Vec
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_DocumentTool


def assembly_step(path: Path, placements: list[tuple[str, float]], name: str = "hub") -> None:
    """One 20 x 10 x 5 mm box, placed once per ``(occurrence name, x offset)``."""
    doc = TDocStd_Document(TCollection_ExtendedString("doc"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    box = tool.AddShape(BRepPrimAPI_MakeBox(20.0, 10.0, 5.0).Shape(), False)
    TDataStd_Name.Set_s(box, TCollection_ExtendedString("box"))
    assembly = tool.NewShape()
    TDataStd_Name.Set_s(assembly, TCollection_ExtendedString(name))
    for occurrence, x in placements:
        trsf = gp_Trsf()
        trsf.SetTranslation(gp_Vec(x, 0.0, 0.0))
        label = tool.AddComponent(assembly, box, TopLoc_Location(trsf))
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(occurrence))
    tool.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.Transfer(doc, STEPControl_AsIs)
    writer.Write(str(path))
