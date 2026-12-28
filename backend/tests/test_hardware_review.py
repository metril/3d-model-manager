"""What a review of the look-up found, one test each."""

from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.mcp_tools import hardware_answers
from app.services import hardware_build, hardware_typed
from app.services import hardware_dimensions as dims
from app.services.hardware_shapes import shape
from tests.test_hardware import add, entry, member, mint, rds, screw  # noqa: F401  (fixtures)
from tests.test_mcp import app, call, connect  # noqa: F401  (fixtures)

pytestmark = pytest.mark.usefixtures("library_root", "data_dir")

LIB = "/api/ext/v2/library/hardware"


def forkservers() -> list[int]:
    """Those this process started."""
    found = []
    for proc in Path("/proc").iterdir():
        try:
            if b"billiard.forkserver" not in (proc / "cmdline").read_bytes():
                continue
            parent = (proc / "stat").read_text().rsplit(")", 1)[1].split()[1]
        except (OSError, IndexError):
            continue
        if int(parent) == os.getpid():
            found.append(int(proc.name))
    return found


async def test_a_dead_forkserver_is_started_again(client, member):  # noqa: F811
    key = await mint(member, "library")
    hardware_build._cache.clear()
    r = await client.get(f"{LIB}/shape.stl", params={"spec": "m3 nut"}, headers=key)
    assert r.status_code == 200, r.text
    pids = forkservers()
    assert pids
    for pid in pids:
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    r = await client.get(f"{LIB}/shape.stl", params={"spec": "m4 nut"}, headers=key)
    assert r.status_code == 200, r.text


async def test_a_held_insert_stays_first(app, client, member):  # noqa: F811
    insert = entry(category="insert", thread="M3", length=5.7, outside_diameter=4.6)
    held = (await add(member, insert))[0]["item"]["id"]
    own = entry(category="insert", thread="M3", length=8, outside_diameter=5.3)
    mine = (await add(member, own))[0]["item"]["id"]
    async with connect(app, await mint(member, "library")) as mcp:
        out, error = await call(mcp, "get_hardware", parts=["insert m3", "m3x5.7 insert"])
    assert error is None, error
    listed = [p for p in out["parts"] if p["asked"] == "insert m3"]
    assert [p["spec"]["length"] for p in listed] == [5.7, 4, 3, 4, 8]
    assert listed[0]["id"] == held and listed[-1]["id"] == mine
    assert listed[1]["in_catalogue"] is False
    one = [p for p in out["parts"] if p["asked"] == "m3x5.7 insert"]
    assert [p.get("id") for p in one] == [held]


@pytest.mark.parametrize(
    ("thread", "lengths"),
    [("M2", [4, 3]), ("M2.5", [5.7, 4]), ("M6", [12.7, 6.8]), ("M8", [12.7, 12.7])],
)
def test_the_common_insert_comes_first(thread, lengths):
    assert [ln for ln, _, _ in dims.inserts(thread)] == lengths


def test_maker_holes():
    assert dims.INSERTS["M2.5", 5.7, 4.6] == {"ruthex": 4.0}
    assert dims.inserts("M10")[0][2] == {"ruthex": 12.0, "CNC Kitchen": 12.0}


async def test_no_match_says_why(client, member):  # noqa: F811
    await add(member, screw(8))
    both = await mint(member, "library", "inventory")
    for params in ({"q": "m3x8", "mine": True}, {"thread": "m3", "length_from": 99}):
        r = await client.get(LIB, params=params, headers=both)
        assert r.json()["total"] == 0 and "catalogue has none" not in r.json()["hint"], params
    r = await client.get(LIB, params={"head": "Socket"}, headers=both)
    assert r.json()["total"] == 1, r.text


@pytest.mark.parametrize(
    ("category", "spec", "said"),
    [
        ("screw", {"head": "pan", "thread": "ST2.9", "length": 9}, "pilot hole"),
        (
            "screw",
            {"head": "socket", "thread": "M3", "length": 8, "self_tapping": True},
            "pilot hole",
        ),
        ("rivet", {"head": "dome", "diameter": 4, "length": 8}, "rivet hole"),
        ("screw", {"head": "button", "thread": "M3", "length": 8}, "counterbore"),
        ("screw", {"head": "pan", "thread": "M3", "length": 8}, "counterbore"),
        ("screw", {"head": "hex", "thread": "M3", "length": 8}, "counterbore"),
    ],
)
def test_a_missing_hole_is_said(category, spec, said):
    assert said in (dims.unsourced(category, spec, dims.holes(category, spec)) or "")


@pytest.mark.parametrize(
    ("category", "spec", "said"),
    [
        ("rivet", {"head": "dome", "diameter": 4, "length": 8}, "head"),
        ("standoff", {"ends": "male_female", "thread": "M3", "length": 10}, "stud length"),
        ("screw", {"head": "socket", "thread": "M3", "length": 8, "drive": "torx"}, "drive"),
        ("screw", {"head": "pan", "thread": "M3", "length": 8}, "drive"),
    ],
)
def test_what_is_drawn_without_a_standard_is_said(category, spec, said):
    assert said in (dims.estimated(category, spec) or "")


def test_countersunk_head_and_countersink_are_told_apart():
    spec = {"head": "countersunk", "thread": "M3", "length": 8}
    head = dims.dimensions("screw", spec)["head_diameter"]
    sink = dims.holes("screw", spec)["countersink_diameter"]
    assert (head.value, sink.value) == (5.54, 6.72)
    assert "real head" in head.note and "sharp" in sink.note


async def test_the_cache_is_bounded_in_bytes(monkeypatch):
    monkeypatch.setattr(hardware_build, "_CACHED_BYTES", 30_000)
    hardware_build._cache.clear()
    for thread in ("M3", "M4", "M5", "M6"):
        drawn = shape("nut", {"category": "nut", "style": "hex", "thread": thread})
        await hardware_build.build("step", drawn.model_dump(mode="json"), thread)
    held = sum(map(len, hardware_build._cache.values()))
    assert 0 < held <= 30_000 and len(hardware_build._cache) < 4


async def test_a_huge_part_has_a_coarser_mesh():
    spec = {"category": "o_ring", "inside_diameter": 10_000, "section": 5}
    body = await hardware_build.build("stl", shape("o_ring", spec).model_dump(mode="json"), "")
    assert len(body) < 1_500_000


@pytest.mark.parametrize(
    ("text", "width"),
    [("688", 4), ("688zz", 5), ("MR105", 3), ("MR105-2RS", 4), ("608", 7), ("608-2rs", 7)],
)
def test_open_and_shielded_widths(text, width):
    assert hardware_typed.read(f"bearing {text}")[0]["width"] == width


async def test_a_ticket_is_said_to_end():
    links = SimpleNamespace(auth=SimpleNamespace(kind="oauth"))
    out = json.loads(await hardware_answers.get(None, [], None, links))
    assert "10 minutes" in out["download"]["expires"]


async def test_the_typed_entry_keeps_to_the_filters(client, member):  # noqa: F811
    held = (await add(member, screw(8)))[0]["item"]["id"]
    key = await mint(member, "library", "inventory")
    for extra, ids in (
        ({}, [held]),
        ({"thread": "m3", "length_to": 10}, [held]),
        ({"thread": "m4"}, []),
        ({"length_from": 9}, []),
        ({"mine": True}, []),
    ):
        r = await client.get(LIB, params={"q": "m3x8 shcs"} | extra, headers=key)
        assert [i["id"] for i in r.json()["items"]] == ids, extra
        assert r.json()["suggested"] == [], extra
