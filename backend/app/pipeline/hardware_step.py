"""A bought part as a real solid, from its ``Shape`` (``services.hardware_shapes``):
STEP for CAD programs, STL (of the same solid) for those that take meshes. mm,
seat at 0, axis +z, no threads. Called in a process of its own
(``services.hardware_build``)."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import numpy as np
import trimesh
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import (
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism, BRepPrimAPI_MakeRevol
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Message import Message, Message_PrinterOStream
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape

HEADER = "Simplified part, no threads. Units mm, seat at 0, axis +z."
_DEFLECTION = 0.01  # mm, of the STL
# Else OCCT prints its transfer statistics into the server's log.
Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())


def _polygon(points: list[tuple[float, float, float]]):
    wire = BRepBuilderAPI_MakePolygon()
    for p in points:
        wire.Add(gp_Pnt(*p))
    wire.Close()
    return BRepBuilderAPI_MakeFace(wire.Wire(), True).Face()


def _turned(solid: dict) -> TopoDS_Shape:
    """The outline turned about z; with sides, cut to that prism."""
    profile: list[tuple[float, float]] = []
    for r, z in solid["profile"]:
        if not profile or math.dist(profile[-1], (r, z)) > 1e-6:
            profile.append((r, z))
    if math.dist(profile[0], profile[-1]) <= 1e-6:
        profile.pop()
    face = _polygon([(r, 0.0, z) for r, z in profile])
    axis = gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
    body = BRepPrimAPI_MakeRevol(face, axis).Shape()
    sides = solid["sides"]
    if sides == 32:
        return body
    # ``r`` of a corner is the largest there is: the round hole stays inside.
    radius = max(r for r, _ in profile)
    low, high = min(z for _, z in profile), max(z for _, z in profile)
    start = math.pi / 4 if sides == 4 else 0.0
    angles = [start + i * 2 * math.pi / sides for i in range(sides)]
    base = _polygon([(radius * math.cos(a), radius * math.sin(a), low) for a in angles])
    prism = BRepPrimAPI_MakePrism(base, gp_Vec(0, 0, high - low)).Shape()
    return BRepAlgoAPI_Common(body, prism).Shape()


def solid(shape: dict) -> TopoDS_Shape:
    """``shape``: a dumped ``Shape``. Raises ``ValueError`` when its numbers
    make no solid."""
    pieces = []
    try:
        for part in shape["solids"]:
            if part["kind"] == "box":
                x, y, z = part["size"]
                corner = gp_Pnt(-x / 2, -y / 2, part["z"] - z / 2)
                pieces.append(BRepPrimAPI_MakeBox(corner, x, y, z).Shape())
            else:
                pieces.append(_turned(part))
        out = pieces[0]
        for piece in pieces[1:]:
            out = BRepAlgoAPI_Fuse(out, piece).Shape()
        if len(pieces) > 1:
            unify = ShapeUpgrade_UnifySameDomain(out, True, True, False)
            unify.Build()
            out = unify.Shape()
        if not BRepCheck_Analyzer(out).IsValid():
            raise ValueError("no valid solid")
    except RuntimeError as exc:  # what OCCT raises arrives as this
        raise ValueError("no valid solid") from exc
    return out


def step(shape: dict, name: str) -> bytes:
    body = solid(shape)
    with tempfile.TemporaryDirectory(prefix="tdmm-step-") as tmp:
        path = Path(tmp) / "part.step"
        writer = STEPControl_Writer()
        Interface_Static.SetCVal_s("write.step.unit", "MM")
        Interface_Static.SetCVal_s("write.step.product.name", name)
        writer.Transfer(body, STEPControl_AsIs)
        if writer.Write(str(path)) != IFSelect_RetDone:
            raise ValueError("STEP could not be written")
        text = path.read_bytes()
    return text.replace(b"'Open CASCADE Model'", f"'{HEADER}'".encode(), 1)


def stl(shape: dict) -> bytes:
    body = solid(shape)
    # Coarser for big parts: a 10 m O-ring would else be millions of triangles.
    ends = Bnd_Box()
    BRepBndLib.Add_s(body, ends)
    low, high = ends.CornerMin(), ends.CornerMax()
    longest = max(high.X() - low.X(), high.Y() - low.Y(), high.Z() - low.Z())
    BRepMesh_IncrementalMesh(body, max(_DEFLECTION, longest * 1e-4), False, 0.2, False)
    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    explorer = TopExp_Explorer(body, TopAbs_FACE)
    while explorer.More():
        face = TopoDS.Face(explorer.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        explorer.Next()
        if tri is None:
            continue
        move, offset = loc.Transformation(), len(vertices)
        for i in range(1, tri.NbNodes() + 1):
            p = tri.Node(i).Transformed(move)
            vertices.append((p.X(), p.Y(), p.Z()))
        turned = face.Orientation() == TopAbs_REVERSED
        for i in range(1, tri.NbTriangles() + 1):
            a, b, c = (offset + n - 1 for n in tri.Triangle(i).Get())
            faces.append((a, c, b) if turned else (a, b, c))
    mesh = trimesh.Trimesh(np.array(vertices), np.array(faces), process=False)
    mesh.merge_vertices(digits_vertex=5)
    mesh.update_faces(mesh.nondegenerate_faces())
    return mesh.export(file_type="stl")
