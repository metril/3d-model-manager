"""Shared by test_assemblies.py and test_design_sources.py."""

from __future__ import annotations

from sqlalchemy import select

from app.models import BlobParts, File
from app.models.enums import PartsStatus
from app.services.blob_parts import PARTS_VERSION

BASE = "/api/ext/v2/library"
NEW = {"If-None-Match": "*"}


def match(version: int) -> dict[str, str]:
    return {"If-Match": f'"v{version}"'}


async def mint(session) -> dict[str, str]:
    r = await session.post("/api/settings/api-keys", json={"label": "k", "scopes": ["library"]})
    assert r.status_code == 201, r.text
    return {"X-API-Key": r.json()["key"]}


async def make_model(client, h) -> tuple[int, int]:
    r = await client.post(f"{BASE}/models", json={"name": "Panel"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["id"], r.json()["current_version_id"]


async def upload(client, h, vid: int, path: str, content: bytes | None = None) -> dict:
    r = await client.put(
        f"{BASE}/versions/{vid}/files",
        params={"path": path, "allow_duplicate": True},
        content=content or path.encode(),
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()


def part(key: str, fingerprint: str | None = None) -> dict:
    return {
        "key": key,
        "name": key,
        "path": [key],
        "node": "p0000",
        "bbox": [[0, 0, 0], [1, 2, 3]],
        "triangles": 12,
        "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
        "color": "#d0d0d0",
        "fingerprint": fingerprint or f"fp-{key}",
    }


async def set_parts(db, blob_hash: str, *parts, state: str = "ok") -> None:
    row = await db.get(BlobParts, blob_hash, populate_existing=True)
    if row is None:
        row = BlobParts(blob_hash=blob_hash)
        db.add(row)
    row.version, row.status, row.attempts = PARTS_VERSION, PartsStatus(state), 1
    row.parts = [p if isinstance(p, dict) else part(p) for p in parts] if state == "ok" else None
    row.error = None if state == "ok" else "cannot read /srv/secret/dir/out.3mf"
    await db.commit()


async def file_id(db, vid: int, path: str) -> int:
    return (
        await db.execute(select(File.id).where(File.revision_id == vid, File.rel_path == path))
    ).scalar_one()


def component(cid: str, path: str, part_key: str | None = None, **extra) -> dict:
    return {"id": cid, "name": cid, "ref": {"path": path, "part": part_key}, **extra}
