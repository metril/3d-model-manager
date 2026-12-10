"""E1: resolved profile settings, overrides, compare, save-as."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SlicerProfile
from app.models.enums import ProfileKind, ProfileSource
from app.services import profile_settings as ps


def _row(id_: int, name: str, data: dict, source=ProfileSource.BUILTIN, kind=ProfileKind.FILAMENT):
    return SlicerProfile(id=id_, name=name, kind=kind, data=data, source=source)


# -- pure unit ---------------------------------------------------------------


def test_resolve_chain_and_flags():
    root = _row(
        1, "Root", {"nozzle_temperature": ["200"], "fan_min_speed": ["20"]}, ProfileSource.SYNCED
    )
    mid = _row(2, "Mid", {"inherits": "Root", "fan_min_speed": ["30"]})
    leaf = _row(3, "Leaf", {"inherits": "Mid", "nozzle_temperature": ["210"], "notes_x": "a"})
    eff, parent = ps.resolved_pair(leaf, [mid, root])
    assert eff["nozzle_temperature"] == ["210"] and eff["fan_min_speed"] == ["30"]
    assert parent == {"nozzle_temperature": ["200"], "fan_min_speed": ["30"]}
    built = ps.build_settings(leaf, [mid, root])
    s = built["settings"]
    assert s["nozzle_temperature"]["changed"] and not s["nozzle_temperature"]["inherited"]
    assert s["fan_min_speed"]["inherited"] and not s["fan_min_speed"]["changed"]
    assert s["notes_x"]["tab"] == "Other"
    assert built["changed_count"] == 2
    assert "inherits" not in s


def test_reset_and_set_apply_edit():
    data = {"inherits": "P", "nozzle_temperature": ["210"], "extra": "x"}
    parent = {"nozzle_temperature": ["200"]}
    out = ps.apply_edit(data, parent, {"fan_min_speed": ["40"]}, ["nozzle_temperature", "extra"])
    assert out["nozzle_temperature"] == ["200"] and "extra" not in out
    assert out["fan_min_speed"] == ["40"] and out["inherits"] == "P"


def test_empty_compatible_printers_not_inherited():
    parent = _row(1, "P", {"compatible_printers": ["A1"]}, ProfileSource.SYNCED)
    child = _row(2, "C", {"inherits": "P", "compatible_printers": []})
    s = ps.build_settings(child, [parent])["settings"]["compatible_printers"]
    assert s["value"] == [] and s["changed"] and not s["inherited"]
    assert s["parent_value"] == ["A1"]


def test_validate_edit():
    eff = {"nozzle_temperature": ["200"]}
    k = ProfileKind.FILAMENT
    assert ps.validate_edit(eff, k, {"nozzle_temperature": ["1"]}, []) is None
    assert ps.validate_edit(eff, k, {"compatible_printers": []}, []) is None
    assert ps.validate_edit(eff, k, {"bogus_key": "1"}, [])
    assert ps.validate_edit(eff, k, {"nozzle_temperature": "1"}, [])
    assert ps.validate_edit(eff, k, {"inherits": "x"}, [])
    assert ps.validate_edit(eff, k, {"nozzle_temperature": None}, [])


def test_compare_rows():
    a = _row(1, "A", {"x": "1", "y": "2"})
    b = _row(2, "B", {"x": "1", "y": "3", "z": "9"})
    rows = {r["key"]: r for r in ps.compare([(a, dict(a.data)), (b, dict(b.data))])}
    assert rows["x"]["all_equal"] and not rows["y"]["all_equal"] and not rows["z"]["all_equal"]
    assert rows["z"]["values"] == {1: None, 2: "9"}


# -- API ---------------------------------------------------------------------


async def _seed(db: AsyncSession, name: str, data: dict, source=ProfileSource.BUILTIN) -> int:
    p = SlicerProfile(name=name, kind=ProfileKind.FILAMENT, data=data, source=source)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p.id


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_settings_get_patch_reset(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession
):
    await _seed(
        db_session,
        "Sys PLA",
        {"nozzle_temperature": ["200"], "compatible_printers": ["A1"]},
        ProfileSource.SYNCED,
    )
    pid = await _seed(db_session, "My PLA", {"inherits": "Sys PLA", "nozzle_temperature": ["205"]})
    r = await authenticated_client.get(f"/api/profiles/{pid}/settings")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["parent"]["name"] == "Sys PLA" and body["changed_count"] == 1
    assert body["settings"]["compatible_printers"]["inherited"] is True
    assert body["sections"] and not body["read_only"]

    r = await authenticated_client.patch(
        f"/api/profiles/{pid}/settings",
        json={"set": {"compatible_printers": [], "fan_min_speed": ["50"]}},
    )
    assert r.status_code == 200, r.text
    s = r.json()["settings"]
    assert s["compatible_printers"]["value"] == [] and s["compatible_printers"]["changed"]
    again = await authenticated_client.get(f"/api/profiles/{pid}/settings")
    assert again.json()["settings"]["compatible_printers"]["value"] == []

    r = await authenticated_client.patch(
        f"/api/profiles/{pid}/settings",
        json={"reset": ["nozzle_temperature", "compatible_printers"]},
    )
    s = r.json()["settings"]
    assert s["nozzle_temperature"]["value"] == ["200"] and not s["nozzle_temperature"]["changed"]
    assert s["compatible_printers"]["value"] == ["A1"]

    r = await authenticated_client.patch(
        f"/api/profiles/{pid}/settings", json={"set": {"nope_key": "1"}}
    )
    assert r.status_code == 422


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_system_profile_read_only(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession
):
    pid = await _seed(db_session, "Sys", {"nozzle_temperature": ["200"]}, ProfileSource.SYNCED)
    r = await authenticated_client.patch(
        f"/api/profiles/{pid}/settings", json={"set": {"nozzle_temperature": ["1"]}}
    )
    assert r.status_code == 409
    assert (await authenticated_client.get(f"/api/profiles/{pid}/settings")).json()["read_only"]


@pytest.mark.usefixtures("library_root", "data_dir")
async def test_compare_and_save_as(
    authenticated_client: httpx.AsyncClient, db_session: AsyncSession
):
    a = await _seed(db_session, "CmpA", {"x_key": "1", "y_key": "2"}, ProfileSource.SYNCED)
    b = await _seed(db_session, "CmpB", {"x_key": "1", "y_key": "3"})
    r = await authenticated_client.get(f"/api/profiles/compare?ids={a},{b}")
    assert r.status_code == 200, r.text
    rows = {row["key"]: row for row in r.json()["rows"]}
    assert rows["x_key"]["all_equal"] and not rows["y_key"]["all_equal"]
    assert rows["y_key"]["values"] == {str(a): "2", str(b): "3"}
    assert (await authenticated_client.get(f"/api/profiles/compare?ids={a}")).status_code == 422

    r = await authenticated_client.post(
        f"/api/profiles/{a}/settings/save-as", json={"name": "CmpC", "set": {"y_key": "7"}}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["parent"]["name"] == "CmpA" and body["changed_count"] == 1
    assert body["settings"]["y_key"]["value"] == "7"
    dup = await authenticated_client.post(
        f"/api/profiles/{a}/settings/save-as", json={"name": "CmpC"}
    )
    assert dup.status_code == 409
