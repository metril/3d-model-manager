"""Orca liveview relay: TLS :6000 auth + framing, shared camera worker, viewer refcount."""

from __future__ import annotations

import asyncio
import ssl
import struct

import pytest

from app.services import camera_state as cs
from app.services.redis_pool import get_async_redis
from app.virtual_printer import certs
from app.virtual_printer.camera import CameraServer, auth_packet, frame_packet
from app.virtual_printer.mqtt import MqttBroker

pytestmark = pytest.mark.usefixtures("redis_url")

PID = 7_000_123
JPEG = b"\xff\xd8fakejpeg\xff\xd9"


@pytest.fixture
async def server(tmp_path, redis_url):
    cert, key = certs.ensure_leaf(tmp_path, "03000A0000000X1", ["127.0.0.1"])
    srv = CameraServer(
        printer_id=PID,
        access_code="12345678",
        cert_path=str(cert),
        key_path=str(key),
        bind="127.0.0.1",
        port=0,
        redis_factory=lambda: get_async_redis(redis_url),
    )
    await srv.start()
    r = get_async_redis(redis_url)
    yield srv, r
    await srv.stop()
    await r.delete(cs.viewers_key(PID), cs.frame_key(PID), cs.frame_ts_key(PID))
    await r.aclose()


async def connect(srv: CameraServer):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return await asyncio.open_connection("127.0.0.1", srv.port, ssl=ctx)


async def until(cond, t=5.0):
    end = asyncio.get_running_loop().time() + t
    while asyncio.get_running_loop().time() < end:
        if await cond():
            return True
        await asyncio.sleep(0.05)
    return False


def test_packets():
    a = auth_packet("bblp", "abc")
    assert len(a) == 80 and a[:8] == struct.pack("<II", 0x40, 0x3000)
    assert a[16:20] == b"bblp" and a[48:51] == b"abc"
    f = frame_packet(JPEG)
    assert struct.unpack_from("<IIII", f)[0] == len(JPEG) and f[16:] == JPEG


@pytest.mark.asyncio
async def test_bad_auth_rejected(server):
    srv, r = server
    reader, writer = await connect(srv)
    writer.write(auth_packet("bblp", "wrong"))
    await writer.drain()
    assert await asyncio.wait_for(reader.read(1), 5) == b""
    assert await r.zcard(cs.viewers_key(PID)) == 0
    writer.close()


@pytest.mark.asyncio
async def test_frames_streamed_and_viewer_released(server):
    srv, r = server
    reader, writer = await connect(srv)
    writer.write(auth_packet("bblp", "12345678"))
    await writer.drain()

    async def registered():
        return await r.zcard(cs.viewers_key(PID)) == 1

    assert await until(registered)  # the printer's camera worker now sees a viewer
    await r.publish(cs.frame_channel(PID), cs.pack_frame(JPEG, 123))
    hdr = await asyncio.wait_for(reader.readexactly(16), 10)
    size, itrack, flags, pad = struct.unpack("<IIII", hdr)
    assert (size, itrack, pad) == (len(JPEG), 0, 0) and flags == 1
    assert await asyncio.wait_for(reader.readexactly(size), 5) == JPEG
    writer.close()

    async def released():
        return await r.zcard(cs.viewers_key(PID)) == 0 and srv.clients == 0

    assert await until(released)


def test_push_status_advertises_liveview():
    def broker(cam):
        return MqttBroker(
            serial="S",
            model="N1",
            access_code="1",
            cert_path="",
            key_path="",
            bind="127.0.0.1",
            port=0,
            camera=cam,
        )

    ip = broker(True).status_report()["print"]["ipcam"]
    assert ip["ipcam_dev"] == "1" and ip["liveview"]["local"] == "local"
    assert "liveview" not in broker(False).status_report()["print"]["ipcam"]


def test_invalid_frames_skipped():
    from app.virtual_printer.camera import MAX_FRAME, _valid

    assert _valid(JPEG)
    assert not _valid(b"") and not _valid(None) and not _valid(b"junk")
    assert not _valid(b"\xff\xd8" + b"x" * MAX_FRAME + b"\xff\xd9")
    assert not _valid(b"\xff\xd8truncated")
