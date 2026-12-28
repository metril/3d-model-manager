"""Typed parts, the search over its columns and its speed."""

# ruff: noqa: F811  (fixtures imported from other test modules)

from __future__ import annotations

import time

import pytest
from sqlalchemy import insert, text

from app.models import HardwareItem
from app.services import hardware, hardware_search, hardware_typed
from tests.test_guides import rds  # noqa: F401
from tests.test_hardware import member  # noqa: F401


def screw(head="socket", thread="M3", length=8, **extra) -> dict:
    return {"category": "screw", "head": head, "thread": thread, "length": length, **extra}


@pytest.mark.parametrize(
    ("said", "spec"),
    [
        ("m3x8 shcs", screw()),
        ("M3 x 8 socket head", screw()),
        ("din 912 m3x8", screw()),
        ("M3x8mm socket head cap screw", screw()),
        ("m3x0.35 x 8 socket head", screw(thread="M3x0.35")),
        ("m4 x 10 countersunk a2", screw("countersunk", "M4", 10, material="steel A2")),
        ("1/4-20 x 1/2 hex", screw("hex", "1/4-20", 12.7)),
        ("m5x6 grub screw", screw("set", "M5", 6)),
        ("m3 nut", {"category": "nut", "style": "hex", "thread": "M3"}),
        ("m3 nyloc", {"category": "nut", "style": "lock", "thread": "M3"}),
        ("m4 washer", {"category": "washer", "style": "flat", "thread": "M4"}),
        (
            "insert m3 4 4.6",
            {"category": "insert", "thread": "M3", "length": 4, "outside_diameter": 4.6},
        ),
        (
            "608 bearing",
            {"category": "bearing", "code": "608", "bore": 8, "outside_diameter": 22, "width": 7},
        ),
        ("m8 threaded rod 1000", {"category": "threaded_rod", "thread": "M8", "length": 1000}),
        ("dowel pin 3x16", {"category": "pin", "diameter": 3, "length": 16}),
        ("o-ring 10x2", {"category": "o_ring", "inside_diameter": 10, "section": 2}),
        ("disc magnet 6x2", {"category": "magnet", "shape": "disc", "diameter": 6, "thickness": 2}),
    ],
)
def test_typed_part(said, spec):
    assert hardware_typed.read(said)[0] == spec, hardware_typed.read(said)[1]


@pytest.mark.parametrize(
    "said",
    ["m3", "m3x8", "socket head", "m3 8 shcs left hand", "standoff m3 10", "999 bearing", "clip"],
)
def test_an_uncertain_part_is_not_suggested(said):
    assert hardware_typed.read(said)[0] is None


def test_partly_understood():
    assert hardware_typed.read("m3 socket head")[1]["thread"] == "M3"


async def test_suggested_until_added(member, rds):
    found = (await member.get("/api/hardware", params={"q": "m3x8 shcs"})).json()
    assert found["total"] == 0
    (offered,) = found["suggested"]
    assert offered["name"] == "Screw, socket head, M3 x 8" and offered["shape"]
    r = await member.post("/api/hardware", json={"items": [{"spec": offered["spec"]}]})
    assert r.json()["results"][0]["status"] == "added", r.text
    found = (await member.get("/api/hardware", params={"q": "m3x8 shcs"})).json()
    assert found["total"] == 1 and found["suggested"] == []
    part = (await member.get("/api/hardware", params={"q": "m3 socket head"})).json()
    assert part["total"] == 1 and part["suggested"] == []


async def test_nearest_first_and_cursor(member, rds):
    sizes = [("M3", 80), ("M3", 8), ("M20", 8), ("M4", 3), ("M3", 6)]
    items = [{"spec": screw(thread=t, length=n)} for t, n in sizes]
    assert (await member.post("/api/hardware", json={"items": items})).status_code == 200

    async def names(**params):
        r = await member.get("/api/hardware", params=params)
        assert r.status_code == 200, r.text
        return [i["name"].split(", ")[-1] for i in r.json()["items"]], r.json()

    got, _ = await names()
    assert got == ["M3 x 6", "M3 x 8", "M3 x 80", "M4 x 3", "M20 x 8"]
    assert (await names(q="m3 8"))[0] == ["M3 x 8"]
    assert (await names(q="8"))[0] == ["M3 x 8", "M20 x 8"]
    first, page = await names(page_size=2)
    rest, last = await names(page_size=4, cursor=page["next_cursor"])
    assert first + rest == got and last["next_cursor"] is None and page["total"] == 5


async def test_more_than_the_old_limits_at_once(member, rds):
    items = [{"spec": screw(length=n)} for n in range(1, 1201)]
    r = await member.post("/api/hardware", json={"items": items})
    assert r.status_code == 200, r.text[:300]
    assert {x["status"] for x in r.json()["results"]} == {"added"}


async def test_search_is_quick_at_50000(db_session):
    def rows():
        for i in range(50_000):
            built = hardware.build_spec(screw(thread=f"M{2 + i % 30}", length=1 + i // 30))
            yield built | hardware_search.columns(
                built["category"], built["spec"], built["name"], built["standard"]
            )

    every = list(rows())
    for i in range(0, len(every), 2000):
        await db_session.execute(insert(HardwareItem), every[i : i + 2000])
    await db_session.commit()
    await db_session.execute(text("ANALYZE hardware_items"))
    for q in ("m3 8", "socket m5 20", None, "m12"):
        took = []
        for _ in range(3):
            start = time.perf_counter()
            page = await hardware.search(db_session, q=q, page_size=50)
            took.append(time.perf_counter() - start)
        assert page.items
        print(q, page.total, f"{min(took) * 1000:.0f} ms")
        assert min(took) < 0.25  # 50 ms alone; a loaded test machine is slower
