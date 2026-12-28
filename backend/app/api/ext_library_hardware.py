"""``/api/ext/v2/library/hardware``: packs in and out, for keys. The rules are
in ``services.hardware_imports``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field

from app.api.ext_library import DB, Config, Key, LibraryRoute
from app.api.ext_library_assemblies import read_body
from app.api.ext_library_guides import InventoryKey, TransferInventoryKey, _inventory
from app.api.hardware_import import (
    export_response,
    export_selection,
    only,
    schema_response,
)
from app.schemas.hardware_import import (
    CHOICE_MAX_BODY,
    ExportFiles,
    ExportIn,
    ImportOut,
    ImportRowPage,
    ImportSelectIn,
    LibraryImportIn,
    LibraryOut,
    MappingIn,
    RowStatus,
)
from app.services import hardware_imports as imports
from app.services.assemblies import parse_body
from app.services.ext_openapi import errors
from app.services.key_auth import KeyAuth, require_key

router = APIRouter(prefix="/ext/v2/library", tags=["Library"], route_class=LibraryRoute)

ImportId = Annotated[int, Path(description="Import id.")]
_ERRORS = errors(
    {
        403: "The key needs the library and inventory scopes.",
        404: "No such import of the key owner.",
        409: "The import is not in a state for that.",
    }
)


def _body(example: dict) -> dict:
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {}, "example": example}},
        }
    }


@router.get(
    "/hardware/pack-schema",
    summary="Get the hardware pack profile",
    description="The Data Package profile a hardware pack follows, as JSON Schema.",
    response_description="The schema.",
)
async def get_pack_schema(actor: Key):
    return schema_response()


@router.post(
    "/hardware/export",
    summary="Export the hardware named",
    description="As GET, with the choice in the body: ids, whole groups (category and group "
    "key, with the search and filters they were picked under), all a search matches "
    "(match), and ids left out of groups and match. With count the answer is "
    "{parts, files, bytes} and no pack. mine needs the inventory scope.",
    response_description="The pack, or the counts.",
    responses={200: {"content": {"application/zip": {}}}},
    openapi_extra=_body(
        {
            "ids": [1, 2],
            "groups": [{"category": "screw", "key": "socket|M3", "length_to": 20}],
            "exclude": [3],
            "files": "cad",
        }
    ),
    response_model=None,
)
async def export_ticked(
    request: Request,
    actor: Key,
    db: DB,
    settings: Config,
    auth: Annotated[KeyAuth, Depends(require_key)],
):
    await db.commit()
    body = await read_body(request, CHOICE_MAX_BODY)
    wanted = parse_body(ExportIn, body, CHOICE_MAX_BODY)
    of = [*(wanted.groups or ()), *([wanted.match] if wanted.match else ())]
    if any(x.mine for x in of):  # one's own stock is inventory
        _inventory(actor, auth)
    return await export_selection(db, settings, wanted, actor.user_id)


@router.get(
    "/hardware/export",
    summary="Export hardware",
    description="The catalogue, or the ids named, as a hardware pack (zip) that imports again "
    "with the same result.",
    response_description="The pack.",
    responses={200: {"content": {"application/zip": {}}}},
)
async def export_hardware(
    actor: Key,
    settings: Config,
    ids: Annotated[
        list[Annotated[int, Field(ge=1, lt=2**63)]] | None,
        Query(description="Only these entries; each id is 1 or more."),
    ] = None,
    files: Annotated[
        bool | ExportFiles, Query(description="Their files: none, cad or all (true).")
    ] = True,
):
    return await export_response(settings, only(ids), files)


@router.get(
    "/hardware/packs",
    response_model=LibraryOut,
    summary="List the hardware library",
    description="Packs of the library an admin set; enabled is false when there is none.",
    response_description="The packs.",
    responses=errors({503: "The library could not be read."}),
)
async def list_packs(
    actor: Key,
    db: DB,
    settings: Config,
    refresh: Annotated[bool, Query(description="Read the library again.")] = False,
):
    return await imports.library(db, settings, refresh)


@router.post(
    "/hardware/imports",
    response_model=ImportOut,
    status_code=202,
    summary="Upload a hardware pack or list",
    description="The raw body is a Data Package (zip or datapackage.json), CSV, TSV, XLSX, JSON "
    "or one part per line. It is read in the background and nothing is written until it is "
    "applied.",
    response_description="The import; poll it until it is ready.",
    responses=errors({403: "A scope is missing.", 413: "Too large."}),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def create_import(
    request: Request,
    db: DB,
    settings: Config,
    key: TransferInventoryKey,
    filename: Annotated[str, Query(description="The file's name, with its extension.")] = "pack",
    mapping_id: Annotated[int | None, Query(description="A saved column mapping.")] = None,
):
    viewer = _inventory(*key)
    by_ai = key[1].kind != "key"
    return await imports.create(
        db, settings, viewer, filename, request, mapping_id=mapping_id, by_ai=by_ai
    )


@router.post(
    "/hardware/imports/from-library",
    response_model=ImportOut,
    status_code=202,
    summary="Import a pack of the library",
    description="Fetches a pack the library lists, checks its hash and reads it.",
    response_description="The import.",
    responses=errors({403: "A scope is missing.", 404: "Not listed.", 503: "Not reachable."}),
    openapi_extra=_body({"pack": "metric-screws"}),
)
async def import_from_library(request: Request, db: DB, settings: Config, key: InventoryKey):
    viewer = _inventory(*key)
    await db.commit()
    body = await read_body(request)
    return await imports.create_from_library(db, settings, viewer, body)


@router.get(
    "/hardware/imports",
    response_model=list[ImportOut],
    summary="List hardware imports",
    description="The key owner's own, newest first.",
    response_description="The imports.",
    responses=_ERRORS,
)
async def list_imports(db: DB, key: InventoryKey):
    user_id, _ = _inventory(*key)
    return await imports.listed(db, user_id)


@router.get(
    "/hardware/imports/{import_id}",
    response_model=ImportOut,
    summary="Get a hardware import",
    description="Its state, progress and how many rows are new, changed, same or refused.",
    response_description="The import.",
    responses=_ERRORS,
)
async def get_import(import_id: ImportId, db: DB, key: InventoryKey):
    return await imports.get(db, _inventory(*key), import_id)


@router.get(
    "/hardware/imports/{import_id}/entries",
    response_model=ImportRowPage,
    summary="Preview the rows of an import",
    description="Each row with its status, the reason when refused, what applying adds and "
    "the differences it keeps as they are.",
    response_description="One page of rows.",
    responses=_ERRORS,
)
async def list_import_rows(
    import_id: ImportId,
    db: DB,
    key: InventoryKey,
    status: Annotated[RowStatus | None, Query(description="Only these.")] = None,
    kind: Annotated[str | None, Query(description="Only this kind.")] = None,
    q: Annotated[str | None, Query(description="Only names holding this.")] = None,
    cursor: Annotated[int, Query(description="next_cursor of the last page.")] = 0,
    limit: Annotated[int, Query(description="Rows per page, up to 500.")] = 100,
):
    viewer = _inventory(*key)
    return await imports.rows(
        db, viewer, import_id, status_=status, kind=kind, q=q, cursor=cursor, limit=limit
    )


@router.put(
    "/hardware/imports/{import_id}/mapping",
    response_model=ImportOut,
    summary="Say how columns are read",
    description="Reads the file again with these columns and values.",
    response_description="The import.",
    responses=_ERRORS,
    openapi_extra=_body({"columns": {"Len": "length"}, "set": {"kind": "screw"}}),
)
async def set_import_mapping(import_id: ImportId, request: Request, db: DB, key: InventoryKey):
    viewer = _inventory(*key)
    await db.commit()
    return await imports.set_mapping(db, viewer, import_id, await read_body(request))


@router.post(
    "/hardware/imports/{import_id}/apply",
    response_model=ImportOut,
    summary="Apply a previewed import",
    description="Writes what the preview showed: all rows, or those selected. It fills empty "
    "fields and never overwrites; applying twice changes nothing.",
    response_description="The import; poll it until it is done.",
    responses=_ERRORS,
    openapi_extra=_body({"status": ["new", "adds"]}),
)
async def apply_import(import_id: ImportId, request: Request, db: DB, key: InventoryKey):
    viewer = _inventory(*key)
    await db.commit()
    return await imports.apply(db, viewer, import_id, await read_body(request))


@router.post(
    "/hardware/imports/{import_id}/cancel",
    response_model=ImportOut,
    summary="Stop a hardware import",
    description="Stops after the batch at hand; what was added stays.",
    response_description="The import.",
    responses=_ERRORS,
)
async def cancel_import(import_id: ImportId, db: DB, key: InventoryKey):
    return await imports.cancel(db, _inventory(*key), import_id)


@router.post(
    "/hardware/imports/{import_id}/resume",
    response_model=ImportOut,
    summary="Continue a hardware import",
    description="Goes on where it stopped.",
    response_description="The import.",
    responses=_ERRORS,
)
async def resume_import(import_id: ImportId, db: DB, key: InventoryKey):
    return await imports.resume(db, _inventory(*key), import_id)


set_import_mapping.body_model = MappingIn  # read by services.ext_openapi
apply_import.body_model = ImportSelectIn
import_from_library.body_model = LibraryImportIn
export_ticked.body_model = ExportIn
