"""Adding a slice to a model (``POST /files/{id}/slice``, a slice-only pipeline
run and the ext v2 route) is for its owner or an admin. Queueing, which slices
on dispatch, stays open to everyone who may print."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from app.models.enums import QueueState
from app.models.library import File, Model, PrintQueueEntry
from app.tasks import slicing
from tests.server_helpers import set_server
from tests.test_pipelines import FakeClient, _fetch_stub, _setup  # noqa: F401

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


@pytest.fixture
async def world(db_session, seed_file, make_user, login_as, monkeypatch, sliced_3mf_bytes):
    """A model owned by one member, plus another member and an admin."""
    f, recipe = await _setup(db_session, seed_file, "own")
    users = {
        "owner": await make_user("member"),
        "other": await make_user("member"),
        "admin": await make_user("admin"),
    }
    model = await db_session.scalar(select(Model).where(Model.slug == "own"))
    model.created_by_user_id = users["owner"].id
    await db_session.commit()
    await set_server(slicer_enabled=True, slicer_url="http://s:1")
    fake = FakeClient(sliced_3mf_bytes)
    monkeypatch.setattr(slicing, "client_from_config", lambda cfg: fake)
    clients = {name: await login_as(u) for name, u in users.items()}
    return f, recipe, clients, fake


async def _pipeline(admin: httpx.AsyncClient, recipe_id: int, steps: list) -> int:
    r = await admin.post(
        "/api/slicer-pipelines", json={"name": "p", "recipe_id": recipe_id, "steps": steps}
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("who,code", [("owner", 201), ("other", 403), ("admin", 201)])
async def test_slice_routes(world, client, who: str, code: int) -> None:
    f, recipe, clients, _ = world
    c = clients[who]
    r = await c.post(f"/api/files/{f.id}/slice", json={"recipe_id": recipe.id})
    assert r.status_code == code, r.text

    pid = await _pipeline(clients["admin"], recipe.id, [])
    r = await c.post(f"/api/slicer-pipelines/{pid}/run", json={"file_id": f.id})
    assert r.status_code == code, r.text

    key = (
        await c.post("/api/settings/api-keys", json={"label": "k", "scopes": ["read", "queue"]})
    ).json()["key"]
    r = await client.post(
        f"/api/ext/v2/files/{f.id}/slice",
        json={"recipe_id": recipe.id},
        headers={"X-API-Key": key},
    )
    assert r.status_code == code, r.text
    if code == 403:
        assert "print or queue" in r.json()["detail"]


@pytest.mark.parametrize("route", ["queue", "pipeline", "ext_v2"])
async def test_non_owner_can_queue_an_unsliced_file_and_it_slices(
    world, client, db_session, route: str
) -> None:
    f, recipe, clients, fake = world
    other = clients["other"]
    body = {"file_id": f.id, "recipe_id": recipe.id}
    if route == "queue":
        r = await other.post("/api/queue", json=body)
    elif route == "pipeline":
        pid = await _pipeline(clients["admin"], recipe.id, [{"kind": "queue"}])
        r = await other.post(f"/api/slicer-pipelines/{pid}/run", json={"file_id": f.id})
    else:
        key = (
            await other.post("/api/settings/api-keys", json={"label": "k", "scopes": ["queue"]})
        ).json()["key"]
        r = await client.post("/api/ext/v2/queue", json=body, headers={"X-API-Key": key})
    assert r.status_code == 201, r.text
    data = r.json()
    entry_id = data["queue_entry"]["id"] if route == "pipeline" else data["id"]

    entry = await db_session.get(PrintQueueEntry, entry_id, populate_existing=True)
    entry.state = QueueState.SLICING
    await db_session.commit()
    slicing.slice_file(entry_id)

    entry = await db_session.get(PrintQueueEntry, entry_id, populate_existing=True)
    assert entry.state == QueueState.READY, entry.last_error
    assert fake.calls
    assert await db_session.get(File, entry.sliced_file_id) is not None
