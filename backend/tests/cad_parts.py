"""Own CAD of three bought parts, made here: in the catalogue frame (seat at 0,
z out of the hole), with real hex sockets and, for the countersunk screw, the
actual head diameter rather than the theoretical one."""

from __future__ import annotations

import math
from pathlib import Path

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_Transform,
)
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.StlAPI import StlAPI_Writer


def _face(points):
    polygon = BRepBuilderAPI_MakePolygon()
    for p in points:
        polygon.Add(gp_Pnt(*p))
    polygon.Close()
    return BRepBuilderAPI_MakeFace(polygon.Wire()).Face()


def _turned(profile):
    face = _face([(r, 0, z) for r, z in profile])
    return BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))).Shape()


def _socket(solid, across: float, top: float, depth: float):
    r = across / math.sqrt(3)
    corners = [
        (r * math.cos(math.pi / 3 * i), r * math.sin(math.pi / 3 * i), top - depth)
        for i in range(6)
    ]
    prism = BRepPrimAPI_MakePrism(_face(corners), gp_Vec(0, 0, depth + 1)).Shape()
    return BRepAlgoAPI_Cut(solid, prism).Shape()


def socket_head():  # M3 x 8, ISO 4762
    body = _turned([(0, -8), (1.5, -8), (1.5, 0), (2.75, 0), (2.75, 3), (0, 3)])
    return _socket(body, 2.5, 3, 1.5)


def countersunk():  # M3 x 8, ISO 10642, actual head
    body = _turned([(0, -8), (1.5, -8), (1.5, -1.86), (2.77, -0.59), (2.77, 0), (0, 0)])
    return _socket(body, 2, 0, 1.1)


def insert():  # M3 x 4, OD 4.6, knurl bands and lead as sold
    return _turned(
        [(1.3, -4), (1.95, -4), (2.0, -3.5), (2.0, -2.4), (1.75, -2.4), (1.75, -1.7),
         (2.3, -1.7), (2.3, 0), (1.3, 0)]
    )  # fmt: skip


def export(shape, path: Path, turn, offset, unit: str = "mm") -> Path:
    """``shape`` turned by the 3x3 ``turn``, moved by ``offset`` and written."""
    move = gp_Trsf()
    move.SetValues(*(v for row, t in zip(turn, offset, strict=True) for v in (*row, t)))
    placed = BRepBuilderAPI_Transform(shape, move, True).Shape()
    if path.suffix == ".step":
        writer = STEPControl_Writer()
        Interface_Static.SetCVal_s("write.step.unit", "INCH" if unit == "inch" else "MM")
        writer.Transfer(placed, STEPControl_AsIs)
        writer.Write(str(path))
        return path
    if unit == "inch":
        scale = gp_Trsf()
        scale.SetScale(gp_Pnt(0, 0, 0), 1 / 25.4)
        placed = BRepBuilderAPI_Transform(placed, scale, True).Shape()
    fine = 0.02 if unit == "mm" else 0.001
    BRepMesh_IncrementalMesh(placed, fine, False, 0.3, True)
    StlAPI_Writer().Write(placed, str(path))
    return path
