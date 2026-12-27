"""Shared tags and categories: only admins change or remove them."""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

ROUTES = [
    ("PATCH", "/api/tags/{tag}", {"name": "renamed"}),
    ("PATCH", "/api/tags/{tag}", {"color": "#000000"}),
    ("DELETE", "/api/tags/{tag}", None),
    ("POST", "/api/tags/{tag}/merge", {"into_id": "{other}"}),
    ("POST", "/api/tags/bulk-delete", {"ids": ["{tag}"]}),
    ("POST", "/api/tags/bulk-merge", {"ids": ["{tag}"], "into_id": "{other}"}),
    ("POST", "/api/tags/bulk-update", {"ids": ["{tag}"], "color": "#000000"}),
    ("PATCH", "/api/categories/{category}", {"name": "renamed"}),
    ("DELETE", "/api/categories/{category}", None),
]


def _fill(value, ids: dict[str, int]):
    if isinstance(value, dict):
        return {k: _fill(v, ids) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, ids) for v in value]
    if isinstance(value, str) and value[1:-1] in ids and value.startswith("{"):
        return ids[value[1:-1]]
    return value


async def _seed(client: httpx.AsyncClient) -> dict[str, int]:
    ids = {}
    for key, url, name in (
        ("tag", "/api/tags", "shared"),
        ("other", "/api/tags", "other"),
        ("category", "/api/categories", "Shared"),
    ):
        r = await client.post(url, json={"name": name})
        assert r.status_code == 201, r.text
        ids[key] = r.json()["id"]
    return ids


async def _vocabulary(client: httpx.AsyncClient) -> tuple[list, list]:
    return (await client.get("/api/tags")).json(), (await client.get("/api/categories")).json()


@pytest.mark.parametrize("method,path,body", ROUTES)
async def test_member_cannot_change_shared_vocabulary(
    authenticated_client: httpx.AsyncClient,
    member_client: httpx.AsyncClient,
    method: str,
    path: str,
    body: dict | None,
) -> None:
    ids = await _seed(authenticated_client)
    before = await _vocabulary(authenticated_client)

    r = await member_client.request(method, path.format(**ids), json=_fill(body, ids))

    assert r.status_code == 403, r.text
    assert r.json()["detail"] == "only an admin can change shared tags and categories"
    assert await _vocabulary(authenticated_client) == before


@pytest.mark.parametrize("method,path,body", ROUTES)
async def test_admin_can_change_shared_vocabulary(
    authenticated_client: httpx.AsyncClient, method: str, path: str, body: dict | None
) -> None:
    ids = await _seed(authenticated_client)
    before = await _vocabulary(authenticated_client)

    r = await authenticated_client.request(method, path.format(**ids), json=_fill(body, ids))

    assert r.status_code in (200, 204), r.text
    assert await _vocabulary(authenticated_client) != before


async def test_member_can_still_create_and_apply(member_client: httpx.AsyncClient) -> None:
    ids = await _seed(member_client)
    model = (await member_client.post("/api/models", json={"name": "mine"})).json()
    url = f"/api/models/{model['id']}/tags"

    assert (await member_client.put(url, json={"tag_ids": [ids["tag"]]})).status_code == 200
    assert (await member_client.post(url, json={"name": "inline"})).status_code == 201
    assert (await member_client.delete(f"{url}/inline")).status_code == 204
    r = await member_client.patch(
        f"/api/models/{model['slug']}", json={"category_id": ids["category"]}
    )
    assert r.status_code == 200, r.text
