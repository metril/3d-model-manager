"""Browsing the catalogue in groups, and exporting any part of it."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.services import hardware_search
from tests.test_hardware import add, member, mint, rds  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")


def screw(thread, length, head="socket", **more):
    return {"spec": {"category": "screw", "head": head, "thread": thread, "length": length, **more}}


def custom(kind, label=None):
    spec = {"category": "custom", "kind": kind, **({"label": label} if label else {})}
    return {"spec": spec}


PARTS = [
    screw("M10", 20),
    screw("M3", 10),
    screw("M3", 8),
    screw("M3", 100),
    screw("M3", 8, material="brass"),
    screw("M2.5", 6),
    screw("M2", 6),
    screw("M3", 8, head="button"),
    {"spec": {"category": "insert", "thread": "M3", "length": 4, "outside_diameter": 4.6}},
    {"spec": {"category": "bearing", "code": "608", "bore": 8, "outside_diameter": 22, "width": 7}},
    {"spec": {"category": "magnet", "shape": "disc", "diameter": 6, "thickness": 2}},
    {"spec": {"category": "pin", "diameter": 3, "length": 10}},
    custom("Clip", "Small"),
    custom("clip", "small"),
    custom("Clip"),
    custom("Hinge"),
]


@pytest.fixture
async def filled(authenticated_client):
    results = await add(authenticated_client, *PARTS)
    assert [r["status"] for r in results if r["status"] == "invalid"] == []
    return authenticated_client


async def get(client, url, **params):
    r = await client.get(url, params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def groups(client, **params):
    return await get(client, "/api/hardware/groups", **params)


async def opened(client, group, **params):
    of = {"category": group["category"], "group": group["key"]}
    if group["kind"]:
        of["kind"] = group["kind"]
    return await get(client, "/api/hardware", sort="length", **of, **params)


@pytest.mark.parametrize(
    "params", [{}, {"q": "m3"}, {"thread": "M3", "length_to": 10}, {"q": "m3x8 shcs"}]
)
async def test_each_group_opens_to_its_count(filled, params):
    found = await groups(filled, **params)
    for group in found["groups"]:
        page = await opened(filled, group, **params)
        assert page["total"] == group["count"] == len(page["items"]), group
    listed = await get(filled, "/api/hardware", **params)
    assert found["total"] == listed["total"] == sum(g["count"] for g in found["groups"])


async def test_groups_sort_as_sizes_and_keep_parts_without_one(filled):
    found = (await groups(filled))["groups"]
    sockets = [g["size"] for g in found if g["variant"] == "socket"]
    assert sockets == ["M2", "M2.5", "M3", "M10"]
    clips = [g for g in found if g["kind"] and g["kind"].lower() == "clip"]
    assert [(g["size"] and g["size"].lower(), g["count"]) for g in clips] == [
        ("small", 1),
        (None, 1),
    ]
    assert [g["size"] for g in found if g["category"] == "bearing"] == ["8"]
    assert [g["variant"] for g in found if g["category"] == "insert"] == ["heat_set"]
    assert [g["variant"] for g in found if g["category"] == "magnet"] == ["disc"]


async def test_groups_are_paged_and_list_threads(filled):
    whole = await groups(filled, category="screw", thread="M3")
    assert whole["threads"] == ["M2", "M2.5", "M3", "M10"]
    one = await groups(filled, category="screw", page_size=2)
    rest = await groups(filled, category="screw", page_size=200, cursor=one["next_cursor"])
    keys = [g["key"] for g in one["groups"] + rest["groups"]]
    assert keys == [g["key"] for g in (await groups(filled, category="screw"))["groups"]]
    assert rest["next_cursor"] is None


async def test_groups_offer_a_typed_part(authenticated_client):
    found = await groups(authenticated_client, q="m3x8 shcs")
    assert [s["spec"]["length"] for s in found["suggested"]] == [8]
    assert found["groups"] == [] and found["total"] == 0


async def test_lengths_sort_as_numbers(filled):
    page = await get(filled, "/api/hardware", thread="M3", head="socket", sort="length")
    assert [i["spec"]["length"] for i in page["items"]] == [8, 8, 10, 100]
    page = await get(filled, "/api/hardware", category="screw", length_from=10, length_to=20)
    assert sorted(i["spec"]["length"] for i in page["items"]) == [10, 20]


async def test_an_insert_of_the_usual_style_is_heat_set(filled):
    assert (await get(filled, "/api/hardware", head="heat_set"))["total"] == 1


async def test_mine_is_my_stock(filled):
    (item,) = (await get(filled, "/api/hardware", q="m10"))["items"]
    r = await filled.post(
        "/api/hardware-stock", json={"entries": [{"hardware_id": item["id"], "quantity": 3}]}
    )
    assert r.status_code == 200, r.text
    assert (await groups(filled, mine=True))["total"] == 1
    assert (await get(filled, "/api/hardware", mine=True))["total"] == 1


# -- export ---------------------------------------------------------------


async def ids_of(client, **params) -> list[int]:
    return [i["id"] for i in (await get(client, "/api/hardware", page_size=200, **params))["items"]]


async def export(client, body, url="/api/hardware/export", **kw):
    r = await client.post(url, json=body, **kw)
    assert r.status_code == 200, r.text
    return r


def rows_of(content: bytes) -> int:
    total = 0
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for resource in json.loads(zf.read("datapackage.json"))["resources"]:
            if resource.get("part:role") == "parts":
                total += len(zf.read(resource["path"]).decode().strip().splitlines()) - 1
    return total


def names_in(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        return sorted(n.rsplit("/", 1)[-1] for n in zf.namelist() if n.startswith("files/"))


async def sel(client, body) -> int:
    counted = (await export(client, body | {"count": True})).json()
    assert rows_of((await export(client, body)).content) == counted["parts"]
    return counted["parts"]


async def group_of(client, **params) -> dict:
    (group,) = (await groups(client, **params))["groups"]
    return {"category": group["category"], "kind": group["kind"], "key": group["key"]}


async def test_export_groups_search_and_exclusions(filled):
    m3 = await group_of(filled, thread="M3", head="socket")
    clip = await group_of(filled, kind="Clip", category="custom", q="small")
    assert await sel(filled, {"groups": [m3]}) == 4
    assert await sel(filled, {"groups": [m3 | {"length_to": 10}]}) == 3
    assert await sel(filled, {"groups": [m3, clip | {"q": "small"}]}) == 5
    short = await ids_of(filled, thread="M3", head="socket", length_to=8)
    assert await sel(filled, {"groups": [m3], "exclude": short[:1]}) == 3
    (ten,) = await ids_of(filled, q="m10")
    assert await sel(filled, {"groups": [m3], "ids": [ten]}) == 5
    # a part picked on its own stays though its group leaves it out
    assert await sel(filled, {"groups": [m3], "ids": short[:1], "exclude": short}) == 3
    assert await sel(filled, {"match": {"q": "m3x8 shcs"}}) == len(
        await ids_of(filled, q="m3x8 shcs")
    )
    assert await sel(filled, {"match": {"category": "custom", "kind": "CLIP"}}) == 2
    assert await sel(filled, {}) == len(PARTS) - 1  # two spellings of one clip
    assert await sel(filled, {"ids": []}) == 0


async def test_export_files_none_cad_or_all(filled):
    (ten,) = await ids_of(filled, q="m10")
    for name, body in (("a.step", b"cad"), ("b.pdf", b"doc!!")):
        r = await filled.put(f"/api/hardware/{ten}/files", params={"name": name}, content=body)
        assert r.status_code == 200, r.text
    for files, names, size in (
        ("none", [], 0),
        ("cad", ["a.step"], 3),
        ("all", ["a.step", "b.pdf"], 8),
        (False, [], 0),
        (True, ["a.step", "b.pdf"], 8),
    ):
        body = {"ids": [ten], "files": files}
        counted = (await export(filled, body | {"count": True})).json()
        assert (counted["parts"], counted["files"], counted["bytes"]) == (1, len(names), size)
        assert names_in((await export(filled, body)).content) == names, files
        address = str(files).lower() if isinstance(files, bool) else files
        r = await filled.get("/api/hardware/export", params={"ids": ten, "files": address})
        assert names_in(r.content) == names, files


@pytest.mark.parametrize(
    "body",
    [
        {"files": "some"},
        {"groups": [{"category": "screw"}]},
        {"groups": [{"category": "screw", "key": "nobar"}]},
        {"match": {"q": "a\u0000"}},
        {"exclude": [2**70]},
    ],
)
async def test_export_refuses_what_it_cannot_read(authenticated_client, body):
    assert (await authenticated_client.post("/api/hardware/export", json=body)).status_code == 422


@pytest.mark.parametrize("params", [{"group": "x"}, {"category": "screw", "group": "nobar"}])
async def test_a_group_needs_its_category_and_key(authenticated_client, params):
    assert (await authenticated_client.get("/api/hardware", params=params)).status_code == 422


async def test_export_with_a_key(client, member):  # noqa: F811
    await add(member, screw("M3", 8), screw("M3", 10))
    url = "/api/ext/v2/library/hardware/export"
    group = {"category": "screw", "key": "socket|M3", "mine": False}
    key = await mint(member, "library")
    r = await export(client, {"groups": [group], "count": True}, url, headers=key)
    assert r.json() == {"parts": 2, "files": 0, "bytes": 0, "sourced": 0}
    body = {"ids": (await ids_of(member))[:1], "files": True}
    assert rows_of((await export(client, body, url, headers=key)).content) == 1
    r = await client.get(url, params={"files": "cad"}, headers=key)
    assert rows_of(r.content) == 2
    # one's own stock is inventory
    r = await client.post(url, json={"match": {"mine": True}}, headers=key)
    assert r.status_code == 403, r.text


# -- review fixes ----------------------------------------------------------

ODD = [
    screw("2/0 AWG", 8),
    screw("1/0-20", 8),
    screw("1/4-20", 8),
    screw("#4-40", 8),
    custom("Wire", "2/0 AWG"),
    custom("Wire", "1/0"),
    custom("Wire", "1/4 in"),
    custom("Wire", "# 0"),
]


async def test_any_size_text_still_groups(authenticated_client):
    results = await add(authenticated_client, *ODD)
    assert [r for r in results if r["status"] == "invalid"] == []
    found = await groups(authenticated_client)
    assert found["total"] == len(ODD)
    assert len(found["threads"]) == 4
    for group in found["groups"]:
        assert (await opened(authenticated_client, group))["total"] == group["count"], group
    # a label is not a thread: it sorts as text
    labels = [g["size"] for g in found["groups"] if g["category"] == "custom"]
    assert labels == sorted(labels, key=lambda v: hardware_search.natural(v.lower()))


SPELLINGS = [
    ("Clip\u00a0A", "clip a"),
    ("\u039f\u0394\u039f\u03a3", "\u03bf\u03b4\u03bf\u03c3"),
    ("\u0130ris", "iris"),
    ("Wide  gap", "wide gap"),
]


@pytest.mark.parametrize("first,second", SPELLINGS)
async def test_counts_lists_and_export_read_a_spelling_alike(authenticated_client, first, second):
    client = authenticated_client
    await add(client, custom(first, first), custom(second, second), custom(first, "other"))
    found = await groups(client)
    assert sum(g["count"] for g in found["groups"]) == found["total"]
    for group in found["groups"]:
        of = {"category": "custom", "kind": group["kind"], "key": group["key"]}
        assert (await opened(client, group))["total"] == group["count"], group
        counted = await export(client, {"groups": [of], "count": True})
        assert counted.json()["parts"] == group["count"], group
    for kind in await get(client, "/api/hardware/kinds"):
        params = {"category": "custom", "kind": kind["kind"]}
        assert (await get(client, "/api/hardware", **params))["total"] == kind["count"]
        counted = await export(client, {"match": params, "count": True})
        assert counted.json()["parts"] == kind["count"]


async def test_kinds_are_counted_under_the_search_but_not_the_kind(filled):
    found = await groups(filled, q="m3", category="screw")
    counts = {(k["category"], (k["kind"] or "").lower()): k["count"] for k in found["kinds"]}
    assert counts[("screw", "")] == found["total"]
    assert counts[("insert", "")] == 1
    assert counts[("bearing", "")] == 0
    every = await get(filled, "/api/hardware/kinds")
    assert [(k["category"], k["kind"]) for k in found["kinds"]] == [
        (k["category"], k["kind"]) for k in every
    ]


async def test_a_short_search_names_each_groups_parts(filled):
    found = await groups(filled, q="m3")
    listed = await ids_of(filled, q="m3")
    assert sorted(i for g in found["groups"] for i in g["ids"]) == sorted(listed)
    assert all(len(g["ids"]) == g["count"] for g in found["groups"])


@pytest.mark.parametrize("bad", [0, -1, 2**70])
async def test_a_keys_export_bounds_its_ids(client, member, bad):  # noqa: F811
    key = await mint(member, "library")
    url = "/api/ext/v2/library/hardware/export"
    r = await client.get(url, params={"ids": bad}, headers=key)
    assert r.status_code == 422, r.text
    r = await client.post(url, json={"ids": [bad]}, headers=key)
    assert r.status_code == 422, r.text


async def test_export_of_a_keys_own_stock(client, member):  # noqa: F811
    added = await add(member, screw("M3", 8), screw("M3", 10))
    body = {"entries": [{"hardware_id": added[0]["item"]["id"], "quantity": 2}]}
    key = await mint(member, "library", "inventory")
    r = await client.post("/api/ext/v2/library/hardware-stock", json=body, headers=key)
    assert r.status_code == 200, r.text
    url = "/api/ext/v2/library/hardware/export"
    r = await export(client, {"match": {"mine": True}, "count": True}, url, headers=key)
    assert r.json()["parts"] == 1
    group = {"category": "screw", "key": "socket|M3", "mine": True}
    r = await export(client, {"groups": [group]}, url, headers=key)
    assert rows_of(r.content) == 1
