"""The child process that makes shape CAD: its crash or hang stays its own, and
one file is made once."""

from __future__ import annotations

import asyncio
import os
import signal
import time

import numpy as np
import pytest

from app.pipeline import sandbox
from app.services import hardware_build
from tests.test_hardware import member, mint, rds  # noqa: F401  (fixtures)

LIB = "/api/ext/v2/library/hardware/shape.step"


def crash(*_) -> bytes:
    os.kill(os.getpid(), signal.SIGSEGV)
    return b""


def hang(*_) -> bytes:
    time.sleep(60)
    return b""


def hog(*_) -> bytes:
    held = np.ones(600 << 17)  # 600 MB
    time.sleep(5)
    return bytes(held[:1])


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    hardware_build._cache.clear()
    spawned = []
    start = sandbox.run

    def counted(*args, **kwargs):
        spawned.append(args)
        return start(*args, **kwargs)

    monkeypatch.setattr(sandbox, "run", counted)
    return spawned


async def get(client, key, spec="m3x8 shcs"):
    return await client.get(LIB, params={"spec": spec}, headers=key)


@pytest.mark.parametrize("child", [crash, hang, hog], ids=["crash", "timeout", "memory"])
async def test_a_failing_child_is_only_that_request(client, member, monkeypatch, child):  # noqa: F811
    key = await mint(member, "library")
    with monkeypatch.context() as patched:
        patched.setattr(hardware_build, "make", child)
        if child is hang:
            patched.setattr(hardware_build, "TIMEOUT", 2.0)
        if child is hog:
            patched.setattr(hardware_build, "MEMORY", 200)
        r = await get(client, key)
        assert r.status_code == 503 and r.json()["code"] == "cad_failed", r.text
    # Nothing of the failure is kept, and the app still answers.
    assert (await get(client, key)).status_code == 200


async def test_twenty_at_once_make_one_file(client, member, fresh):  # noqa: F811
    key = await mint(member, "library")
    answers = await asyncio.gather(*(get(client, key) for _ in range(20)))
    assert [r.status_code for r in answers] == [200] * 20
    assert len({r.content for r in answers}) == 1 and len(fresh) == 1
    assert (await get(client, key)).content == answers[0].content and len(fresh) == 1
