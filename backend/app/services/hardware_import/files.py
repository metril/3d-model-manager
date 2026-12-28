"""The files of a pack that rows name: checked like uploads, never fetched."""

from __future__ import annotations

import contextlib
import hashlib
import re
import zipfile
import zlib
from pathlib import Path, PurePosixPath

from blake3 import blake3

from app.models.enums import BlobKind
from app.pipeline import hardware_cad as cad
from app.services import layout
from app.services.hardware_import import safety
from app.services.hardware_import.package import Package

CHUNK = 1024 * 1024
_KINDS = {BlobKind.MESH: "cad", BlobKind.CAD: "cad", BlobKind.IMAGE: "image"}
_KINDS |= {BlobKind.DOC: "document"}


def drawable(name: str) -> bool:
    return layout.infer_blob_kind_format(name)[1] in cad.FORMATS


def read(package: Package, path: str, limit: int, sink=None) -> dict:
    """``{hash, size}`` of a file of the pack, or ``{problem}``; its bytes go to ``sink``."""
    if problem := safety.path_problem(path):
        return {"problem": f"{path[:200]!r} {problem}"}
    declared = package.files.get(path, {})
    hasher, sha, size = blake3(), hashlib.sha256(), 0
    try:
        stream = package.open_file(path)
        if stream is None:
            return {"problem": f"{path[:200]!r} is not in the pack"}
        with stream:
            while chunk := stream.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    mb = round(limit / 2**20, 1)
                    return {"problem": f"{path!r} is larger than the upload limit, {mb:g} MB"}
                hasher.update(chunk)
                sha.update(chunk)
                if sink:
                    sink.write(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError):
        return {"problem": f"{path!r} cannot be unpacked"}
    if not size:
        return {"problem": f"{path!r} is empty"}
    if declared.get("bytes") not in (None, size):
        return {"problem": f"{path!r} is {size} bytes, not the {declared['bytes']} declared"}
    # The standard's default is MD5, without a prefix.
    if said := str(declared.get("hash") or ""):
        algorithm, _, digest = said.rpartition(":")
        have = {"sha256": sha.hexdigest(), "": None}.get(algorithm)
        if have is not None and digest.lower() != have:
            return {"problem": f"{path!r} does not match its hash"}
    return {"hash": hasher.hexdigest(), "size": size}


def _name(path: str, taken: set[str]) -> str:
    """Two files of one row with the same last name keep their folder in it."""
    name = PurePosixPath(path).name
    if name.lower() in taken:
        name = path.replace("/", "_")
    name = re.sub(r"[\x00-\x1f\\/]", "_", name)[-255:]
    taken.add(name.lower())
    return name


class Cache:
    def __init__(self, package: Package, limit: int):
        self.package, self.limit = package, limit
        self.known: dict[str, dict] = {}

    def of_row(self, named: list[dict]) -> tuple[list[dict], list[str]]:
        """The row's files with what was found of them, and notes of those not taken."""
        out, notes, taken, seen = [], [], set(), set()
        for one in named:
            path = one["path"]
            if path in seen:
                continue
            seen.add(path)
            if path not in self.known:
                self.known[path] = read(self.package, path, self.limit)
            found = self.known[path]
            if "problem" in found:
                notes.append(found["problem"])
                continue
            declared = self.package.files.get(path, {})
            name = _name(path, taken)
            kind = _KINDS.get(layout.infer_blob_kind_format(name)[0], "other")
            media = str(declared.get("mediatype", ""))
            if kind == "other" and media.split("/")[0] == "image":
                kind = "image"
            licenses = safety.credits(declared.get("licenses"))
            out.append(
                {
                    **found,
                    "path": path,
                    "name": name,
                    "of": one["of"],
                    "role": one["role"],
                    "kind": kind,
                    "draw": False,
                    "licenses": licenses,
                    "license": _license(licenses),
                    "source_url": _source_url(declared.get("sources")),
                    "pose": _pose(declared.get("part:pose")),
                }
            )
        for of in ("entry", "maker"):
            mine = [f for f in out if f["of"] == of and drawable(f["name"])]
            mine.sort(key=lambda f: f["role"] != "cad")
            if mine:
                mine[0]["draw"] = True
        return out, notes


def _license(licenses: list | None) -> str | None:
    """The one licence a file names, if it names one; in the words it was said
    in where the app's export made the name from them."""
    from app.schemas.hardware import FileCreditIn
    from app.services.hardware_export import licence_name

    if not licenses or len(licenses) != 1:
        return None
    name, title = licenses[0].get("name"), licenses[0].get("title")
    if name == "unstated":
        return None
    said = title if title and name == licence_name(title) else name
    with contextlib.suppress(ValueError):
        return FileCreditIn.model_validate({"license": said}).license
    return None


def _source_url(value) -> str | None:
    from app.schemas.hardware import FileCreditIn

    for one in value if isinstance(value, list) else []:
        path = one.get("path") if isinstance(one, dict) else None
        with contextlib.suppress(ValueError):
            if found := FileCreditIn.model_validate({"source_url": path}).source_url:
                return found
    return None


def _pose(value) -> dict | None:
    from app.schemas.hardware import CadPoseIn

    if isinstance(value, dict):
        with contextlib.suppress(ValueError):
            wanted = CadPoseIn.model_validate(
                {k: value[k] for k in ("unit", "rotation", "seat") if k in value}
            )
            out = wanted.model_dump(mode="json", include={"unit", "rotation", "seat"})
            if None not in out.values():
                return out
    return None


def upload_path(folder: Path, import_id: int) -> Path:
    return folder / str(import_id)
