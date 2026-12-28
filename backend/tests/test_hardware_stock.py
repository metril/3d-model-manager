# ruff: noqa: F811 (pytest fixtures named as arguments)
"""Hardware stock per maker: saving, matching, what is left to buy, and Finish."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import StorageLocation
from app.services import hardware_match as match
from app.services import hardware_stock
from app.services.library import OpError
from tests.test_guides import ASSEMBLY, env, guide, rds  # noqa: F401  (fixtures)
from tests.test_hardware import mint
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

_SCREW = {"category": "screw", "head": "socket", "thread": "M3", "length": 8}
_BLACK = _SCREW | {"material": "Steel A2", "finish": "black"}
STOCK = "/api/hardware-stock"


def _owned(stock_id: int, amount: int, exact: bool = False) -> match.Owned:
    return match.Owned(stock_id, 1, "s", None, None, None, Decimal(amount), None, exact)


def _shares(*lines: tuple[int, tuple, list]) -> list[dict[int, int]]:
    out = match.allocate(
        [(Decimal(need), match.Found(rows=rows, rank=rank)) for need, rank, rows in lines]
    )
    return [{o.stock_id: int(n) for o, n in kept} for kept in out]


def test_a_named_need_is_served_first():
    ruthex, other = _owned(1, 5), _owned(2, 4)
    shares = _shares((4, (False, 0), [ruthex, other]), (4, (True, 0), [ruthex]))
    assert shares == [{2: 4}, {1: 4}]  # in list order, the named one would be 3 short


def test_crossing_needs_are_rerouted():
    """ "A2" and "black" both may use the black A2 screws; the first takes them
    and has to give most back."""
    both, a2, black = _owned(1, 5), _owned(2, 4), _owned(3, 0)
    shares = _shares((4, (False, 1), [both, a2]), (5, (False, 1), [both, black]))
    assert shares == [{2: 4}, {1: 5}]


def test_a_path_over_two_lines_and_shortage():
    a, b, c = _owned(1, 2), _owned(2, 2), _owned(3, 2)
    shares = _shares((2, (False, 0), [a, b]), (2, (False, 0), [b, c]), (3, (False, 0), [a]))
    assert shares[2] == {1: 2}
    assert sum(sum(s.values()) for s in shares) == 6
    assert _shares((3, (True, 0), [a]), (3, (False, 0), [a])) == [{1: 2}, {}]


async def _add(env, *specs: dict, **extra) -> list[int]:
    items = [{"spec": s} | extra for s in specs]
    r = await env.session.post("/api/hardware", json={"items": items})
    return [x["item"]["id"] for x in r.json()["results"]]


async def _sources(env, hardware_id: int) -> dict[str, int]:
    found = (await env.session.get("/api/hardware", params={"page_size": 200})).json()["items"]
    entry = next(i for i in found if i["id"] == hardware_id)
    return {s["brand"]: s["id"] for s in entry["sources"]}


async def _save(env, *entries: dict) -> list[dict]:
    r = await env.session.post(STOCK, json={"entries": list(entries)})
    assert r.status_code == 200, r.text
    return r.json()["results"]


async def _page(env, **params) -> dict:
    r = await env.session.get(STOCK, params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_save_per_maker_and_list(env):
    (plain,) = await _add(env, _SCREW, brand="ruthex", hole_mm=2.5)
    (again,) = await _add(env, _SCREW, brand=" Ruthex ")
    ruthex = (await _sources(env, plain))["ruthex"]
    assert (again, list(await _sources(env, plain))) == (plain, ["ruthex"])
    results = await _save(
        env,
        {"hardware_id": plain, "source_id": ruthex, "quantity": 100, "unit_cost": 0.1},
        {"hardware_id": plain, "brand": "CNC Kitchen", "add": 40},
        {"hardware_id": plain, "quantity": 2},
        {"spec": _BLACK, "add": 3},
        {"hardware_id": plain, "brand": "RUTHEX", "add": 1},
        {"hardware_id": 999999, "quantity": 1},
        {"hardware_id": plain, "quantity": 1, "add": 1},
        {"spec": _SCREW | {"length": 9}, "add": -1},
        {"hardware_id": plain, "quantity": 1, "location_id": 999},
        {"hardware_id": plain, "source_id": 999999, "quantity": 1},
    )
    assert [r["status"] for r in results] == ["saved"] * 4 + ["invalid"] * 6, results
    assert [r["error"]["code"] for r in results[4:]] == [
        "duplicate",
        "unknown_hardware",
        "invalid",
        "below_zero",
        "unknown_location",
        "unknown_source",
    ]
    group = results[0]["stock"]
    assert (group["total"], group["size_total"], len(group["parts"])) == (142, 145, 3)

    first = await _page(env, limit=1)
    rest = await _page(env, limit=1, cursor=first["next_cursor"])
    assert (first["total"], rest["next_cursor"]) == (2, None)
    assert first["items"][0]["base_key"] == rest["items"][0]["base_key"]
    assert (await _page(env, q="m3 8 black"))["total"] == 1
    assert (await _page(env, q="cnc"))["total"] == 1
    assert (await _page(env, category="nut", owner="all"))["total"] == 0

    stock_id = results[2]["stock_id"]  # maker not known
    r = await env.session.patch(f"{STOCK}/{stock_id}", json={"quantity": 2.5, "notes": "n"})
    assert r.json()["total"] == 142.5, r.text
    (changed,) = await _save(env, {"hardware_id": plain, "add": -2.5, "notes": None})
    part = next(p for p in changed["stock"]["parts"] if p["id"] == stock_id)
    assert (part["quantity"], part["notes"], part["source"]) == (0, None, None)

    found = (await env.session.get("/api/hardware", params={"q": "m3 8"})).json()["items"]
    assert {i["id"]: i["mine"] for i in found}[plain] == 140
    r = await env.session.get(f"{STOCK}/export.csv")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert sorted(row["quantity"] for row in rows) == ["0", "100", "3", "40"]

    url = f"/api/hardware/{plain}/sources"
    r = await env.session.delete(f"{url}/{ruthex}")
    assert r.status_code in (403, 409), r.text  # in stock
    r = await env.session.post(url, json={"brand": "ruthex"})
    assert (r.status_code, r.json()["code"]) == (409, "exists"), r.text
    r = await env.session.post(url, json={"hole_mm": 3})
    assert r.status_code == 422, r.text
    assert (await env.session.delete(f"{STOCK}/{stock_id}")).status_code == 204


async def test_one_query_for_many_needs(env):
    plain, black, a2 = await _add(env, _SCREW, _BLACK, _SCREW | {"material": "steel a2"})
    await _save(
        env,
        {"hardware_id": plain, "quantity": 1},
        {"hardware_id": black, "brand": "x", "quantity": 5},
    )
    owner = (await _page(env))["items"][0]["owner"]["id"]
    x = (await _sources(env, black))["x"]
    found = await match.matching_ids(
        env.db, owner, [(plain, None), (black, None), (a2, None), (plain, x)]
    )
    assert {k: [o.hardware_id for o in f.rows] for k, f in found.items()} == {
        (plain, None): [plain, black],  # the exact entry first
        (black, None): [black],
        (a2, None): [black],
        (plain, x): [black],
    }
    assert found[(plain, x)].unknown == 1


async def _setup(env) -> tuple[str, int, int, int]:
    """Two lines of one screw, the second ruthex only, and a custom line."""
    plain, black = await _add(env, _SCREW, _BLACK, brand="ruthex")
    ruthex = (await _sources(env, plain))["ruthex"]
    assert (await env.put(ASSEMBLY, kind="assembly")).status_code == 200
    doc = guide()
    doc["items"] = [
        {"id": "s", "hardware_id": plain, "quantity": 4},
        {"id": "t", "hardware_id": plain, "quantity": 4, "brand": "Ruthex"},
        {"id": "n", "name": "=Tape", "quantity": 1.5, "unit": "m"},
    ]
    r = await env.session.put(
        f"/api/revisions/{env.vid}/guide", content=json.dumps(doc), headers={"If-None-Match": "*"}
    )
    assert r.status_code == 200, r.text
    line = r.json()["items"][1]
    assert (line["source_id"], line["source"]["brand"]) == (ruthex, "ruthex"), line
    assert "brand" not in line
    return f"/api/revisions/{env.vid}/guide/build", plain, black, ruthex


async def test_to_buy_cost_finish_and_undo(env):
    url, plain, _, ruthex = await _setup(env)
    saved = await _save(
        env,
        {"hardware_id": plain, "source_id": ruthex, "quantity": 5, "unit_cost": 0.5},
        {"hardware_id": plain, "brand": "cnc", "quantity": 4, "unit_cost": 0.25},
        {"hardware_id": plain, "quantity": 7},
    )
    one, two, three = (r["stock_id"] for r in saved)
    out = (await env.session.get(url)).json()
    lines = {i["id"]: i for i in out["items"]}
    assert [(lines[i]["assigned"], lines[i]["to_buy"]) for i in "stn"] == [
        (4, 0),
        (4, 0),
        (None, 1.5),
    ]
    # the whole of what fits, though a line takes only its share
    assert [lines[i]["have_total"] for i in "stn"] == [16, 5, None]
    assert [(h["source"]["brand"], h["quantity"]) for h in lines["t"]["have"]] == [("ruthex", 5)]
    assert lines["t"]["unknown_maker"] == 7
    assert [(s["stock_id"], s["quantity"]) for s in lines["t"]["assigned_stock"]] == [(one, 4)]
    assert [s["stock_id"] for s in lines["s"]["assigned_stock"]] == [three]
    assert out["cost"]["bought"] == 4.0  # 4 x 0.25 and 4 x 0.5, their own prices

    r = await env.session.get(f"{url}/to-buy.csv")
    rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert [(x["name"], x["to buy"]) for x in rows] == [("'=Tape", "1.5")]

    body = {
        "build": None,
        "started_at": None,
        "copies": 1,
        "take": [{"stock_id": two, "quantity": 5}],
    }
    r = await env.session.post(f"{url}/finish", json=body)
    assert (r.status_code, r.json()["code"]) == (409, "not_enough"), r.text
    assert r.json()["items"][0]["have"] == 4
    body["take"] = [{"stock_id": 999999, "quantity": 1}]
    r = await env.session.post(f"{url}/finish", json=body)
    assert (r.status_code, r.json()["code"]) == (404, "unknown_stock"), r.text

    body["take"] = [
        {"item_id": "t", "stock_id": one, "quantity": 4},
        {"item_id": "s", "stock_id": three, "quantity": 4},
    ]
    r = await env.session.post(f"{url}/finish", json=body)
    assert r.status_code == 200, r.text
    build_id = r.json()["id"]
    assert [(u["item_id"], u["maker"], u["quantity"]) for u in r.json()["used"]] == [
        ("t", "ruthex", 4),
        ("s", "", 4),
    ]
    past = (await env.session.get(f"{url}s")).json()
    assert (past["next_cursor"], len(past["items"][0]["used"])) == (None, 2)

    async def amounts() -> list:
        return sorted(p["quantity"] for i in (await _page(env))["items"] for p in i["parts"])

    assert await amounts() == [1, 3, 4]
    assert (await env.session.delete(f"{STOCK}/{three}")).status_code == 204
    r = await env.session.post(f"/api/guide-builds/{build_id}/undo")
    assert r.status_code == 200, r.text
    assert await amounts() == [4, 4, 5]


async def test_project_lines(env):
    url, plain, black, ruthex = await _setup(env)
    await _save(env, {"hardware_id": plain, "source_id": ruthex, "quantity": 5})
    project = (await env.session.post("/api/projects", json={"name": "p"})).json()["id"]
    body = {"revision_id": env.vid, "copies": 1}
    r = await env.session.post(f"/api/projects/{project}/items/from-guide", json=body)
    assert r.status_code == 200, r.text
    out = (await env.session.get(f"/api/projects/{project}")).json()
    bought = [i for i in out["items"] if i["kind"] == "purchased"]
    keys = ("hardware_id", "have_total", "assigned", "to_buy")
    assert [tuple(i[k] for k in keys) for i in bought] == [
        (plain, 5, 1, 3),
        (plain, 5, 4, 0),  # the named line is served first
        (None, None, None, 2),
    ]
    r = await env.session.patch(
        f"/api/projects/{project}/items/{bought[1]['id']}", json={"hardware_id": black}
    )
    assert (r.status_code, r.json()["source"]) == (200, None), r.text


async def test_lines_sharing_stock_show_all_and_buy_right(env):
    (plain,) = await _add(env, _SCREW)
    await _save(
        env,
        {"hardware_id": plain, "brand": "ruthex", "quantity": 100},
        {"hardware_id": plain, "quantity": 43},
    )
    project = (await env.session.post("/api/projects", json={"name": "p"})).json()["id"]
    url = f"/api/projects/{project}"
    for quantity in (60, 100):
        item = {"kind": "purchased", "name": "screw", "quantity": quantity, "hardware_id": plain}
        r = await env.session.post(f"{url}/items", json=item)
        assert r.status_code < 300, r.text
    items = (await env.session.get(url)).json()["items"]
    keys = ("have_total", "assigned", "to_buy")
    assert [tuple(i[k] for k in keys) for i in items] == [(143, 60, 0), (143, 83, 17)]
    assert [h["quantity"] for h in items[0]["have"]] == [100, 43]
    r = await env.session.get(f"{url}/export", params={"format": "csv"})
    row = next(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert (row["have_in_total"], row["assigned_here"]) == ("143.0", "60.0")
    assert row["have_made_of"] == "100 ruthex; 43 maker not known"


async def test_over_mcp(env, app):
    scopes = ["library", "inventory"]
    r = await env.session.post("/api/settings/api-keys", json={"label": "a", "scopes": scopes})
    async with connect(app, {"X-API-Key": r.json()["key"]}) as client:
        stock = {"entries": [{"spec": _SCREW, "brand": "ruthex", "add": 4}]}
        out, error = await call(client, "save_hardware_stock", stock=stock)
        assert not error and out["results"][0]["status"] == "saved", (out, error)
        out, error = await call(client, "list_hardware_stock", query="m3")
        assert not error and out["items"][0]["parts"][0]["maker"] == "ruthex", (out, error)


async def test_a_typed_size_is_stocked(env, app):
    first, again, vague = await _save(
        env,
        {"text": "M3x8 socket head", "quantity": 5},
        {"text": "din 912 m3x8", "brand": "ruthex", "add": 1},
        {"text": "some screws", "quantity": 1},
    )
    assert (first["status"], again["status"], vague["status"]) == ("saved", "saved", "invalid")
    assert first["stock"]["hardware"]["id"] == again["stock"]["hardware"]["id"]
    for q, total in (("4762 m3 8", 1), ("ruth", 1), ("m3 80", 0)):
        assert (await _page(env, q=q))["total"] == total, q

    headers = await mint(env.session, "library", "inventory")
    async with connect(app, headers) as client:
        entry = {"text": "608 bearing", "add": 4}
        out, error = await call(client, "save_hardware_stock", stock={"entries": [entry]})
        assert error is None and out["results"][0]["total"] == 4, (out, error)


async def test_finishing_at_the_same_moment(env):
    """Real requests side by side, each on its own database connection."""
    url, plain, _, ruthex = await _setup(env)
    (saved,) = await _save(env, {"hardware_id": plain, "source_id": ruthex, "quantity": 6})
    stock = saved["stock_id"]

    async def left() -> list:
        return [p["quantity"] for i in (await _page(env))["items"] for p in i["parts"]]

    async def together(*bodies: dict) -> list:
        sent = (env.session.post(f"{url}/finish", json=b) for b in bodies)
        return await asyncio.gather(*sent)

    def body(amount: int | None, **extra) -> dict:
        take = [] if amount is None else [{"stock_id": stock, "quantity": amount}]
        return {"build": None, "started_at": None, "copies": 1, "take": take} | extra

    (empty,) = await together(body(None))
    assert (empty.status_code, empty.json()["code"]) == (409, "empty_build"), empty.text
    assert await left() == [6]

    same = await together(*[body(4)] * 5)  # one finish, sent five times
    assert [r.status_code for r in same] == [200] * 5, [r.text for r in same]
    assert len({r.text for r in same}) == 1
    assert await left() == [2]
    (other,) = await together(body(1))  # the same build, asking something else
    assert (other.status_code, other.json()["code"]) == (409, "build_changed"), other.text

    # two different finishes of what is shown now, only one of which fits
    now = (await env.session.get(url)).json()
    seen = {"started_at": now["started_at"]}
    two = await together(body(2, **seen), body(1, **seen))
    assert sorted(r.status_code for r in two) == [200, 409], [r.text for r in two]
    taken = next(r for r in two if r.status_code == 200).json()["used"][0]["quantity"]
    assert await left() == [2 - taken]


async def test_two_models_cannot_take_below_zero(env, db_session):
    """One person's stock, asked for by two builds under different locks."""
    _, plain, _, ruthex = await _setup(env)
    (saved,) = await _save(env, {"hardware_id": plain, "source_id": ruthex, "quantity": 5})
    owner = (await _page(env))["items"][0]["owner"]["id"]
    engine = db_session.bind

    async def one() -> str:
        async with AsyncSession(engine) as db:
            try:
                await hardware_stock.take(db, owner, [(None, saved["stock_id"], Decimal(3))])
                await asyncio.sleep(0.2)
                await db.commit()
                return "taken"
            except OpError as exc:
                return exc.code

    assert sorted(await asyncio.gather(one(), one(), one())) == ["not_enough"] * 2 + ["taken"]
    assert [p["quantity"] for i in (await _page(env))["items"] for p in i["parts"]] == [2]


async def test_an_entry_with_a_maker_can_be_deleted(env, make_user, login_as):
    (plain,) = await _add(env, _SCREW, brand="ruthex")
    admin = await login_as(await make_user("admin"))
    r = await admin.delete(f"/api/hardware/{plain}")
    assert r.status_code == 204, r.text


async def test_a_refused_entry_adds_nothing(env):
    (plain,) = await _add(env, _SCREW)
    results = await _save(
        env,
        {"hardware_id": plain, "brand": "ruthex", "add": -1},
        {"spec": _BLACK, "add": -1},
        {"spec": _SCREW, "brand": "cnc", "add": -1},
    )
    assert [r["error"]["code"] for r in results] == ["below_zero"] * 3, results
    assert await _sources(env, plain) == {}
    # nothing was added for the spec, so adding it now is new
    r = await env.session.post("/api/hardware", json={"items": [{"spec": _BLACK}]})
    assert r.json()["results"][0]["status"] == "added", r.text


async def test_a_place_filter_also_holds_the_total_of_all_places(env):
    (plain,) = await _add(env, _SCREW)
    place = StorageLocation(name="drawer", name_key="drawer")
    env.db.add(place)
    await env.db.commit()
    drawer = place.id
    await _save(
        env,
        {"hardware_id": plain, "quantity": 3, "location_id": drawer},
        {"hardware_id": plain, "brand": "ruthex", "quantity": 5},
    )
    (there,) = (await _page(env, location_id=drawer))["items"]
    assert (there["total"], there["total_everywhere"]) == (3, 8)
    (all_,) = (await _page(env))["items"]
    assert (all_["total"], all_["total_everywhere"]) == (8, 8)


async def test_a_fraction_is_needed_taken_and_bought_as_one_amount(env):
    (plain,) = await _add(env, _SCREW)
    assert (await env.put(ASSEMBLY, kind="assembly")).status_code == 200
    doc = guide()
    doc["items"] = [{"id": "s", "hardware_id": plain, "quantity": 0.125}]
    r = await env.session.put(
        f"/api/revisions/{env.vid}/guide", content=json.dumps(doc), headers={"If-None-Match": "*"}
    )
    assert r.status_code == 200, r.text
    await _save(env, {"hardware_id": plain, "quantity": 1})
    url = f"/api/revisions/{env.vid}/guide/build"
    (line,) = (await env.session.get(url)).json()["items"]
    assert (line["needed"], line["assigned"], line["to_buy"]) == (0.13, 0.13, 0)
    take = [
        {"item_id": "s", "stock_id": o["stock_id"], "quantity": o["quantity"]}
        for o in line["assigned_stock"]
    ]
    body = {"build": None, "started_at": None, "copies": 1, "take": take}
    r = await env.session.post(f"{url}/finish", json=body)
    assert r.status_code == 200, r.text


async def test_adding_a_guide_again_keeps_the_maker_chosen_in_the_project(env):
    _, plain, black, ruthex = await _setup(env)
    project = (await env.session.post("/api/projects", json={"name": "p"})).json()["id"]
    url = f"/api/projects/{project}"
    body = {"revision_id": env.vid, "copies": 1}

    async def lines() -> list:
        items = (await env.session.get(url)).json()["items"]
        return [i for i in items if i["kind"] == "purchased"]

    assert (await env.session.post(f"{url}/items/from-guide", json=body)).status_code == 200
    first = (await lines())[0]
    r = await env.session.patch(f"{url}/items/{first['id']}", json={"source_id": ruthex})
    assert r.status_code == 200, r.text
    assert (await env.session.post(f"{url}/items/from-guide", json=body)).status_code == 200
    assert (await lines())[0]["source"]["id"] == ruthex
