"""Colours of assembly parts."""

import pytest
from sqlalchemy import select

from app.models import RevisionAssembly
from tests.assembly_helpers import BASE, NEW, component, make_model, mint, upload

pytestmark = pytest.mark.usefixtures("library_root")


async def _setup(client) -> tuple[dict, int, int]:
    h = await mint(client)
    mid, vid = await make_model(client, h)
    await upload(client, h, vid, "a.stl")
    r = await client.put(
        f"{BASE}/versions/{vid}/assembly",
        json={"components": [component("a", "a.stl"), component("b", "a.stl", color="#AABBCC")]},
        headers={**h, **NEW},
    )
    assert r.status_code == 200, r.text
    assert [c["color"] for c in r.json()["components"]] == [None, "#aabbcc"]
    return h, mid, vid


async def test_set_colors_merges_and_keeps_layout(authenticated_client, db_session):
    client = authenticated_client
    h, _, vid = await _setup(client)
    layout = select(RevisionAssembly.layout_hash)
    before = await db_session.scalar(layout)
    r = await client.patch(
        f"/api/revisions/{vid}/assembly/colors", json={"colors": {"a": "#FF8800"}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    assert [c["color"] for c in r.json()["components"]] == ["#ff8800", "#aabbcc"]
    r = await client.patch(
        f"{BASE}/versions/{vid}/assembly/colors", json={"colors": {"b": None}}, headers=h
    )
    assert [c["color"] for c in r.json()["components"]] == ["#ff8800", None]
    assert r.headers["etag"] == '"v3"'
    assert await db_session.scalar(layout) == before


@pytest.mark.parametrize(
    "body",
    [
        {"colors": {}},
        {"colors": {"a": "red"}},
        {"colors": {"a": "#fff"}},
        {"colors": {"nope": "#000000"}},
        {"colors": {"a": "#000000"}, "extra": 1},
    ],
)
async def test_bad_colors_are_refused(authenticated_client, body):
    _, _, vid = await _setup(authenticated_client)
    r = await authenticated_client.patch(f"/api/revisions/{vid}/assembly/colors", json=body)
    assert r.status_code == 422, r.text


async def test_colors_need_the_current_version(authenticated_client):
    client = authenticated_client
    _, mid, vid = await _setup(client)
    r = await client.post(f"/api/models/{mid}/revisions", json={})
    assert r.status_code == 201, r.text
    r = await client.patch(f"/api/revisions/{vid}/assembly/colors", json={"colors": {"a": None}})
    assert r.status_code == 409, r.text
