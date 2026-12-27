"""Retrying and dismissing an import is for its creator or an admin; an import
with no creator (collection sync, watched folder) is admin-only."""

from __future__ import annotations

import pytest

from app.models.enums import ImportSite, ImportState
from app.models.system import Import
from app.services import imports as imports_service

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
async def world(db_session, make_user, login_as, monkeypatch):
    monkeypatch.setattr(
        imports_service.import_from_url, "apply_async", lambda *, args, task_id: None
    )
    users = {role: await make_user(role) for role in ("member", "viewer", "admin")}
    users["other"] = await make_user("member")
    rows = {}
    for n, (name, creator) in enumerate(
        [("member", users["member"].id), ("other", users["other"].id), ("system", None)]
    ):
        imp = Import(
            url=f"https://fake.test/thing/{n}",
            site=ImportSite.THINGIVERSE,
            external_id=str(n),
            state=ImportState.FAILED,
            created_by_user_id=creator,
        )
        db_session.add(imp)
        rows[name] = imp
    await db_session.commit()
    ids = {name: imp.id for name, imp in rows.items()}
    return users, ids, {role: await login_as(u) for role, u in users.items()}


@pytest.mark.parametrize("action", ["retry", "dismiss"])
@pytest.mark.parametrize(
    "who,row,code",
    [
        ("member", "member", 200),
        ("member", "other", 403),
        ("member", "system", 403),
        ("viewer", "member", 403),
        ("admin", "other", 200),
        ("admin", "system", 200),
    ],
)
async def test_retry_and_dismiss(world, action: str, who: str, row: str, code: int) -> None:
    _, ids, clients = world
    r = await clients[who].post(f"/api/imports/{ids[row]}/{action}")
    assert r.status_code == code, r.text


@pytest.mark.parametrize("who,n", [("member", 1), ("viewer", 0), ("admin", 3)])
async def test_count_and_bulk_dismiss_cover_only_actionable(world, who: str, n: int) -> None:
    users, ids, clients = world
    c = clients[who]
    assert (await c.get("/api/imports/failed-count")).json() == {"count": n}
    # listing is unchanged: everyone sees every row
    items = (await c.get("/api/imports")).json()["items"]
    assert len(items) == 3
    assert {i["created_by_user_id"] for i in items} == {
        users["member"].id,
        users["other"].id,
        None,
    }
    r = await c.post("/api/imports/dismiss-failed")
    if who == "viewer":
        assert r.status_code == 403
        return
    assert r.json() == {"dismissed": n}
    assert (await c.get("/api/imports/failed-count")).json() == {"count": 0}
    assert (await clients["admin"].get("/api/imports/failed-count")).json() == {"count": 3 - n}
